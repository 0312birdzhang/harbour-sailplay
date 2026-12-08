import plistlib
import socket
import struct
import threading
import unittest
from unittest.mock import Mock

from carplay_proto.nativecrypto import NativeChaCha
from carplay_proto.telephony import TelephonyCallRouter, TelephonyCipher, telephony_format


TOYOTA_INFO = {
    'model': 'CAR MULTIMEDIA',
    'audioFormats': [
        {'audioOutputFormats': 8388608, 'audioType': 'media', 'type': 102},
        {'audioInputFormats': 1879048528, 'audioOutputFormats': 1879048528,
         'audioType': 'telephony', 'type': 100},
    ],
}


class FakeTransport:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(('127.0.0.1', 0))
        self.sock.connect(('127.0.0.1', self.sock.getsockname()[1]))


class FakeClient:
    def __init__(self, hu_port):
        self.sock = FakeTransport()
        self.hu_port = hu_port
        self.requests = []

    def request(self, method, path, body=b'', headers=None):
        payload = plistlib.loads(body) if body else {}
        self.requests.append((method, path, payload))
        if method == 'SETUP':
            stream = payload['streams'][0]
            reply = {'streams': [{
                'type': stream['type'],
                'dataPort': self.hu_port,
                'streamConnectionID': stream['streamConnectionID'],
            }]}
            return 200, {}, plistlib.dumps(reply, fmt=plistlib.FMT_BINARY)
        if method == 'POST' and path == '/command':
            return 200, {}, plistlib.dumps({'status': 0}, fmt=plistlib.FMT_BINARY)
        return 200, {}, b''


class TelephonyAudioTests(unittest.TestCase):
    def test_telephony_format_negotiates_16khz_mono_for_toyota(self):
        fmt = telephony_format(TOYOTA_INFO)
        self.assertEqual(fmt, {'audioFormat': 0x10, 'sr': 16000, 'ch': 1, 'spf': 320})

    def test_telephony_format_returns_none_when_unsupported(self):
        self.assertIsNone(telephony_format({'audioFormats': [
            {'audioOutputFormats': 32768, 'audioType': 'media', 'type': 100},
        ]}))

    def test_cipher_bidirectional_seal_and_open_roundtrip(self):
        shared = bytes(range(32))
        stream_id = 123456789
        phone = TelephonyCipher(shared, stream_id)
        pcm_le = struct.pack('<4h', 1000, -2000, 12345, -32000)

        # Phone -> HU (output key)
        packet = phone.seal_pcm(pcm_le)
        header, sealed, nonce = packet[:12], packet[12:-8], packet[-8:]
        hu_rx = NativeChaCha(phone.tx_cipher.key)
        pcm_be = hu_rx.open(bytes(4) + nonce, sealed, header[4:12])
        self.assertEqual(struct.unpack('>4h', pcm_be), (1000, -2000, 12345, -32000))

        # HU -> Phone (input key)
        hu_tx = NativeChaCha(phone.rx_cipher.key)
        in_header = struct.pack('>BBHII', 128, 100, 7, 320, 0)
        in_nonce = (42).to_bytes(8, 'little')
        in_sealed = hu_tx.seal(bytes(4) + in_nonce, pcm_be, in_header[4:12])
        decrypted_le = phone.open_packet(in_header + in_sealed + in_nonce)
        self.assertEqual(decrypted_le, pcm_le)

        # Corrupted tag must fail authentication
        corrupted = bytearray(in_header + in_sealed + in_nonce)
        corrupted[15] ^= 0xff
        with self.assertRaises(ValueError):
            phone.open_packet(bytes(corrupted))

    def test_telephony_router_full_call_lifecycle_suspends_and_reopens_media(self):
        hu_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        hu_sock.bind(('127.0.0.1', 0))
        self.addCleanup(hu_sock.close)
        client = FakeClient(hu_sock.getsockname()[1])
        self.addCleanup(client.sock.sock.close)

        modes = {
            'appStates': [{'appStateID': 1, 'entity': 0, 'speechMode': -1},
                          {'appStateID': 2, 'entity': 0}, {'appStateID': 3, 'entity': 0}],
            'resources': [{'resourceID': 1, 'entity': 1, 'permanentEntity': 1},
                          {'resourceID': 2, 'entity': 1, 'permanentEntity': 1}],
        }
        mode_lock = threading.RLock()
        mode_revision = [0]
        media_audio = Mock()
        media_audio.suspend.return_value = True
        media_audio.reopen.return_value = True

        router = TelephonyCallRouter(
            client, bytes(32), TOYOTA_INFO, modes, mode_lock, mode_revision,
            media_audio=media_audio, log=Mock(), spawn_bridge=False)
        router.voice = Mock()

        # 1. Outgoing call starts
        router.voice.GetAll.return_value = {'voiceCalls': ['/call/1']}
        router.poll()
        self.assertIsNotNone(router.stream)
        media_audio.suspend.assert_called_once_with(client)
        self.assertEqual(modes['appStates'][1]['entity'], 1)
        self.assertEqual([m for m, _, _ in client.requests], ['POST', 'SETUP'])
        setup_stream = client.requests[1][2]['streams'][0]
        self.assertEqual(setup_stream['type'], 100)
        self.assertEqual(setup_stream['audioType'], 'telephony')
        self.assertTrue(setup_stream['input'])
        self.assertEqual(setup_stream['sr'], 16000)

        # 2. Call ends
        router.voice.GetAll.return_value = {'voiceCalls': []}
        router.poll()
        self.assertIsNone(router.stream)
        self.assertEqual(modes['appStates'][1]['entity'], 0)
        media_audio.reopen.assert_called_once()
        self.assertEqual([m for m, _, _ in client.requests], ['POST', 'SETUP', 'TEARDOWN', 'POST'])


if __name__ == '__main__':
    unittest.main()
