"""Unit tests for the 6 CarVeX firmware-alignment additions."""
import socket
import struct
import unittest

from carplay_proto.airplaytiming import timing_response
from carplay_proto.audio import select_audio_format_mask
from carplay_proto.endpoint_fusion import EndpointFusion
from carplay_proto.iaptunnel import IAPTunnel
from carplay_proto.identification import (
    IdentificationState,
    MSG_CANCEL_IDENTIFICATION,
    MSG_IDENTIFICATION_ACCEPTED,
    MSG_IDENTIFICATION_INFO,
    MSG_IDENTIFICATION_REJECTED,
    MSG_IDENTIFICATION_UPDATE,
    MSG_START_IDENTIFICATION,
    build_identification_rejected,
)
from carplay_proto.rtspclient import RTSPClient
from carplay_proto.stage_diagnostics import StageTracker
from carplay_proto.wire import Frame, encode_param
from carplay_proto.wireless import StartSession, WifiConfiguration


class CarVeXAlignmentTests(unittest.TestCase):
    # 1. Identification contract
    def test_identification_full_contract_and_update(self):
        state = IdentificationState(transport='bluetooth')
        start = state.start()
        self.assertEqual(start.message_id, MSG_START_IDENTIFICATION)
        self.assertEqual(state.state, 1)

        body = b''.join([
            encode_param(0, b'TestHU\x00'),
            encode_param(1, b'ModelX\x00'),
            encode_param(2, b'Maker\x00'),
            encode_param(3, b'SN12345\x00'),
            encode_param(4, b'1.0\x00'),
            encode_param(5, b'HW1\x00'),
            encode_param(6, struct.pack('>HH', 0x5703, 0x4301)),
            encode_param(7, struct.pack('>HH', 0x5702, 0x4300)),
            encode_param(8, b'\x02'),
            encode_param(9, struct.pack('>H', 500)),
            encode_param(12, b'en\x00'),
            encode_param(13, b'en\x00'),
            encode_param(17, b'\x00\x04\x00\x00'),
        ])
        accepted, reply, summary = state.process_info(Frame(MSG_IDENTIFICATION_INFO, body), strict=True)
        self.assertTrue(accepted)
        self.assertEqual(reply.message_id, MSG_IDENTIFICATION_ACCEPTED)
        self.assertEqual(summary['required_success_count'], 12)
        self.assertTrue(state.is_incoming_declared(0x5703))
        self.assertFalse(state.is_incoming_declared(0x5702))
        self.assertTrue(state.is_outgoing_declared(0x5702))

        updated = state.process_update(Frame(MSG_IDENTIFICATION_UPDATE, encode_param(12, b'zh\x00')))
        self.assertEqual(updated, ['current_language'])
        self.assertEqual(state.fields['current_language'], 'zh')

        state.cancel()
        self.assertEqual(state.state, 0)

    def test_identification_rejected_void_tlv_and_odd_msg_list(self):
        state = IdentificationState(transport='bluetooth')
        state.start()
        bad_frame = Frame(MSG_IDENTIFICATION_INFO, encode_param(6, b'\x57'))
        accepted, reply, summary = state.process_info(bad_frame, strict=False)
        self.assertFalse(accepted)
        self.assertEqual(state.state, 3)
        self.assertEqual(reply.message_id, MSG_IDENTIFICATION_REJECTED)
        # Void TLV: 4 bytes (len=4, id=6, no invented reason payload)
        self.assertEqual(reply.body, struct.pack('>HH', 4, 6))
        self.assertIn('odd_msg_list:6', summary['local_rejection_reasons'])

    def test_build_identification_rejected_message_lists(self):
        frame = build_identification_rejected(
            rejected_field_ids=(8,),
            rejected_sent_ids=(0x4301, 0x00FF),
            rejected_received_ids=(0x5702,),
        )
        params = frame.parameters()
        self.assertEqual([(p.id, p.payload) for p in params], [
            (8, b''),
            (6, struct.pack('>H', 0x4301)),
            (7, struct.pack('>H', 0x5702)),
        ])

    # 2. RTSPClient stop gate & whole-session TEARDOWN
    def test_rtsp_whole_session_teardown_and_close_gate(self):
        a, b = socket.socketpair()
        try:
            client = RTSPClient(a)
            b.sendall(b'RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Length: 0\r\n\r\n')
            status = client.teardown_session(timeout=2.0)
            self.assertEqual(status, 200)
            sent = b.recv(4096)
            self.assertTrue(sent.startswith(b'TEARDOWN / RTSP/1.0\r\n'))
            self.assertIn(b'Content-Length: 0\r\n', sent)
            with self.assertRaises(OSError):
                client.request('POST', '/feedback')
        finally:
            a.close()
            b.close()

    # 3. Endpoint fusion with generation guard & freeze
    def test_endpoint_fusion_generation_and_ordering(self):
        fusion = EndpointFusion()
        gen = fusion.reset()
        wifi = WifiConfiguration('CarAP', 'secret', 2, 36)
        self.assertTrue(fusion.offer_wifi(wifi, generation=gen))
        self.assertTrue(fusion.offer_gateway_fallback('192.168.1.1', 7000, generation=gen))
        self.assertTrue(fusion.offer_bonjour('fe80::1', 7000, generation=gen))
        ss = StartSession(wifi, ['fe80::1', '192.168.1.2'], 7000, {})
        self.assertTrue(fusion.offer_start_session(ss, generation=gen))
        committed_wifi, candidates = fusion.commit(generation=gen)
        self.assertIs(committed_wifi, wifi)
        self.assertEqual([(c.address, c.port, c.source) for c in candidates], [
            ('192.168.1.2', 7000, 'iap2-4301'),
            ('fe80::1', 7000, 'bonjour'),
            ('192.168.1.1', 7000, 'gateway-fallback'),
        ])
        # Frozen after commit
        self.assertFalse(fusion.offer_bonjour('192.168.1.9', 7000, generation=gen))

    # 4. iAP tunnel single failure notification
    def test_iap_tunnel_notifies_failure_once(self):
        errors = []
        tunnel = IAPTunnel(
            run_link=lambda sock, stop: stop.wait(1),
            send=lambda data: (_ for _ in ()).throw(RuntimeError('boom')),
            on_failure=errors.append,
        )
        try:
            tunnel._notify_failure(RuntimeError('first'))
            tunnel._notify_failure(RuntimeError('second'))
            self.assertEqual(len(errors), 1)
        finally:
            tunnel.close()

    # 5. Audio capability selection (24A446 spec 12 R-12.1..R-12.5) & RTP timing
    def test_audio_capability_selection_order_and_fallbacks(self):
        # Unspecified audioType before exact match shadows the exact match
        info = {'audioFormats': [
            {'type': 102, 'audioOutputFormats': 0},
            {'type': 102, 'audioType': 'media', 'audioOutputFormats': 8388608},
        ]}
        self.assertEqual(select_audio_format_mask(info, 102, 'media'), (0, True))

        # Exact match with mask=0 stops without scanning later non-zero exact match
        info = {'audioFormats': [
            {'type': 102, 'audioType': 'media', 'audioOutputFormats': 0},
            {'type': 102, 'audioType': 'media', 'audioOutputFormats': 8388608},
        ]}
        self.assertEqual(select_audio_format_mask(info, 102, 'media'), (0, False))

        # Two prior defaults: later default overwrites earlier, even with 0
        info = {'manufacturer': 'Apple Inc.', 'audioFormats': [
            {'type': 102, 'audioType': 'default', 'audioOutputFormats': 8388608},
            {'type': 102, 'audioType': 'default', 'audioOutputFormats': 0},
            {'type': 102, 'audioType': 'media', 'audioOutputFormats': 0},
        ]}
        self.assertEqual(select_audio_format_mask(info, 102, 'media'), (0, False))

        # Apple prefix enables fallback to prior default; non-Apple does not; default after stop unused
        apple_info = {'manufacturer': 'Apple Inc.', 'audioFormats': [
            {'type': 102, 'audioType': 'default', 'audioOutputFormats': 8388608},
            {'type': 102, 'audioType': 'media', 'audioOutputFormats': 0},
        ]}
        self.assertEqual(select_audio_format_mask(apple_info, 102, 'media'), (8388608, True))

        non_apple = {'manufacturer': 'Roylyl', 'audioFormats': apple_info['audioFormats']}
        self.assertEqual(select_audio_format_mask(non_apple, 102, 'media'), (0, False))

        default_after_stop = {'manufacturer': 'Apple Inc.', 'audioFormats': [
            {'type': 102, 'audioType': 'media', 'audioOutputFormats': 0},
            {'type': 102, 'audioType': 'default', 'audioOutputFormats': 8388608},
        ]}
        self.assertEqual(select_audio_format_mask(default_after_stop, 102, 'media'), (0, False))

    def test_rtp_timing_rejects_bad_version(self):
        bad = b'\x00\xd2' + bytes(30)
        self.assertIsNone(timing_response(bad, 1000, 2000))
        good = b'\x80\xd2' + bytes(30)
        resp = timing_response(good, 1000, 2000)
        self.assertEqual(len(resp), 32)
        self.assertEqual(resp[:4], b'\x80\xd3\x00\x07')

    # 6. Stage diagnostics
    def test_stage_tracker_records_first_failure_only(self):
        ticks = iter([10.0, 10.1, 10.25, 10.5])
        tracker = StageTracker(attempt_id='abc123', clock=lambda: next(ticks))
        tracker.enter('SYN_SYNACK_ACK', last_tx='SYNACK', next_expected='ACK')
        tracker.fail('out_of_window_ack')
        tracker.fail('later_socket_eof', stage='RTSP_SETUP')
        summary = tracker.format_summary()
        self.assertIn('firstFailureStage=SYN_SYNACK_ACK', summary)
        self.assertIn('reason=out_of_window_ack', summary)
        self.assertIn('lastTx=SYNACK', summary)


if __name__ == '__main__':
    unittest.main()
