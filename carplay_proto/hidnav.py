"""Decode HID rotary knob / D-pad / 8-way hat navigation reports (iDrive, MMI)."""
import socket

MAX_STEPS = 5

HAT_KEYS = {
    0: ('Up',),
    1: ('Up', 'Right'),
    2: ('Right',),
    3: ('Down', 'Right'),
    4: ('Down',),
    5: ('Down', 'Left'),
    6: ('Left',),
    7: ('Up', 'Left'),
}

BUTTON_KEYS = (
    (0x01, 'Return'),
    (0x02, 'Up'),
    (0x04, 'Down'),
    (0x08, 'Left'),
    (0x10, 'Right'),
    (0x20, 'Escape'),
)


def is_nav_descriptor(descriptor):
    """Return True if a HID descriptor describes a Generic Desktop Wheel/Hat (non-Digitizer)."""
    page = 0
    has_generic_desktop = False
    has_digitizer = False
    has_wheel = False
    has_hat = False
    stack = []
    i = 0
    while i < len(descriptor):
        prefix = descriptor[i]
        i += 1
        if prefix == 254:
            if i + 2 > len(descriptor):
                break
            n = descriptor[i]
            i += 2 + n
            continue
        n = (0, 1, 2, 4)[prefix & 3]
        if i + n > len(descriptor):
            break
        value = int.from_bytes(descriptor[i:i + n], 'little')
        i += n
        kind = (prefix >> 2) & 3
        tag = prefix >> 4
        if kind == 1:
            if tag == 0:
                page = value
                if page == 0x01:
                    has_generic_desktop = True
                elif page == 0x0d:
                    has_digitizer = True
            elif tag == 10:
                stack.append(page)
            elif tag == 11 and stack:
                page = stack.pop()
        elif kind == 2:
            if tag == 0 and page == 0x01:
                if value == 0x38:
                    has_wheel = True
                elif value == 0x39:
                    has_hat = True
    if has_digitizer:
        return False
    if has_generic_desktop and (has_wheel or has_hat):
        return (has_wheel, has_hat)
    return False


def _signed_byte(b):
    return b - 256 if b >= 128 else b


class HidNavigation:
    """Parse rotary knob, 4-way D-pad, and 8-way hat HID reports into key events."""

    def __init__(self, devices, key_sender=None):
        self.devices = {}
        for dev in devices or ():
            if not isinstance(dev, dict) or 'uuid' not in dev or 'hidDescriptor' not in dev:
                continue
            caps = is_nav_descriptor(bytes(dev['hidDescriptor']))
            if caps:
                self.devices[str(dev['uuid'])] = caps
        self.last_mask = {}
        self.last_hat = {}
        self._key_sender = key_sender
        self.sock = None
        self.path = '/run/user/100000/sailplay-touch.sock'
        if self.devices and key_sender is None:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self.sock.setblocking(False)
            print('HID navigation ready: {} rotary/dpad devices'.format(len(self.devices)), flush=True)

    def decode_raw(self, uuid, mask, delta=None, hat=None):
        keys = []
        if hat is not None:
            if hat != self.last_hat.get(uuid):
                self.last_hat[uuid] = hat
                keys.extend(HAT_KEYS.get(hat, ()))
            return keys
        prev = self.last_mask.get(uuid, 0)
        pressed = mask & (~prev)
        self.last_mask[uuid] = mask
        if pressed:
            for bit, name in BUTTON_KEYS:
                if pressed & bit:
                    keys.append(name)
        if delta:
            key = 'Down' if delta > 0 else 'Up'
            keys.extend([key] * min(abs(delta), MAX_STEPS))
        return keys

    def _emit(self, key_name):
        if self._key_sender is not None:
            self._key_sender(key_name)
            return
        if self.sock is not None:
            try:
                self.sock.sendto('K {}'.format(key_name).encode('ascii'), self.path)
            except OSError:
                pass

    def command(self, value):
        if value.get('type') != 'hidSendReport':
            return False
        uuid = str(value.get('uuid'))
        caps = self.devices.get(uuid)
        if caps is None:
            return False
        report = bytes(value.get('hidReport', b''))
        if not report:
            return True
        has_wheel, has_hat = caps
        if has_wheel:
            delta = _signed_byte(report[-1])
            mask = int.from_bytes(report[:-1], 'little') if len(report) > 1 else 0
            keys = self.decode_raw(uuid, mask, delta=delta, hat=None)
        elif has_hat:
            hat = report[0] & 0x0f
            keys = self.decode_raw(uuid, 0, delta=None, hat=hat)
        else:
            keys = []
        for key in keys:
            self._emit(key)
        return True

    def close(self):
        self.last_mask.clear()
        self.last_hat.clear()
        if self.sock is not None:
            self.sock.close()
            self.sock = None
