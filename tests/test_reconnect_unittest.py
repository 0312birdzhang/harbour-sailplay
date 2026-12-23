import importlib.util
import errno
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location('reconnect_car',
    Path(__file__).resolve().parents[1] / 'scripts' / 'reconnect-car.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ConfiguredHeadUnitTests(unittest.TestCase):
    def test_busy_sdp_connection_retries_with_a_fresh_socket(self):
        with patch('android_auto.bluetooth.find_channel', side_effect=[OSError(errno.EALREADY, 'busy'), 9]) as sdp, \
                patch.object(module.time, 'sleep') as sleep:
            self.assertEqual(module.wake_android_auto('local', 'remote'), 9)
        self.assertEqual(sdp.call_count, 2)
        sleep.assert_called_once_with(.5)
        self.assertTrue(all(call.kwargs['timeout'] == 10 for call in sdp.call_args_list))

    def test_sdp_retries_are_bounded_and_preserve_terminal_errors(self):
        for number, count in ((errno.EINPROGRESS, 3), (errno.EALREADY, 3), (errno.EACCES, 1)):
            error = OSError(number, 'Bluetooth connection failed')
            with self.subTest(number=number), \
                    patch('android_auto.bluetooth.find_channel', side_effect=error) as sdp, \
                    patch.object(module.time, 'sleep') as sleep, self.assertRaises(OSError) as raised:
                module.wake_android_auto('local', 'remote')
            self.assertIs(raised.exception, error)
            self.assertEqual(sdp.call_count, count)
            self.assertEqual(sleep.call_count, count - 1)

    def test_extracts_device_from_systemd_execstart(self):
        target = '/org/bluez/hci1/dev_EC_A7_AD_81_EA_86'
        self.assertEqual(module.configured_device(
            'ExecStart={ path=/usr/bin/python3 ; argv[]=python3 probe --device ' + target + ' --sustained ; }'), target)

    def test_service_without_target_uses_discovery(self):
        self.assertIsNone(module.configured_device('ExecStart=python3 probe --seconds 0'))

    def test_packaged_service_has_no_vehicle_address(self):
        service = Path(__file__).resolve().parents[1] / 'rpm' / 'sailplay.service'
        self.assertNotIn('--device', service.read_text())

    def test_reconnect_wakes_android_auto_and_leaves_connected_carplay_head_units_to_the_service(self):
        target = '/org/bluez/hci1/dev_3C_28_6D_2C_FC_2E'
        adapter = '/org/bluez/hci1'
        for protocol, connected in (('android-auto', True), ('android-auto', False),
                                    ('auto', True), ('carplay', True), ('carplay', False)):
            with self.subTest(protocol=protocol, connected=connected):
                manager, properties, device = Mock(), Mock(), Mock()
                manager.GetManagedObjects.return_value = {}
                properties.Get.return_value = connected
                interfaces = {'org.freedesktop.DBus.ObjectManager': manager,
                              'org.freedesktop.DBus.Properties': properties,
                              'org.bluez.Device1': device, 'net.connman.Manager': manager}
                dbus = SimpleNamespace(SystemBus=Mock(), Boolean=bool, DBusException=RuntimeError,
                    Interface=lambda obj, name: interfaces[name])
                with patch.dict('sys.modules', {'dbus': dbus}), \
                        patch.object(module.subprocess, 'check_output', return_value='ExecStart=projection-service.py'), \
                        patch.object(module.subprocess, 'run'), \
                        patch.object(module.time, 'sleep'), \
                        patch.object(module, 'wait_for_carplay_record', return_value=True) as waited, \
                        patch.object(module, 'select_adapter', return_value=(adapter, target)), \
                        patch.object(module, 'selected_protocol', return_value=protocol), \
                        patch.object(module, 'projection_target', return_value=target), \
                        patch.object(module, 'authenticated_head_unit', return_value=False), \
                        patch.object(module, 'remember_head_unit'), \
                        patch('android_auto.bluez.select_head_unit', return_value=target), \
                        patch('android_auto.bluetooth.find_channel') as sdp, \
                        patch('android_auto.bluetooth.discover_head_units', return_value=({}, {})), \
                        patch('carplay_proto.wifidiscovery.ensure_wifi_powered'):
                    module.main()
                if protocol != 'carplay':
                    device.Connect.assert_not_called()
                    waited.assert_not_called()
                    sdp.assert_called_once()
                    self.assertEqual(sdp.call_args.kwargs['timeout'], 10)
                    if connected:
                        device.Disconnect.assert_called_once_with(timeout=10)
                    else:
                        device.Disconnect.assert_not_called()
                elif connected:
                    # Connected for audio only: the restarted service reconnects it once.
                    device.Disconnect.assert_not_called()
                    device.Connect.assert_not_called()
                    waited.assert_not_called()
                    sdp.assert_not_called()
                else:
                    device.Connect.assert_called_once_with(timeout=20)


class CarPlayReconnectOrderTests(unittest.TestCase):
    def run_main(self, connected, record=True, connect_error=None, connected_after=None):
        target, adapter = '/org/bluez/hci1/dev_2C_CC_7A_86_E4_B6', '/org/bluez/hci1'
        events = []
        manager, properties, device = Mock(), Mock(), Mock()
        manager.GetManagedObjects.return_value = {}
        properties.Get.return_value = connected
        device.Disconnect.side_effect = lambda **kwargs: events.append('disconnect')
        def connect(**kwargs):
            events.append('connect')
            if connect_error:
                raise connect_error
        device.Connect.side_effect = connect
        interfaces = {'org.freedesktop.DBus.ObjectManager': manager,
                      'org.freedesktop.DBus.Properties': properties,
                      'org.bluez.Device1': device, 'net.connman.Manager': manager}
        dbus = SimpleNamespace(SystemBus=Mock(), Boolean=bool, DBusException=RuntimeError,
                               Interface=lambda obj, name: interfaces[name])
        def run(command, **kwargs):
            events.append(command[1])
        def wait(props):
            events.append('record')
            return record
        with patch.dict('sys.modules', {'dbus': dbus}), \
                patch.object(module.subprocess, 'check_output', return_value='ExecStart=projection-service.py'), \
                patch.object(module.subprocess, 'run', side_effect=run), \
                patch.object(module, 'select_adapter', return_value=(adapter, target)), \
                patch.object(module, 'selected_protocol', return_value='carplay'), \
                patch.object(module, 'projection_target', return_value=target), \
                patch.object(module, 'authenticated_head_unit', return_value=True), \
                patch.object(module, 'remember_head_unit'), \
                patch.object(module, 'wait_for_carplay_record', side_effect=wait), \
                patch.object(module, 'wait_until_connected', return_value=bool(connected_after)), \
                patch.object(module.time, 'sleep', side_effect=lambda seconds: events.append('settle')), \
                patch('carplay_proto.wifidiscovery.ensure_wifi_powered'):
            module.main()
        return events

    def test_connected_head_unit_is_left_to_the_restarted_service(self):
        self.assertEqual(self.run_main(True), ['stop', 'start'])

    def test_crossed_connection_from_the_head_unit_is_not_an_error(self):
        class Crossed(RuntimeError):
            def get_dbus_name(self):
                return 'org.bluez.Error.Failed'
        self.assertEqual(self.run_main(False, connect_error=Crossed(), connected_after=True),
                         ['stop', 'start', 'record', 'connect'])

    def test_disconnected_head_unit_is_connected_after_the_service_start(self):
        self.assertEqual(self.run_main(False), ['stop', 'start', 'record', 'connect'])

    def test_already_connected_head_unit_is_not_an_error(self):
        class AlreadyConnected(RuntimeError):
            def get_dbus_name(self):
                return 'org.bluez.Error.AlreadyConnected'
        events = self.run_main(False, connect_error=AlreadyConnected())
        self.assertEqual(events, ['stop', 'start', 'record', 'connect'])

    def test_other_connect_errors_still_fail(self):
        class Refused(RuntimeError):
            def get_dbus_name(self):
                return 'org.bluez.Error.Failed'
        with self.assertRaises(Refused):
            self.run_main(False, connect_error=Refused())

    def test_connects_anyway_when_the_record_never_appears(self):
        self.assertEqual(self.run_main(False, record=False)[-1], 'connect')


class CarPlayRecordWaitTests(unittest.TestCase):
    def props(self, *answers):
        properties = Mock()
        properties.Get.side_effect = list(answers)
        return properties

    def test_returns_as_soon_as_the_phone_uuid_is_listed(self):
        sleeps = []
        props = self.props(['0000110a-0000-1000-8000-00805f9b34fb'],
                           ['0000110A-0000-1000-8000-00805F9B34FB', module.PHONE_UUID.upper()])
        self.assertTrue(module.wait_for_carplay_record(props, clock=lambda: 0.0, sleep=sleeps.append))
        self.assertEqual(sleeps, [.5])

    def test_gives_up_after_the_timeout(self):
        now = [0.0]
        def sleep(seconds):
            now[0] += seconds
        props = Mock()
        props.Get.return_value = []
        self.assertFalse(module.wait_for_carplay_record(props, timeout=2, clock=lambda: now[0], sleep=sleep))
        self.assertEqual(now[0], 2.0)

    def test_bluez_errors_count_as_not_registered_yet(self):
        props = self.props(RuntimeError('org.freedesktop.DBus.Error.ServiceUnknown'), [module.PHONE_UUID])
        self.assertTrue(module.wait_for_carplay_record(props, clock=lambda: 0.0, sleep=lambda s: None))


class CrossedConnectionWaitTests(unittest.TestCase):
    def test_waits_for_the_head_units_own_connection(self):
        props = Mock()
        props.Get.side_effect = [False, False, True]
        self.assertTrue(module.wait_until_connected(props, clock=lambda: 0.0, sleep=lambda s: None))

    def test_gives_up_after_the_timeout(self):
        now = [0.0]
        def sleep(seconds):
            now[0] += seconds
        props = Mock()
        props.Get.return_value = False
        self.assertFalse(module.wait_until_connected(props, timeout=1, clock=lambda: now[0], sleep=sleep))
