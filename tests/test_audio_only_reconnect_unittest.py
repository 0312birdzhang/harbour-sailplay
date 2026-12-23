"""A head unit connected for audio only is reconnected once so it offers CarPlay again."""
import importlib.util
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

path = os.path.join(os.path.dirname(__file__), '..', 'scripts', 'wireless-probe.py')
spec = importlib.util.spec_from_file_location('wireless_probe_audio_only', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

HEAD_UNIT = '/org/bluez/hci1/dev_2C_CC_7A_86_E4_B6'
RADIO = '/org/bluez/hci1/dev_00_11_22_33_44_55'


class AudioOnlyReconnectTests(unittest.TestCase):
    def gate(self):
        return module.AudioOnlyReconnect(authenticated=lambda device: device == HEAD_UNIT)

    def test_first_profile_unavailable_reconnects_a_known_head_unit(self):
        self.assertTrue(self.gate().should_reconnect(HEAD_UNIT, module.PROFILE_UNAVAILABLE, True))

    def test_second_time_in_the_same_start_does_not_reconnect(self):
        gate = self.gate()
        self.assertTrue(gate.should_reconnect(HEAD_UNIT, module.PROFILE_UNAVAILABLE, True))
        self.assertFalse(gate.should_reconnect(HEAD_UNIT, module.PROFILE_UNAVAILABLE, True))

    def test_device_that_never_authenticated_is_not_reconnected(self):
        gate = self.gate()
        for _ in range(3):
            self.assertFalse(gate.should_reconnect(RADIO, module.PROFILE_UNAVAILABLE, True))

    def test_other_errors_and_disconnected_targets_are_left_alone(self):
        gate = self.gate()
        self.assertFalse(gate.should_reconnect(HEAD_UNIT, 'org.bluez.Error.InProgress', True))
        self.assertFalse(gate.should_reconnect(HEAD_UNIT, module.PROFILE_UNAVAILABLE, False))
        self.assertFalse(gate.should_reconnect(None, module.PROFILE_UNAVAILABLE, True))
        # None of these used up the one reconnect.
        self.assertTrue(gate.should_reconnect(HEAD_UNIT, module.PROFILE_UNAVAILABLE, True))

    def test_no_reconnect_while_the_head_unit_may_still_open_carplay(self):
        now = [100.0]
        gate = module.AudioOnlyReconnect(authenticated=lambda device: True, clock=lambda: now[0])
        gate.connected(HEAD_UNIT)
        now[0] += 1
        self.assertFalse(gate.should_reconnect(HEAD_UNIT, module.PROFILE_UNAVAILABLE, True))
        now[0] += module.AudioOnlyReconnect.GRACE_SECONDS
        self.assertTrue(gate.should_reconnect(HEAD_UNIT, module.PROFILE_UNAVAILABLE, True))

    def test_a_new_connection_restarts_the_grace_period(self):
        now = [0.0]
        gate = module.AudioOnlyReconnect(authenticated=lambda device: True, clock=lambda: now[0])
        gate.connected(HEAD_UNIT)
        now[0] = 50.0
        gate.disconnected(HEAD_UNIT)
        gate.connected(HEAD_UNIT)
        now[0] = 51.0
        self.assertFalse(gate.should_reconnect(HEAD_UNIT, module.PROFILE_UNAVAILABLE, True))

    def test_links_up_before_the_subscription_get_the_grace_period(self):
        now = [10.0]
        gate = module.AudioOnlyReconnect(authenticated=lambda device: True, clock=lambda: now[0])
        module.seed_connected({
            HEAD_UNIT: {'org.bluez.Device1': {'Connected': True}},
            '/org/bluez/hci1/dev_OTHER': {'org.bluez.Device1': {'Connected': False}},
            '/org/bluez/hci1': {'org.bluez.Adapter1': {}},
        }, gate)
        self.assertEqual(list(gate.connected_at), [HEAD_UNIT])
        self.assertFalse(gate.should_reconnect(HEAD_UNIT, module.PROFILE_UNAVAILABLE, True))

    def test_default_check_is_the_pinned_accessory_lookup(self):
        self.assertIs(module.AudioOnlyReconnect().authenticated, module.authenticated_head_unit)


class ReconnectHeadUnitTests(unittest.TestCase):
    def run_reconnect(self, disconnect_error=None):
        device, scheduled = Mock(), []
        def disconnect(reply_handler, error_handler, timeout):
            self.assertEqual(timeout, 10)
            if disconnect_error:
                error_handler(disconnect_error)
            else:
                reply_handler()
        device.Disconnect.side_effect = disconnect
        module.reconnect_head_unit(device, lambda delay, callback: scheduled.append((delay, callback)))
        return device, scheduled

    def test_disconnects_then_connects_after_the_delay(self):
        device, scheduled = self.run_reconnect()
        device.Connect.assert_not_called()
        self.assertEqual([delay for delay, _ in scheduled], [2000])
        self.assertFalse(scheduled[0][1]())  # one-shot GLib timeout
        self.assertEqual(device.Connect.call_args.kwargs['timeout'], 20)

    def test_connects_even_when_the_disconnect_fails(self):
        error = SimpleNamespace(get_dbus_name=lambda: 'org.bluez.Error.NotConnected')
        error.__str__ = lambda self: 'not connected'
        device, scheduled = self.run_reconnect(error)
        scheduled[0][1]()
        device.Connect.assert_called_once()


if __name__ == '__main__':
    unittest.main()
