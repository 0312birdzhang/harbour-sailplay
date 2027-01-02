"""Regression tests for deep-audit defect fixes."""

import queue
import struct
import types
import unittest
from unittest import mock

from android_auto import input as aa_input
from android_auto import navigation as aa_nav
from android_auto import protobuf as aa_pb
from android_auto import session as aa_session
from carplay_proto import hidnav
from carplay_proto import mediakeys
from carplay_proto import pairverify
from carplay_proto import pubkey
from carplay_proto import screenstream
from carplay_proto import tlv8
from carplay_proto import videodemo


class AuditFixesTest(unittest.TestCase):
    def test_hevc_idr_and_param_set_detection(self):
        # HEVC IDR_W_RADL (type 19 -> first byte 0x26), VPS (32 -> 0x40), SPS (33 -> 0x42), PPS (34 -> 0x44), TRAIL_R (1 -> 0x02)
        idr = bytes([19 << 1, 0x01, 0x80])
        trail = bytes([1 << 1, 0x01, 0x80])
        sps = bytes([33 << 1, 0x01, 0x00])
        self.assertTrue(videodemo.is_idr_nal(idr, 'hevc'))
        self.assertFalse(videodemo.is_idr_nal(trail, 'hevc'))
        self.assertTrue(videodemo.is_param_set_nal(sps, 'hevc'))
        self.assertFalse(videodemo.is_param_set_nal(idr, 'hevc'))

        enc = videodemo.ScreenEncoder(b'\x11' * 32, 1, codec='hevc')
        pkt = enc.frame([sps, idr], 1000, 1280, 720, strip_inline_param_sets=True)
        # AirPlay iOS packet profile marks IDR with header[5] == 0x10
        self.assertEqual(pkt[5], 0x10)

        sent = []

        class FakeSock:
            def sendall(self, data):
                sent.append(data)

        stream = screenstream.ScreenStream(
            client=None, address='127.0.0.1', interface=None, shared=b'\x11' * 32,
            display={'uuid': 'u'}, video=FakeSock(), stream_id=1, codec='hevc')
        self.assertFalse(stream.send(b'hvcc', [trail], 1000))
        self.assertTrue(stream.send(b'hvcc', [idr], 2000))
        self.assertFalse(stream.need_idr)
        self.assertGreaterEqual(len(sent), 2)

    def test_pair_verify_rejects_m4_error_and_clears_state(self):
        acc_priv = pubkey.ed25519_generate().secret
        acc_pub = pubkey.ed25519_public(acc_priv)
        ctl_priv = pubkey.ed25519_generate().secret
        ctl_pub = pubkey.ed25519_public(ctl_priv)
        acc = pairverify.PairVerify(pairverify.ROLE_ACCESSORY, 'HU', acc_priv, ctl_pub)
        ctl = pairverify.PairVerify(pairverify.ROLE_CONTROLLER, 'Phone', ctl_priv, acc_pub)

        m2 = acc.handle(ctl.begin())
        ctl.handle(m2)
        self.assertTrue(ctl.is_verified)

        m4_err = tlv8.encode([
            tlv8.Item(tlv8.TYPE_STATE, bytes([pairverify.STATE_M4])),
            tlv8.Item(tlv8.TYPE_ERROR, bytes([tlv8.ERROR_AUTHENTICATION])),
        ])
        reply = ctl.handle(m4_err)
        self.assertIsNotNone(reply)
        self.assertFalse(ctl.is_verified)
        self.assertIsNone(ctl.control_keys)
        self.assertIsNone(ctl.shared)

    def test_pair_verify_m2_bad_signature_leaves_no_shared_secret(self):
        acc_priv = pubkey.ed25519_generate().secret
        ctl_priv = pubkey.ed25519_generate().secret
        wrong_pub = pubkey.ed25519_public(pubkey.ed25519_generate().secret)
        acc = pairverify.PairVerify(pairverify.ROLE_ACCESSORY, 'HU', acc_priv)
        ctl = pairverify.PairVerify(pairverify.ROLE_CONTROLLER, 'Phone', ctl_priv, wrong_pub)

        m2 = acc.handle(ctl.begin())
        reply = tlv8.decode(ctl.handle(m2))
        self.assertEqual(reply[tlv8.TYPE_ERROR], bytes([tlv8.ERROR_AUTHENTICATION]))
        self.assertFalse(ctl.is_verified)
        self.assertIsNone(ctl.shared)
        self.assertIsNone(ctl.encryption_key)
        with self.assertRaises(pairverify.PairVerifyError):
            ctl.m3()

    def test_hidnav_multi_report_wheel_wrap_and_array_release(self):
        nav = hidnav.HidNavigation([], forward_keys=False)
        layout = {
            1: [{'kind': 'button', 'offset': 0, 'size': 1, 'key': 'Return'}],
            2: [{'kind': 'wheel', 'offset': 0, 'size': 8, 'rel': False, 'min': 0, 'max': 255}],
            3: [{'kind': 'array', 'offset': 0, 'size': 8, 'count': 1, 'min': 0, 'usages': [(0x0C, 0x41)]}],
        }
        # Press Return on report 1, then send unrelated report 2 -> Return must NOT re-trigger
        self.assertEqual(nav._decode_layout('dev', layout, bytes([1, 1])), ['Return'])
        self.assertEqual(nav._decode_layout('dev', layout, bytes([2, 255])), [])
        self.assertEqual(nav._decode_layout('dev', layout, bytes([1, 1])), [])
        # Absolute wheel wrap 255 -> 0 is +1 (Down), not -255 (5x Up)
        self.assertEqual(nav._decode_layout('dev', layout, bytes([2, 0])), ['Down'])
        # Array release value 0 with min=0 must not trigger Return
        self.assertEqual(nav._decode_layout('dev', layout, bytes([3, 0])), [])

    def test_mediakeys_started_full_queue_and_array_release(self):
        layouts = {0: [(0, 8, 1, False, 0, [(0x0C, 0xCD)])]}
        self.assertEqual(mediakeys.pressed_usages(layouts, b'\x00'), set())

        mk = mediakeys.MediaKeys([])
        try:
            for _ in range(16):
                mk.pending.put_nowait('PlayPause')
            with mock.patch('os.open', return_value=99), mock.patch('os.close'):
                mk.started()  # must not raise queue.Full
        finally:
            mk.active = False
            mk.close()

    def test_aa_navigation_close_and_session_cleanup(self):
        class StoppedTransport:
            ready = False
            closed = False

            def stopped(self):
                return True

            def send(self, *args, **kwargs):
                raise RuntimeError('AAP transport is not active')

            def close(self):
                self.closed = True

        bridge = aa_nav.NavigationBridge(channel=5, feed=mock.MagicMock())
        bridge.last_status = aa_nav.STATUS_NAVIGATION
        t = StoppedTransport()
        bridge.close(t)  # must not raise RuntimeError

        # Session.close() must still close transport even if navigation.close raises
        sess = object.__new__(aa_session.Session)
        sess.running = True
        sess.navigation = mock.MagicMock()
        sess.navigation.close.side_effect = RuntimeError('boom')
        sess.media = {}
        sess.early_notifications = []
        sess.input = sess.media_keys = sess.commands = sess.vehicle_theme = None
        sess.transport = t
        with self.assertRaises(RuntimeError):
            sess.close()
        self.assertTrue(t.closed)

        # Malformed navigation snapshot must not crash pump()
        bad_feed = mock.MagicMock()
        bad_feed.poll.return_value = {'navigation': {'state': 'active', 'maneuverDistanceMeters': 'nan'}}
        bridge2 = aa_nav.NavigationBridge(channel=5, feed=bad_feed)
        bridge2.last_poll = 0.0
        ok_transport = mock.MagicMock()
        bridge2.pump(ok_transport)

    def test_aa_input_negative_coordinates_clamped(self):
        handler = object.__new__(aa_input.InputHandler)
        handler.service = types.SimpleNamespace(touch_width=800, touch_height=480)
        handler.video_width = 800
        handler.video_height = 480
        handler.origin = (0, 0)
        handler.box = (0, 0, 800, 480)
        handler.width = 800
        handler.height = 480
        # Proto2 negative int32 (-5) encoded as 10-byte 64-bit two's complement varint
        neg5 = (1 << 64) - 5
        pointer_bytes = aa_pb.field(1, neg5) + aa_pb.field(2, neg5)
        handler.point(aa_pb.Message(pointer_bytes))
        self.assertEqual((handler.x, handler.y), (0, 0))

    def test_aa_protobuf_packed_varint_enforces_limit_early(self):
        payload = aa_pb.field(1, b'\x01' * (aa_pb.MAX_FIELDS + 10))
        with self.assertRaises(ValueError):
            aa_pb.Message(payload).integers(1)


if __name__ == '__main__':
    unittest.main()
