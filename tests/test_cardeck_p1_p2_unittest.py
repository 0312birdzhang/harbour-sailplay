"""Unit tests for P1/P2 CarPlay protocol enhancements (resend, 44.1k, HID nav, ctrl, AES-CTR)."""
import socket
import struct
import unittest
from unittest.mock import Mock

from carplay_proto.airplaydiscovery import airplay_supports_homekit, parse_response
from carplay_proto.audio import AudioSender, ResendCache, parse_retransmit_request
from carplay_proto.carplayctrl import CarPlayCtrlAdvertiser, build_ctrl_announcement
from carplay_proto.hidnav import HidNavigation, is_nav_descriptor
from carplay_proto.screenstream import ScreenStream
from carplay_proto.videodemo import ScreenEncoder


class CardeckP1P2Tests(unittest.TestCase):
    def test_resend_cache_and_retransmit_parser(self):
        cache = ResendCache(capacity=4)
        for seq in range(6):
            cache.put(seq, f'pkt-{seq}'.encode())
        self.assertIsNone(cache.get(0))
        self.assertIsNone(cache.get(1))
        self.assertEqual(cache.get(2), b'pkt-2')
        self.assertEqual(cache.get(5), b'pkt-5')
        self.assertEqual(parse_retransmit_request(bytes.fromhex('80d50001002a0001')), 42)
        self.assertEqual(parse_retransmit_request(bytes.fromhex('80d6000112340001')), 0x1234)
        self.assertIsNone(parse_retransmit_request(bytes.fromhex('80d40001002a0001')))
        self.assertIsNone(parse_retransmit_request(b'\x80\xd5\x00'))

    def test_audio_sender_selects_44100_fallback_when_48000_absent(self):
        tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        tcp.bind(('127.0.0.1', 0))
        client = Mock()
        client.sock.sock = tcp
        try:
            aac44 = AudioSender(client, bytes(32), {
                'audioFormats': [{'type': 102, 'audioType': 'media', 'audioOutputFormats': 4194304}],
            })
            self.assertTrue(aac44.aac)
            self.assertEqual(aac44.sample_rate, 44100)
            self.assertEqual(aac44.description()['sr'], 44100)
            aac44.close()

            pcm44 = AudioSender(client, bytes(32), {
                'audioFormats': [{'type': 100, 'audioType': 'media', 'audioOutputFormats': 2048}],
            })
            self.assertFalse(pcm44.aac)
            self.assertEqual(pcm44.sample_rate, 44100)
            self.assertEqual(pcm44.description()['sr'], 44100)
            pcm44.close()
        finally:
            tcp.close()

    def test_hid_navigation_wheel_buttons_and_hat(self):
        # Generic Desktop (0x01) + Wheel (0x38)
        wheel_desc = bytes([0x05, 0x01, 0x09, 0x38])
        # Generic Desktop (0x01) + Hat (0x39)
        hat_desc = bytes([0x05, 0x01, 0x09, 0x39])
        # Digitizer (0x0D) + Wheel (0x38) must be excluded
        touch_desc = bytes([0x05, 0x0d, 0x05, 0x01, 0x09, 0x38])
        self.assertEqual(is_nav_descriptor(wheel_desc), (True, False))
        self.assertEqual(is_nav_descriptor(hat_desc), (False, True))
        self.assertFalse(is_nav_descriptor(touch_desc))

        emitted = []
        nav = HidNavigation([
            {'uuid': 'knob', 'hidDescriptor': wheel_desc},
            {'uuid': 'hat', 'hidDescriptor': hat_desc},
        ], key_sender=emitted.append)
        # Button bit0 (Return) + clockwise delta +7 (clamped to 5 Down)
        self.assertTrue(nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': bytes([0x01, 0x07])}))
        self.assertEqual(emitted, ['Return', 'Down', 'Down', 'Down', 'Down', 'Down'])
        emitted.clear()
        # Holding bit0 does not re-fire Return; counter-clockwise -2 fires 2 Up
        self.assertTrue(nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': bytes([0x01, 0xfe])}))
        self.assertEqual(emitted, ['Up', 'Up'])
        emitted.clear()
        # 8-way hat: 1 = Up+Right
        self.assertTrue(nav.command({'type': 'hidSendReport', 'uuid': 'hat', 'hidReport': bytes([0x01])}))
        self.assertEqual(emitted, ['Up', 'Right'])
        nav.close()

    def test_carplay_ctrl_announcement_and_http_invite(self):
        pkt = build_ctrl_announcement('aa:bb:cc:dd:ee:ff', 49152, '192.168.10.2')
        records = parse_response(pkt)
        kinds = {r.kind for r in records}
        self.assertTrue({12, 33, 1}.issubset(kinds))

        invites = []
        adv = CarPlayCtrlAdvertiser('aa:bb:cc:dd:ee:ff', ipv4_address='127.0.0.1', on_invite=invites.append)
        adv.accept_thread.start()
        try:
            with socket.create_connection(('127.0.0.1', adv.port), timeout=2) as s:
                s.sendall(b'GET /ctrl-int/1/connect HTTP/1.1\r\nHost: localhost\r\n\r\n')
                resp = s.recv(1024)
            self.assertIn(b'200 OK', resp)
            self.assertEqual(invites, ['127.0.0.1'])
        finally:
            adv.close()

    def test_pre_homekit_aes_ctr_continuous_keystream_and_feature_bit(self):
        self.assertTrue(airplay_supports_homekit('0x445F8A00,0x1C340'))
        self.assertFalse(airplay_supports_homekit('0x445F8A00,0x0'))
        enc = ScreenEncoder(bytes(16), 77, encryption='aes-ctr')
        p1 = enc.frame([b'\x65\x80\x11\x22'], 1000000000, 1920, 720)
        p2 = enc.frame([b'\x65\x80\x11\x22'], 2000000000, 1920, 720)
        # No 16-byte tag in AES-CTR mode; continuous keystream means identical plaintext yields different ciphertext.
        self.assertEqual(struct.unpack_from('<I', p1, 0)[0], 8)
        self.assertEqual(len(p1), 128 + 8)
        self.assertNotEqual(p1[128:], p2[128:])

    def test_screen_stream_idle_keepalive(self):
        video = Mock()
        stream = ScreenStream(Mock(), 'peer', 'wlan0', bytes(32), {'uuid': 'd'}, video, 1,
                              keepalive_stats=True, fps=30)
        stream.need_idr = False
        stream.last_keepalive = 0.0
        self.assertTrue(stream.send_keepalive_if_due())
        sent = video.sendall.call_args[0][0]
        self.assertEqual(sent[4], 5)
        self.assertGreater(struct.unpack_from('<I', sent, 0)[0], 0)


if __name__ == '__main__':
    unittest.main()
