"""Unit tests for descriptor-driven HID rotary knob / D-pad / steering-wheel navigation."""
import unittest

from carplay_proto.hidnav import HidNavigation, KEY_CODES, is_nav_descriptor, nav_layout

# Exact knobDescriptor from WinPlay (src/engine/protocol/hid.ts)
WINPLAY_KNOB_DESCRIPTOR = bytes([
    0x05, 0x01,       # Usage Page (Generic Desktop)
    0x09, 0x08,       # Usage (MultiAxisController)
    0xa1, 0x01,       # Collection (Application)
    0x05, 0x09,       # Usage Page (Button)
    0x09, 0x01,       # Usage (Button 1 — Select)
    0x15, 0x00,       # Logical Minimum (0)
    0x25, 0x01,       # Logical Maximum (1)
    0x75, 0x01,       # Report Size (1)
    0x95, 0x01,       # Report Count (1)
    0x81, 0x02,       # Input (Data,Var,Abs) — bit0 Select
    0x05, 0x0c,       # Usage Page (Consumer)
    0x0a, 0x23, 0x02, # Usage (AC Home)
    0x0a, 0x24, 0x02, # Usage (AC Back)
    0x95, 0x02,       # Report Count (2)
    0x81, 0x02,       # Input (Data,Var,Abs) — bit1 Home, bit2 Back
    0x95, 0x05,       # Report Count (5)
    0x81, 0x01,       # Input (Constant) — pad bits 3-7
    0x05, 0x01,       # Usage Page (Generic Desktop)
    0x09, 0x01,       # Usage (Pointer)
    0xa1, 0x00,       # Collection (Physical)
    0x09, 0x30,       # Usage (X)
    0x09, 0x31,       # Usage (Y)
    0x15, 0x81,       # Logical Minimum (-127)
    0x25, 0x7f,       # Logical Maximum (127)
    0x75, 0x08,       # Report Size (8)
    0x95, 0x02,       # Report Count (2)
    0x81, 0x02,       # Input (Data,Var,Abs) — X, Y
    0xc0,             # End Collection
    0x09, 0x38,       # Usage (Wheel)
    0x15, 0x81,       # Logical Minimum (-127)
    0x25, 0x7f,       # Logical Maximum (127)
    0x75, 0x08,       # Report Size (8)
    0x95, 0x01,       # Report Count (1)
    0x81, 0x06,       # Input (Data,Var,Rel) — Wheel
    0xc0,             # End Collection
])

# Consumer D-pad / steering wheel descriptor with Report ID 2
STEERING_WHEEL_DESCRIPTOR = bytes([
    0x05, 0x0c,       # Usage Page (Consumer)
    0x09, 0x01,       # Usage (Consumer Control)
    0xa1, 0x01,       # Collection (Application)
    0x85, 0x02,       # Report ID (2)
    0x15, 0x00,       # Logical Min (0)
    0x25, 0x01,       # Logical Max (1)
    0x75, 0x01,       # Report Size (1)
    0x95, 0x06,       # Report Count (6)
    0x09, 0x41,       # Menu Pick -> Return
    0x09, 0x42,       # Menu Up -> Up
    0x09, 0x43,       # Menu Down -> Down
    0x09, 0x44,       # Menu Left -> Left
    0x09, 0x45,       # Menu Right -> Right
    0x0a, 0x24, 0x02, # AC Back -> Escape
    0x81, 0x02,       # Input (Data,Var,Abs)
    0x95, 0x02,       # 2 pad bits
    0x81, 0x03,       # Input (Const)
    0xc0,
])


def _knob_report(select=False, home=False, back=False, x=0, y=0, wheel=0):
    b0 = (0x01 if select else 0) | (0x02 if home else 0) | (0x04 if back else 0)
    return bytes([b0, x & 0xff, y & 0xff, wheel & 0xff])


class HidNavDescriptorTests(unittest.TestCase):
    def test_winplay_knob_descriptor_full_navigation(self):
        self.assertTrue(nav_layout(WINPLAY_KNOB_DESCRIPTOR))
        self.assertEqual(is_nav_descriptor(WINPLAY_KNOB_DESCRIPTOR), (True, False))

        emitted = []
        nav = HidNavigation([
            {'uuid': '2a2a2a2b', 'hidDescriptor': WINPLAY_KNOB_DESCRIPTOR},
        ], key_sender=emitted.append, forward_keys=True)

        # Rotate clockwise +3
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(wheel=3)})
        self.assertEqual(emitted, ['Down', 'Down', 'Down'])
        emitted.clear()

        # Rotate counter-clockwise -2
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(wheel=-2)})
        self.assertEqual(emitted, ['Up', 'Up'])
        emitted.clear()

        # Tilt X left (-127), hold does not repeat, return to center, tilt right (+127)
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(x=-127)})
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(x=-127)})
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(x=0)})
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(x=127)})
        self.assertEqual(emitted, ['Left', 'Right'])
        emitted.clear()

        # Tilt Y up (-127) then down (+127)
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(y=-127)})
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(y=0)})
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(y=127)})
        self.assertEqual(emitted, ['Up', 'Down'])
        emitted.clear()

        # Select, Home, Back buttons with edge detection
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(select=True)})
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(select=True)})
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report()})
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(home=True)})
        nav.command({'type': 'hidSendReport', 'uuid': '2a2a2a2b', 'hidReport': _knob_report(back=True)})
        self.assertEqual(emitted, ['Return', 'Home', 'Escape'])
        self.assertIn('Home', KEY_CODES)
        nav.close()

    def test_steering_wheel_consumer_report_id_and_iap2(self):
        emitted = []
        nav = HidNavigation([], key_sender=emitted.append, forward_keys=True)
        self.assertTrue(nav.iap_start(1, STEERING_WHEEL_DESCRIPTOR))
        # Report ID 2 + bit0 (Return) + bit5 (Escape)
        self.assertTrue(nav.iap_report(1, bytes([0x02, 0x01])))
        self.assertTrue(nav.iap_report(1, bytes([0x02, 0x04])))  # bit2 = Down
        self.assertTrue(nav.iap_report(1, bytes([0x02, 0x20])))  # bit5 = Escape
        self.assertEqual(emitted, ['Return', 'Down', 'Escape'])
        nav.iap_stop(1)
        self.assertFalse(nav.iap_report(1, bytes([0x02, 0x01])))
        nav.close()

    def test_auto_enable_forwarding_when_no_touch(self):
        emitted = []
        nav = HidNavigation([
            {'uuid': 'knob', 'hidDescriptor': WINPLAY_KNOB_DESCRIPTOR},
        ], key_sender=emitted.append, forward_keys=False)
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report(select=True)})
        self.assertEqual(emitted, [])
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report()})
        nav.enable_forwarding()
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report(select=True)})
        self.assertEqual(emitted, ['Return'])
        nav.close()

    def test_vertical_and_horizontal_inversion(self):
        emitted = []
        nav = HidNavigation(
            [{'uuid': 'knob', 'hidDescriptor': WINPLAY_KNOB_DESCRIPTOR}],
            key_sender=emitted.append,
            forward_keys=True,
            reverse_vertical=True,
            reverse_horizontal=True,
        )
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report(wheel=2)})
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report(wheel=-1)})
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report(x=-127)})
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report(x=0)})
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report(x=127)})
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report(y=-127)})
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report(y=0)})
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report(y=127)})
        nav.command({'type': 'hidSendReport', 'uuid': 'knob', 'hidReport': _knob_report(select=True, home=True)})
        self.assertEqual(emitted, ['Up', 'Up', 'Down', 'Right', 'Left', 'Down', 'Up', 'Home', 'Return'])
        nav.close()


if __name__ == '__main__':
    unittest.main()
