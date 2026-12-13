import struct
import unittest
from unittest.mock import Mock, mock_open, patch
from carplay_proto.videodemo import ScreenEncoder, demo_frames, describe_params
from carplay_proto import crypto


class VideoDemoTests(unittest.TestCase):
    def test_display_failure_cancels_audio_before_close(self):
        import threading
        from carplay_proto.videodemo import run_demo
        started = threading.Event()
        stopped = threading.Event()
        order = []

        def prepare():
            started.set()
            if stopped.wait(2):
                order.append('cancelled')

        def fail(**kwargs):
            self.assertTrue(started.wait(2))
            raise RuntimeError('display failed')

        with patch('carplay_proto.videodemo.UiCommands'), \
             patch('carplay_proto.mediakeys.MediaKeys'), patch('carplay_proto.touch.TouchInput'), \
             patch('carplay_proto.projectionpower.ProjectionPower'), patch('carplay_proto.vehicletheme.VehicleTheme'), \
             patch('carplay_proto.callaudio.CallAudioRouter'), patch('carplay_proto.mobiledata.MobileDataKeeper'), \
             patch('carplay_proto.display.DisplayPipeline') as pipeline, patch('carplay_proto.audio.AudioSender') as audio:
            audio.return_value.stop = stopped
            audio.return_value.prepare.side_effect = prepare
            audio.return_value.close.side_effect = lambda: order.append('close')
            pipeline.return_value.start.side_effect = fail
            info = {'displays': [{'widthPixels': 1920, 'heightPixels': 720, 'uuid': 'display'}]}
            with self.assertRaisesRegex(RuntimeError, 'display failed'):
                run_demo(Mock(), 'receiver', None, bytes(32), {'eventPort': 1}, info, live=True)
        self.assertEqual(order, ['cancelled', 'close'])

    def test_only_marelli_carline_units_get_the_call_workarounds(self):
        from carplay_proto.videodemo import marelli_carline
        self.assertTrue(marelli_carline({'model':'Fiat CARLINE_13'}))
        for info in ({}, {'model':None}, {'model':'Honda CIVIC'}, {'manufacturer':'Marelli','model':'Other'}):
            self.assertFalse(marelli_carline(info))

    def test_desay_uses_legacy_headers_without_changing_honda(self):
        from carplay_proto.videodemo import screen_packet_profile
        self.assertEqual(screen_packet_profile({'model':'WILDLANDER'}),'legacy')
        self.assertEqual(screen_packet_profile({'manufacturer':'Desay SV'}),'legacy')
        self.assertEqual(screen_packet_profile({'manufacturer':'Honda','model':'CIVIC'}),'ios')
        self.assertEqual(screen_packet_profile({}),'ios')

    def test_legacy_header_matches_pre_merge_wire_format(self):
        encoder=ScreenEncoder(bytes(32),1,packet_profile='legacy')
        config=encoder.config(b'abcd',1920,720,1500000000)
        expected=bytearray(128)
        struct.pack_into('<I',expected,0,4)
        expected[4],expected[6]=1,4
        struct.pack_into('<ff',expected,16,1920,720)
        self.assertEqual(config,bytes(expected)+b'abcd')
        frame=encoder.frame([b'\x65\x80'],1500000000,1920,720)
        expected=bytearray(128)
        struct.pack_into('<I',expected,0,22)
        struct.pack_into('<Q',expected,8,(1<<32)+(1<<31))
        self.assertEqual(frame[:128],bytes(expected))

    def test_record_precedes_stream_setup_for_native_receiver(self):
        from carplay_proto.videodemo import run_demo
        client = Mock()
        def request(method, *args, **kwargs):
            if method == 'SETUP':
                raise RuntimeError('stop after observing stream setup')
            return 200, {}, b''
        client.request.side_effect = request
        info = {'displays': [{'widthPixels': 1920, 'heightPixels': 720, 'uuid': 'display'}]}
        with patch('builtins.open', mock_open(read_data=b'')), \
             patch('carplay_proto.videodemo.demo_frames', return_value=(b'', [])), \
             patch('carplay_proto.videodemo.DemoEvents'):
            with self.assertRaisesRegex(RuntimeError, 'stop after observing'):
                run_demo(client, 'receiver', None, bytes(32), {'eventPort': 1}, info, path='demo')
        self.assertEqual([call.args[0] for call in client.request.call_args_list],
                         ['RECORD', 'SETUP', 'TEARDOWN'])

    def test_live_media_starts_and_closes_call_routing_for_the_session_head_unit(self):
        from carplay_proto.videodemo import run_demo
        client = Mock()
        def request(method, *args, **kwargs):
            if method == 'SETUP':
                raise RuntimeError('stop after starting call routing')
            return 200, {}, b''
        client.request.side_effect = request
        info = {'displays': [{'widthPixels': 1920, 'heightPixels': 720, 'uuid': 'display'}]}
        with patch('carplay_proto.displaysettings.publish_display'), \
             patch('carplay_proto.displaysettings.load_settings', return_value=(1920, 720, 30)), \
             patch('carplay_proto.videodemo.DemoEvents'), \
             patch('carplay_proto.videodemo.UiCommands'), \
             patch('carplay_proto.mediakeys.MediaKeys'), \
             patch('carplay_proto.touch.TouchInput'), \
             patch('carplay_proto.vehicletheme.VehicleTheme') as theme, \
             patch('carplay_proto.projectionpower.ProjectionPower'), \
             patch('carplay_proto.display.DisplayPipeline') as pipeline, \
             patch('carplay_proto.audio.AudioSender'), \
             patch('carplay_proto.mobiledata.MobileDataKeeper') as mobile_data, \
             patch('carplay_proto.callaudio.CallAudioRouter') as router:
            pipeline.return_value.frames.return_value = iter([(b'config', [b'frame'])])
            with self.assertRaisesRegex(RuntimeError, 'stop after starting call routing'):
                run_demo(client, 'receiver', None, bytes(32), {'eventPort': 1}, info,
                         live=True, bluetooth_device='/org/bluez/hci1/dev_CURRENT_HU')
        router.assert_called_once_with('/org/bluez/hci1/dev_CURRENT_HU', keep_connected=False)
        router.return_value.start.assert_called_once()
        router.return_value.close.assert_called_once()
        mobile_data.return_value.start.assert_called_once()
        mobile_data.return_value.close.assert_called_once()
        theme.return_value.start.assert_called_once()
        theme.return_value.close.assert_called_once()

    def test_multislice_and_mixed_start_codes(self):
        data = b'\x00\x00\x00\x01\x67\x42\x00\x1f\x00\x00\x01\x68\x01'
        data += b'\x00\x00\x01\x65\x80\xaa\x00\x00\x00\x01\x65\x40\xbb'
        data += b'\x00\x00\x01\x41\x80\xcc'
        config,frames = demo_frames(data)
        self.assertEqual(config[:6],b'\x01\x42\x00\x1f\xff\xe1')
        self.assertEqual([len(f) for f in frames],[2,1])

    def test_frame_independent_aead_and_counter(self):
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from cryptography.hazmat.primitives import hashes
        shared = bytes(range(32))
        key = HKDF(algorithm=hashes.SHA512(),length=32,salt=b'DataStream-Salt42',
                   info=b'DataStream-Output-Encryption-Key').derive(shared)
        encoder = ScreenEncoder(shared,42)
        nal = b'\x65\x80'+bytes(range(256))*100
        for counter in range(2):
            packet = encoder.frame([nal],1500000000,1920,720)
            self.assertEqual(len(packet),struct.unpack_from('<I',packet)[0]+128)
            self.assertEqual(packet[4:6],b'\x00\x10')
            self.assertEqual(struct.unpack_from('<ff',packet,40),(1920,720))
            plain = ChaCha20Poly1305(key).decrypt(crypto.nonce64(counter),packet[128:],packet[:128])
            self.assertEqual(plain,struct.pack('>I',len(nal))+nal)
            self.assertEqual(struct.unpack_from('<Q',packet,8)[0],(1<<32)+(1<<31))

    def test_configuration_is_plaintext_and_dimensions_are_float(self):
        packet = ScreenEncoder(bytes(32),1).config(b'abcd',1920,720,1500000000)
        self.assertEqual(packet[4],1)
        self.assertEqual(packet[6:8],b'\x16\x01')
        self.assertEqual(struct.unpack_from('<Q',packet,8)[0],(1<<32)+(1<<31))
        self.assertEqual(struct.unpack_from('<ff',packet,16),(1920,720))
        self.assertEqual(struct.unpack_from('<ff',packet,56),(1919,719))
        self.assertEqual(packet[128:],b'abcd')

    def test_non_idr_frame_is_not_flagged(self):
        packet = ScreenEncoder(bytes(32),1).frame([b'\x41\x9a'],0,1920,720)
        self.assertEqual(packet[4:6],b'\x00\x00')

    def test_describe_params_shortens_binary_payloads(self):
        summary = describe_params({'data': bytes(range(70)), 'n': [b'\x01', 2]}, limit=4)
        self.assertEqual(summary, {'data': 'bytes[70]:00010203...', 'n': ['bytes[1]:01', 2]})

    def test_live_audio_prepare_runs_before_screen_setup_and_drains_stale_fifo(self):
        import plistlib
        from carplay_proto.videodemo import run_demo
        order = []
        client = Mock()
        client.sock.sock.getpeername.return_value = ('192.168.1.2', 7000)

        def request(method, path, body=b'', headers=None):
            if method == 'SETUP':
                payload = plistlib.loads(body)
                stype = payload['streams'][0]['type']
                order.append('SETUP-{}'.format(stype))
                if stype == 110:
                    reply = {'streams': [{'type': 110, 'dataPort': 5000}]}
                else:
                    reply = {'streams': [{'type': stype, 'dataPort': 5001, 'controlPort': 5002}]}
                return 200, {}, plistlib.dumps(reply, fmt=plistlib.FMT_BINARY)
            order.append(method)
            if method == 'POST' and path == '/command':
                return 200, {}, plistlib.dumps({'status': 0}, fmt=plistlib.FMT_BINARY)
            return 200, {}, b''

        client.request.side_effect = request
        display = {'widthPixels': 2264, 'heightPixels': 976, 'uuid': 'display',
                   'viewAreas': [{}, {'safeArea': {'originXPixels': 160, 'widthPixels': 1920}}]}
        info = {'displays': [display]}
        with patch('carplay_proto.displaysettings.publish_display') as publish, \
             patch('carplay_proto.displaysettings.load_settings', return_value=(2264, 976, 30)), \
             patch('carplay_proto.videodemo.DemoEvents') as events_cls, \
             patch('carplay_proto.videodemo.UiCommands'), \
             patch('carplay_proto.videodemo.ScreenFeedback') as feedback_cls, \
             patch('carplay_proto.videodemo.connect') as connect_fn, \
             patch('carplay_proto.screenstream.ScreenStream') as screen_cls, \
             patch('carplay_proto.mediakeys.MediaKeys'), \
             patch('carplay_proto.touch.TouchInput'), \
             patch('carplay_proto.vehicletheme.VehicleTheme'), \
             patch('carplay_proto.projectionpower.ProjectionPower'), \
             patch('carplay_proto.display.DisplayPipeline') as pipeline_cls, \
             patch('carplay_proto.audio.AudioSender') as audio_cls, \
             patch('carplay_proto.mobiledata.MobileDataKeeper'), \
             patch('carplay_proto.callaudio.CallAudioRouter'):
            def connect_events(address, port, interface, shared, handler):
                command = {'type': 'updateViewArea', 'params': {'uuid': 'display', 'viewAreaIndex': 1}}
                self.assertEqual(handler(command), {'status': 0})
                self.assertEqual(handler(command), {'status': 0})
                command['params']['viewAreaIndex'] = 2
                self.assertEqual(handler(command), {'status': -6705})
                command['params'] = {'uuid': 'cluster', 'viewAreaIndex': 0}
                self.assertEqual(handler(command), {'status': -6705})
                return events_cls.return_value

            events_cls.side_effect = connect_events
            events_cls.return_value.stop.is_set.return_value = False
            feedback_cls.return_value.stop.is_set.return_value = False
            audio = audio_cls.return_value
            audio.stop.is_set.return_value = False
            audio.description.return_value = {'type': 102}
            audio.prepare.side_effect = lambda: order.append('audio-prepare')
            connect_fn.return_value.sock = Mock()
            pipeline = pipeline_cls.return_value
            pipeline.frames.side_effect = [
                iter([(b'cfg0', [b'\x65\x80stale'])]),
                iter([(b'cfg1', [b'\x65\x80fresh'])]),
            ]
            pipeline.drain.side_effect = lambda: (order.append('drain'), 40960)[1]
            pipeline.request_keyframe.side_effect = lambda: order.append('keyframe')
            screen_cls.return_value.send.return_value = True

            run_demo(client, 'receiver', None, bytes(32), {'eventPort': 1}, info, live=True)

        self.assertLess(order.index('audio-prepare'), order.index('SETUP-110'))
        self.assertEqual(order.count('SETUP-110'), 1)
        pipeline.start.assert_called_once_with(display=display)
        publish.assert_called_once_with(display, insets=(160, 0, 184, 0))
        self.assertIn('drain', order)
        self.assertIn('keyframe', order)
        self.assertEqual(pipeline.frames.call_count, 2)
        sent_nals = [call.args[1] for call in screen_cls.return_value.send.call_args_list]
        self.assertEqual(sent_nals, [[b'\x65\x80fresh']])

    def test_screen_encoder_applies_ntp_epoch_offset(self):
        epoch = 3900000000
        encoder = ScreenEncoder(bytes(32), 1, epoch_offset_secs=epoch)
        cfg = encoder.config(b'abcd', 1920, 720, 1500000000)
        frame = encoder.frame([b'\x65\x80'], 2500000000, 1920, 720)
        self.assertEqual(struct.unpack_from('<Q', cfg, 8)[0], ((epoch + 1) << 32) + (1 << 31))
        self.assertEqual(struct.unpack_from('<Q', frame, 8)[0], ((epoch + 2) << 32) + (1 << 31))

    def test_arm_hid_devices_sends_hid_set_input_mode_for_each_device(self):
        import plistlib
        from carplay_proto.videodemo import arm_hid_devices
        client = Mock()
        client.request.return_value = (200, {}, b'')
        info = {'hidDevices': [{'uuid': '0'}, {'uuid': '1'}, {'name': 'no-uuid'}]}
        arm_hid_devices(client, info)
        self.assertEqual(client.request.call_count, 2)
        sent = [plistlib.loads(call.args[2]) for call in client.request.call_args_list]
        self.assertEqual(sent, [
            {'type': 'hidSetInputMode', 'params': {'uuid': '0', 'hidInputMode': 0}},
            {'type': 'hidSetInputMode', 'params': {'uuid': '1', 'hidInputMode': 0}},
        ])


class SessionCleanupTests(unittest.TestCase):
    def test_close_failure_preserves_session_error_and_closes_remaining_resources(self):
        from unittest.mock import Mock
        from carplay_proto.videodemo import close_session_resources

        audio = Mock()
        audio.close.side_effect = RuntimeError('audio close failed')
        pipeline = Mock()
        events = Mock()

        with self.assertRaisesRegex(ValueError, 'original session error'):
            try:
                raise ValueError('original session error')
            finally:
                close_session_resources((('audio', audio), ('pipeline', pipeline),
                                         ('events', events)))
        pipeline.close.assert_called_once_with()
        events.close.assert_called_once_with()
