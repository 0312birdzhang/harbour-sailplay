import unittest
import struct
from carplay_proto.airplaytiming import timing_response


class TimingTests(unittest.TestCase):
    def test_response_echoes_transmit_time_and_uses_monotonic_fixed_point(self):
        request = b'\x80\xd2\x00\x07' + bytes(20) + struct.pack('>Q',123)
        response = timing_response(request,1000000000,1500000000)
        self.assertEqual(response[:4],b'\x80\xd3\x00\x07')
        self.assertEqual(struct.unpack('>QQQ',response[8:]),(123,1 << 32,(1 << 32)+(1 << 31)))
        self.assertIsNone(timing_response(request[:20],0,0))
        self.assertIsNone(timing_response(response,0,0))

    def test_rtcp_and_classic_48b_ntp_apply_epoch_offset(self):
        epoch = 3900000000
        rtcp_req = b'\x80\xd2\x00\x07' + bytes(20) + struct.pack('>Q', 456)
        rtcp_resp = timing_response(rtcp_req, 1000000000, 1500000000, epoch_offset_secs=epoch)
        self.assertEqual(struct.unpack('>QQQ', rtcp_resp[8:]),
                         (456, (epoch + 1) << 32, ((epoch + 1) << 32) + (1 << 31)))

        ntp_req = bytes([0x23, 0, 4, 0]) + bytes(36) + struct.pack('>Q', 789)
        ntp_resp = timing_response(ntp_req, 2000000000, 2500000000, epoch_offset_secs=epoch)
        self.assertEqual(len(ntp_resp), 48)
        self.assertEqual(ntp_resp[0], 0x24)
        self.assertEqual(ntp_resp[1], 1)
        self.assertEqual(ntp_resp[12:16], b'XNU1')
        self.assertEqual(struct.unpack('>QQQQ', ntp_resp[16:48]),
                         ((epoch + 2) << 32, 789, (epoch + 2) << 32, ((epoch + 2) << 32) + (1 << 31)))
