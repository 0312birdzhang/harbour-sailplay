"""Unit tests for the 5 HyperCar protocol-alignment additions."""
import plistlib
import socket
import struct
import unittest
from unittest.mock import MagicMock

from carplay_proto.audio import (
    audio_latency_ms,
    audio_retransmit_miss_packet,
    audio_sync_packet,
    media_latency_ms,
)
from carplay_proto.auxaudio import (
    build_buffered_media_setup,
    build_duck_command,
    build_navigation_setup,
    select_navigation_audio_format,
    supports_buffered_media_audio,
)
from carplay_proto.carplayctrl import build_ctrl_announcement
from carplay_proto.clusterscreen import (
    CLUSTER_MAP_URL,
    ClusterScreenSession,
    find_cluster_displays,
)
from carplay_proto.iap2filetransfer import (
    CMD_CANCEL,
    CMD_DATA,
    CMD_FIRST_AND_ONLY,
    CMD_LAST_DATA,
    CMD_SETUP,
    CMD_START,
    CMD_SUCCESS,
    FILE_TYPE_ARTWORK,
    FileTransferSession,
)
from carplay_proto.mediakeys import PlayPauseDeduplicator, TouchpadSwipeTracker
from carplay_proto.qos import DSCP_CS4_TOS, DSCP_CS6_TOS, apply_dscp
from carplay_proto.rtspclient import classify_incoming_teardown
from carplay_proto.telephony import (
    TelephonyCallRouter,
    TelephonyCipher,
    alert_format,
    synthesize_ring_pcm,
    telephony_format,
    telephony_formats,
)
from carplay_proto.videodemo import ScreenEncoder


class HyperCarAlignmentTests(unittest.TestCase):
    # 1. Telephony hardening & alert ringtone
    def test_telephony_role_fallback_and_stereo_candidate(self):
        info = {'audioFormats': [
            {'type': 100, 'audioType': 'default', 'audioInputFormats': 0x8000, 'audioOutputFormats': 0x8000},
        ]}
        fmts = telephony_formats(info)
        self.assertEqual(len(fmts), 1)
        self.assertEqual(fmts[0]['sr'], 48000)
        self.assertEqual(fmts[0]['ch'], 2)
        self.assertEqual(telephony_format(info), fmts[0])

    def test_telephony_cipher_csrc_extension_and_replay_protection(self):
        shared = bytes(range(32))
        stream_id = 123456
        phone = TelephonyCipher(shared, stream_id)
        # Build an inbound packet with 1 CSRC (4B) + 1-word RTP extension (8B)
        csrc = b'\x11\x22\x33\x44'
        ext = struct.pack('>HH4s', 0xBEDE, 1, b'\xaa\xbb\xcc\xdd')
        pcm_be = struct.pack('>4h', 100, -100, 200, -200)
        hdr = struct.pack('>BBHII', 0x91, 100, 1, 320, 0)  # V=2, X=1, CC=1
        nonce = (0).to_bytes(8, 'little')
        sealed = phone.rx_cipher.seal(bytes(4) + nonce, pcm_be, hdr[4:12])
        pkt = hdr + csrc + ext + sealed + nonce
        out = phone.open_packet(pkt)
        self.assertEqual(struct.unpack('<4h', out), (100, -100, 200, -200))
        # Replaying the exact same nonce must be rejected
        with self.assertRaises(ValueError):
            phone.open_packet(pkt)

    def test_telephony_setup_fallback_on_400_451(self):
        import threading
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(('127.0.0.1', 0))
        srv.listen(1)
        a = socket.create_connection(('127.0.0.1', srv.getsockname()[1]))
        b, _ = srv.accept()
        try:
            client = MagicMock()
            client.sock.sock = a
            seen_profiles = []

            def fake_request(method, path, body, headers):
                if method == 'SETUP':
                    desc = plistlib.loads(body)['streams'][0]
                    seen_profiles.append(('controlPort' in desc, 'ct' in desc))
                    if len(seen_profiles) == 1:
                        return 400, {}, b''
                    if len(seen_profiles) == 2:
                        return 451, {}, b''
                    resp = plistlib.dumps({'streams': [{'type': 100, 'streamConnectionID': desc['streamConnectionID'], 'dataPort': 50000}]}, fmt=plistlib.FMT_BINARY)
                    return 200, {}, resp
                return 200, {}, b''

            client.request.side_effect = fake_request
            info = {'audioFormats': [
                {'type': 100, 'audioType': 'telephony', 'audioInputFormats': 0x10, 'audioOutputFormats': 0x10},
            ]}
            router = TelephonyCallRouter(
                client, bytes(32), info, {}, threading.Lock(), [0],
                spawn_bridge=False, log=lambda *_: None)
            router._set_voicecall_record = MagicMock()
            router._set_phone_call_mode = MagicMock()
            router._start_call_stream()
            self.assertEqual(seen_profiles, [(True, True), (False, True), (False, False)])
            self.assertIsNotNone(router.stream)
            router.stream.close(client=None)
        finally:
            a.close()
            b.close()
            srv.close()

    def test_alert_format_and_ring_pcm(self):
        info = {'audioFormats': [
            {'type': 100, 'audioType': 'alert', 'audioOutputFormats': 0x8000},
        ]}
        fmt = alert_format(info)
        self.assertEqual(fmt['sr'], 48000)
        pcm = synthesize_ring_pcm(48000, 2, duration_ms=10)
        self.assertEqual(len(pcm), 480 * 2 * 2)
        self.assertTrue(any(pcm))

    # 2. Audio D4 length, D5 miss, audioLatencyMs, QoS & aux/buffered audio
    def test_audio_d4_d5_miss_latency_and_qos(self):
        pkt = audio_sync_packet(99, 1024, 2048, 1000000000, first=True)
        self.assertEqual(pkt[:4], b'\x90\xd4\x00\x04')
        miss = audio_retransmit_miss_packet(0x1234)
        self.assertEqual(len(miss), 8)
        self.assertEqual(struct.unpack('>BBHHH', miss), (0x80, 0xd6, 1, 0x1234, 0))

        info = {'audioLatencies': [
            {'type': 102, 'audioType': 'media', 'outputLatencyMicros': 150000},
            {'type': 100, 'audioType': 'media', 'outputLatencyMicros': 0},
        ]}
        self.assertEqual(audio_latency_ms(info, 102, 'media'), 150)
        self.assertEqual(audio_latency_ms(info, 100, 'media', default_ms=200), 200)

        # The main media stream never announces less than before 0.2.1.
        low = {'audioLatencies': [
            {'type': 102, 'audioType': 'media', 'outputLatencyMicros': 11520},
            {'type': 100, 'audioType': 'media', 'outputLatencyMicros': 11520},
        ]}
        self.assertEqual(media_latency_ms(low, True), 1000)
        self.assertEqual(media_latency_ms(low, False), 100)
        high = {'audioLatencies': [
            {'type': 102, 'audioType': 'media', 'outputLatencyMicros': 1500000},
            {'type': 100, 'audioType': 'media', 'outputLatencyMicros': 300000},
        ]}
        self.assertEqual(media_latency_ms(high, True), 1500)
        self.assertEqual(media_latency_ms(high, False), 300)
        self.assertEqual(media_latency_ms(None, True), 1000)
        self.assertEqual(media_latency_ms(None, False), 200)

        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            apply_dscp(s, DSCP_CS4_TOS)
            apply_dscp(s, DSCP_CS6_TOS)
        finally:
            s.close()

    def test_aux_navigation_and_buffered_media_audio(self):
        info = {
            'audioFormats': [
                {'type': 101, 'audioType': 'default', 'audioOutputFormats': (1 << 30) | (1 << 14)},
                {'type': 103, 'audioType': 'media', 'audioOutputFormats': 1 << 23},
            ],
            'audioLatencies': [
                {'type': 101, 'audioType': 'default', 'outputLatencyMicros': 65000},
            ],
        }
        nav_fmt = select_navigation_audio_format(info)
        self.assertEqual(nav_fmt['codec'], 'opus')
        nav_setup = build_navigation_setup(info, nav_fmt, stream_id=77)
        self.assertEqual(nav_setup['type'], 101)
        self.assertEqual(nav_setup['audioLatencyMs'], 65)
        duck = plistlib.loads(build_duck_command(True, 400))
        self.assertEqual(duck, {'type': 'duckAudio', 'params': {'durationMs': 400}})
        unduck = plistlib.loads(build_duck_command(False))
        self.assertEqual(unduck, {'type': 'unduckAudio', 'params': {}})
        self.assertTrue(supports_buffered_media_audio(info))
        buf_setup = build_buffered_media_setup(info, stream_id=88)
        self.assertEqual(buf_setup['type'], 103)
        self.assertEqual(buf_setup['audioFormat'], 1 << 23)

    # 3. Instrument cluster type=111 video session
    def test_cluster_display_discovery_and_teardown_order(self):
        info = {'displays': [
            {'uuid': 'main-uuid', 'widthPixels': 1920, 'heightPixels': 720},
            {'uuid': 'cluster-uuid', 'type': 111, 'widthPixels': 1280, 'heightPixels': 480,
             'initialURL': CLUSTER_MAP_URL},
        ]}
        clusters = find_cluster_displays(info)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0]['uuid'], 'cluster-uuid')

        events = []
        client = MagicMock()
        client.request.side_effect = lambda m, p, b, h: (events.append(m), (200, {}, b''))[1]
        session = ClusterScreenSession(client, '127.0.0.1', 'lo', bytes(32), clusters[0])
        self.assertTrue(session.showing)
        fake_sock = MagicMock()
        fake_sock.close.side_effect = lambda: events.append('close_tcp')
        session.video = fake_sock
        session.handle_ui_event('stopUI', 'cluster-uuid')
        # TEARDOWN must happen before closing TCP
        self.assertEqual(events, ['TEARDOWN', 'close_tcp'])

    # 4. IPv6 mDNS announcement
    def test_ctrl_announcement_includes_aaaa_record(self):
        pkt = build_ctrl_announcement(
            'aa:bb:cc:dd:ee:ff', 49152, '192.168.1.10', ipv6_address='fe80::1%wlan0')
        # Answer count should be 5: PTR, SRV, TXT, A, AAAA
        ancount = struct.unpack('!H', pkt[6:8])[0]
        self.assertEqual(ancount, 5)
        self.assertIn(socket.inet_pton(socket.AF_INET6, 'fe80::1'), pkt)

    # 5. iAP2 file transfer, touchpad swipe, play/pause dedup, TEARDOWN classify, box IDR
    def test_iap2_file_transfer_v2_lifecycle(self):
        ft = FileTransferSession(version=2, max_chunk_bytes=64)
        setup = ft.begin(b'A' * 100)
        self.assertEqual(len(setup), 12)
        tid, cmd, size, ftype = struct.unpack('>BBQH', setup)
        self.assertEqual((tid, cmd, size, ftype), (0x80, CMD_SETUP, 100, FILE_TYPE_ARTWORK))
        self.assertEqual(ft.on_peer_packet(bytes([tid, CMD_START])), 'transferring')
        c1 = ft.next_chunk()
        c2 = ft.next_chunk()
        self.assertEqual(c1[:2], bytes([tid, CMD_DATA]))
        self.assertEqual(c2[:2], bytes([tid, CMD_LAST_DATA]))
        self.assertEqual(len(c1[2:]) + len(c2[2:]), 100)
        self.assertEqual(ft.on_peer_packet(bytes([tid, CMD_SUCCESS])), 'complete')
        # Small single-chunk transfer uses CMD_FIRST_AND_ONLY and advances ID to 0x81
        setup2 = ft.begin(b'small')
        self.assertEqual(setup2[0], 0x81)
        ft.on_peer_packet(bytes([0x81, CMD_START]))
        only = ft.next_chunk()
        self.assertEqual(only[:2], bytes([0x81, CMD_FIRST_AND_ONLY]))
        self.assertIsNone(ft.cancel() if ft.on_peer_packet(bytes([0x81, CMD_SUCCESS])) == 'complete' else b'')
        # Cancel mid-transfer
        setup3 = ft.begin(b'B' * 80)
        self.assertEqual(ft.cancel(), bytes([setup3[0], CMD_CANCEL]))

    def test_touchpad_swipe_and_play_pause_dedup(self):
        tracker = TouchpadSwipeTracker(threshold=30)
        self.assertIsNone(tracker.update('dev1', 1, True, 100, 100))
        self.assertEqual(tracker.update('dev1', 1, True, 145, 105), 'right')
        # Further motion before release must not re-emit
        self.assertIsNone(tracker.update('dev1', 1, True, 200, 105))
        self.assertIsNone(tracker.update('dev1', 1, False, 200, 105))
        # New contact emits again
        self.assertIsNone(tracker.update('dev1', 1, True, 100, 100))
        self.assertEqual(tracker.update('dev1', 1, True, 100, 60), 'up')

        now = [10.0]
        dedup = PlayPauseDeduplicator(window_s=0.18, clock=lambda: now[0])
        self.assertTrue(dedup.allow('airplay'))
        now[0] += 0.05
        self.assertFalse(dedup.allow('iap2-bt'))
        self.assertTrue(dedup.allow('airplay'))
        now[0] += 0.25
        self.assertTrue(dedup.allow('iap2-bt'))

    def test_classify_incoming_teardown_and_box_idr_strip(self):
        self.assertEqual(classify_incoming_teardown(b''), ('whole_session', []))
        empty_streams = plistlib.dumps({'streams': []}, fmt=plistlib.FMT_BINARY)
        self.assertEqual(classify_incoming_teardown(empty_streams), ('empty_streams', []))
        one_stream = plistlib.dumps({'streams': [{'type': 110}]}, fmt=plistlib.FMT_BINARY)
        kind, streams = classify_incoming_teardown(one_stream)
        self.assertEqual(kind, 'streams')
        self.assertEqual(streams[0]['type'], 110)

        enc = ScreenEncoder(bytes(32), 1, packet_profile='ios')
        sps = b'\x67\x42\x00\x1e'
        pps = b'\x68\xce\x3c\x80'
        idr = b'\x65\x88\x84\x00'
        with_inline = enc.frame([sps, pps, idr], 1000, 1920, 720, strip_inline_param_sets=False)
        without_inline = enc.frame([sps, pps, idr], 2000, 1920, 720, strip_inline_param_sets=True)
        # Stripped frame is smaller by (4+len(sps)) + (4+len(pps)) = 16 bytes
        self.assertEqual(len(with_inline) - len(without_inline), 16)


if __name__ == '__main__':
    unittest.main()
