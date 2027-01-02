"""Decode HID rotary knob / D-pad / 8-way hat / steering-wheel navigation reports."""
import socket

MAX_STEPS = 5
MAX_LOG_REPORTS = 200

# Linux input-event-codes.h keycodes accepted by imira-comp private socket
KEY_CODES = {
    'Up': 103,        # KEY_UP
    'Down': 108,      # KEY_DOWN
    'Left': 105,      # KEY_LEFT
    'Right': 106,     # KEY_RIGHT
    'Return': 28,     # KEY_ENTER
    'Escape': 158,    # KEY_BACK
    'Home': 172,      # KEY_HOMEPAGE
    'Tab': 15,        # KEY_TAB
    'Space': 57,      # KEY_SPACE
    'BackSpace': 14,  # KEY_BACKSPACE
}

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

# Fallback bitmask table for minimal stub descriptors without Input items
BUTTON_KEYS = (
    (0x01, 'Return'),
    (0x02, 'Up'),
    (0x04, 'Down'),
    (0x08, 'Left'),
    (0x10, 'Right'),
    (0x20, 'Escape'),
)

# HID (Usage Page, Usage ID) -> key name for button/array inputs
NAV_BUTTON_USAGES = {
    # Button page (0x09)
    (0x09, 0x01): 'Return',   # Button 1 / Primary Select
    # Generic Desktop D-Pad (0x01)
    (0x01, 0x90): 'Up',       # D-Pad Up
    (0x01, 0x91): 'Down',     # D-Pad Down
    (0x01, 0x92): 'Right',    # D-Pad Right
    (0x01, 0x93): 'Left',     # D-Pad Left
    # Consumer page (0x0C)
    (0x0c, 0x0040): 'Return', # Menu
    (0x0c, 0x0041): 'Return', # Menu Pick
    (0x0c, 0x0042): 'Up',     # Menu Up
    (0x0c, 0x0043): 'Down',   # Menu Down
    (0x0c, 0x0044): 'Left',   # Menu Left
    (0x0c, 0x0045): 'Right',  # Menu Right
    (0x0c, 0x0046): 'Escape', # Menu Escape
    (0x0c, 0x0223): 'Home',   # AC Home
    (0x0c, 0x0224): 'Escape', # AC Back
    # Keyboard/Keypad page (0x07)
    (0x07, 0x28): 'Return',
    (0x07, 0x29): 'Escape',
    (0x07, 0x4f): 'Right',
    (0x07, 0x50): 'Left',
    (0x07, 0x51): 'Down',
    (0x07, 0x52): 'Up',
}

WHEEL_USAGES = {(0x01, 0x37), (0x01, 0x38)}  # Dial, Wheel
AXIS_USAGES = {(0x01, 0x30): 'x', (0x01, 0x31): 'y'}
HAT_USAGE = (0x01, 0x39)


def _signed_int(value, size_bits):
    if size_bits <= 0:
        return 0
    sign_bit = 1 << (size_bits - 1)
    if value & sign_bit:
        return value - (1 << size_bits)
    return value


def _signed_item(raw_bytes):
    if not raw_bytes:
        return 0
    return int.from_bytes(raw_bytes, 'little', signed=True)


def _signed_byte(b):
    return b - 256 if b >= 128 else b


def nav_layout(descriptor):
    """Parse a HID report descriptor into per-report-ID navigation field descriptors.

    Returns dict mapping report_id (0 if none) -> list of field dicts, or {} if
    the descriptor is a Digitizer touchscreen or contains no navigation inputs.
    """
    page = 0
    size = 0
    count = 0
    report = 0
    logical_min = 0
    logical_max = 0
    has_digitizer = False
    usages = []
    low = high = None
    offsets = {}
    layouts = {}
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
        raw = descriptor[i:i + n]
        value = int.from_bytes(raw, 'little')
        i += n
        kind = (prefix >> 2) & 3
        tag = prefix >> 4
        if kind == 1:
            if tag == 0:
                page = value
                if page == 0x0d:
                    has_digitizer = True
            elif tag == 1:
                logical_min = _signed_item(raw)
            elif tag == 2:
                logical_max = _signed_item(raw)
            elif tag == 7:
                size = value
            elif tag == 8:
                report = value
            elif tag == 9:
                count = value
            elif tag == 10:
                stack.append((page, size, count, report, logical_min, logical_max))
            elif tag == 11 and stack:
                page, size, count, report, logical_min, logical_max = stack.pop()
        elif kind == 2:
            if tag == 0:
                if n <= 2:
                    usages.append((page, value))
                else:
                    usages.append((value >> 16, value & 0xffff))
            elif tag == 1:
                low = (page, value) if n <= 2 else (value >> 16, value & 0xffff)
            elif tag == 2:
                high = (page, value) if n <= 2 else (value >> 16, value & 0xffff)
        elif kind == 0:
            if tag == 8:  # Input item
                if size > 32 or count > 256:
                    break
                offset = offsets.get(report, 0)
                if low is not None and high is not None and low[0] == high[0]:
                    usages.extend((low[0], u) for u in range(low[1], min(high[1], low[1] + 255) + 1))
                is_const = bool(value & 1)
                is_var = bool(value & 2)
                is_rel = bool(value & 4)
                if not is_const and size > 0 and count > 0 and usages:
                    if is_var:
                        for k in range(count):
                            usage = usages[min(k, len(usages) - 1)]
                            bit_off = offset + k * size
                            if usage in WHEEL_USAGES:
                                layouts.setdefault(report, []).append({
                                    'kind': 'wheel',
                                    'offset': bit_off,
                                    'size': size,
                                    'rel': is_rel,
                                    'min': logical_min,
                                    'max': logical_max,
                                })
                            elif usage == HAT_USAGE:
                                layouts.setdefault(report, []).append({
                                    'kind': 'hat',
                                    'offset': bit_off,
                                    'size': size,
                                    'min': logical_min,
                                    'max': logical_max,
                                })
                            elif usage in AXIS_USAGES:
                                layouts.setdefault(report, []).append({
                                    'kind': 'axis',
                                    'axis': AXIS_USAGES[usage],
                                    'offset': bit_off,
                                    'size': size,
                                    'rel': is_rel,
                                    'min': logical_min,
                                    'max': logical_max,
                                })
                            elif usage in NAV_BUTTON_USAGES:
                                layouts.setdefault(report, []).append({
                                    'kind': 'button',
                                    'key': NAV_BUTTON_USAGES[usage],
                                    'offset': bit_off,
                                    'size': size,
                                })
                    else:
                        # Array input: field value selects index into usages list
                        if any(u in NAV_BUTTON_USAGES for u in usages):
                            layouts.setdefault(report, []).append({
                                'kind': 'array',
                                'offset': offset,
                                'size': size,
                                'count': count,
                                'min': logical_min,
                                'usages': tuple(usages),
                            })
                offsets[report] = offset + size * count
            usages = []
            low = high = None
    if has_digitizer:
        return {}
    return layouts


def is_nav_descriptor(descriptor):
    """Return truthy capability tuple if descriptor is a non-digitizer nav HID.

    Returns (has_wheel, has_hat) for wheel/hat descriptors (preserving legacy
    caller expectations), or True if it declares other nav inputs (D-pad /
    MultiAxis / AC Home / AC Back). Returns False for Digitizers or unrelated HIDs.
    """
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
                if value in (0x37, 0x38):
                    has_wheel = True
                elif value == 0x39:
                    has_hat = True
    if has_digitizer:
        return False
    if has_generic_desktop and (has_wheel or has_hat):
        return (has_wheel, has_hat)
    if nav_layout(descriptor):
        return (False, False)
    return False


class HidNavigation:
    """Parse rotary knob, 4-way D-pad, 8-way hat, and steering-wheel HID reports."""

    def __init__(self, devices, key_sender=None, forward_keys=True,
                 reverse_vertical=False, reverse_horizontal=False):
        self.devices = {}
        self.layouts = {}
        for dev in devices or ():
            if not isinstance(dev, dict) or 'uuid' not in dev or 'hidDescriptor' not in dev:
                continue
            self._register(str(dev['uuid']), bytes(dev['hidDescriptor']))
        self.last_mask = {}
        self.last_hat = {}
        self.last_buttons = {}
        self.last_axes = {}
        self.last_wheel = {}
        self._key_sender = key_sender
        self.forward_keys = bool(forward_keys)
        self.reverse_vertical = bool(reverse_vertical)
        self.reverse_horizontal = bool(reverse_horizontal)
        self._log_count = 0
        self.sock = None
        self.path = '/run/user/100000/sailplay-touch.sock'
        self._ensure_socket()
        if self.devices:
            print('HID navigation ready: {} rotary/dpad devices forwardKeys={} revV={} revH={}'.format(
                len(self.devices), self.forward_keys, self.reverse_vertical, self.reverse_horizontal), flush=True)

    def _ensure_socket(self):
        if self._key_sender is None and self.forward_keys and self.sock is None:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self.sock.setblocking(False)

    def enable_forwarding(self):
        if not self.forward_keys:
            self.forward_keys = True
            self._ensure_socket()
            print('HID navigation forwarding auto-enabled (no touchscreen)', flush=True)

    def _register(self, uuid, descriptor):
        layout = nav_layout(descriptor)
        caps = is_nav_descriptor(descriptor)
        if layout:
            self.layouts[uuid] = layout
            self.devices[uuid] = caps if isinstance(caps, tuple) else (False, False)
            return True
        if caps:
            self.devices[uuid] = caps
            return True
        return False

    def iap_start(self, component, descriptor):
        key = 'iap:{}'.format(component)
        raw = bytes(descriptor)
        self.iap_stop(component)
        matched = self._register(key, raw)
        if matched:
            self._ensure_socket()
            print('HID nav iAP2 component={} registered forwardKeys={}'.format(
                component, self.forward_keys), flush=True)
        return matched

    def iap_stop(self, component):
        key = 'iap:{}'.format(component)
        self.devices.pop(key, None)
        self.layouts.pop(key, None)
        self.last_mask.pop(key, None)
        self.last_hat.pop(key, None)
        for hk in [k for k in self.last_hat if isinstance(k, tuple) and k and k[0] == key]:
            self.last_hat.pop(hk, None)
        self.last_buttons.pop(key, None)
        for bk in [k for k in self.last_buttons if isinstance(k, tuple) and k and k[0] == key]:
            self.last_buttons.pop(bk, None)
        self.last_axes.pop(key, None)
        self.last_wheel.pop(key, None)

    def iap_report(self, component, data):
        return self.command({
            'type': 'hidSendReport',
            'uuid': 'iap:{}'.format(component),
            'hidReport': bytes(data),
        })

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

    def _decode_layout(self, uuid, layout, report):
        report_id = report[0] if 0 not in layout and report else 0
        fields = layout.get(report_id)
        if not fields:
            return []
        body = report[1:] if report_id else report
        bits = int.from_bytes(body, 'little')
        body_bits = len(body) * 8

        keys = []
        now_buttons = set()
        btn_key = (uuid, report_id)
        prev_buttons = self.last_buttons.get(btn_key, set())
        axes_state = self.last_axes.setdefault(uuid, {})
        wheel_state = self.last_wheel.setdefault(uuid, {})

        for idx, f in enumerate(fields):
            kind = f['kind']
            offset = f['offset']
            size = f['size']
            if kind == 'array':
                total = size * f['count']
                if offset + total > body_bits:
                    continue
                mask = (1 << size) - 1
                usages = f['usages']
                lmin = f['min']
                for k in range(f['count']):
                    val = (bits >> (offset + k * size)) & mask
                    if lmin == 0 and val == 0:
                        continue
                    u_idx = val - lmin
                    if 0 <= u_idx < len(usages):
                        key = NAV_BUTTON_USAGES.get(usages[u_idx])
                        if key:
                            now_buttons.add(key)
                continue

            if offset + size > body_bits:
                continue
            raw_val = (bits >> offset) & ((1 << size) - 1)

            if kind == 'button':
                if raw_val:
                    now_buttons.add(f['key'])
            elif kind == 'hat':
                hat_val = raw_val - f['min']
                hat_key = (uuid, report_id, idx)
                if hat_val != self.last_hat.get(hat_key):
                    self.last_hat[hat_key] = hat_val
                    keys.extend(HAT_KEYS.get(hat_val, ()))
            elif kind == 'axis':
                signed = f['min'] < 0
                val = _signed_int(raw_val, size) if signed else raw_val
                if signed:
                    span = max(abs(f['min']), abs(f['max']), 1)
                    threshold = max(1, span // 4) if span > 2 else 1
                    direction = -1 if val <= -threshold else (1 if val >= threshold else 0)
                else:
                    center = (f['min'] + f['max']) / 2.0
                    half = max((f['max'] - f['min']) / 2.0, 1.0)
                    threshold = max(1.0, half / 4.0) if half > 2.0 else 1.0
                    direction = -1 if val <= center - threshold else (1 if val >= center + threshold else 0)
                axis_key = (report_id, idx)
                prev_dir = axes_state.get(axis_key, 0)
                if direction != prev_dir:
                    axes_state[axis_key] = direction
                    if direction != 0:
                        if f['axis'] == 'x':
                            keys.append('Left' if direction < 0 else 'Right')
                        else:
                            keys.append('Up' if direction < 0 else 'Down')
            elif kind == 'wheel':
                val = _signed_int(raw_val, size) if f['min'] < 0 else raw_val
                if f['rel']:
                    delta = val
                else:
                    w_key = (report_id, idx)
                    prev_w = wheel_state.get(w_key)
                    wheel_state[w_key] = val
                    if prev_w is None:
                        delta = 0
                    else:
                        delta = val - prev_w
                        span = f['max'] - f['min'] + 1
                        if span > 1:
                            if delta > span // 2:
                                delta -= span
                            elif delta < -(span // 2):
                                delta += span
                if delta:
                    key = 'Down' if delta > 0 else 'Up'
                    keys.extend([key] * min(abs(delta), MAX_STEPS))

        for btn in ('Home', 'Escape', 'Return', 'Up', 'Down', 'Left', 'Right'):
            if btn in now_buttons and btn not in prev_buttons:
                keys.append(btn)
        self.last_buttons[btn_key] = now_buttons
        return keys

    def _apply_inversion(self, key_name):
        if self.reverse_vertical:
            if key_name == 'Up':
                return 'Down'
            if key_name == 'Down':
                return 'Up'
        if self.reverse_horizontal:
            if key_name == 'Left':
                return 'Right'
            if key_name == 'Right':
                return 'Left'
        return key_name

    def _emit(self, key_name):
        key_name = self._apply_inversion(key_name)
        if self._key_sender is not None:
            self._key_sender(key_name)
            return
        if self.sock is not None:
            code = KEY_CODES.get(key_name)
            if code is None:
                return
            try:
                self.sock.sendto('K 1 {}'.format(code).encode('ascii'), self.path)
                self.sock.sendto('K 0 {}'.format(code).encode('ascii'), self.path)
            except OSError:
                pass

    def command(self, value):
        if value.get('type') != 'hidSendReport':
            return False
        uuid = str(value.get('uuid'))
        if uuid not in self.devices:
            return False
        report = bytes(value.get('hidReport', b''))
        if not report:
            return True
        layout = self.layouts.get(uuid)
        if layout is not None:
            keys = self._decode_layout(uuid, layout, report)
        else:
            has_wheel, has_hat = self.devices[uuid]
            if has_wheel:
                delta = _signed_byte(report[-1])
                mask = int.from_bytes(report[:-1], 'little') if len(report) > 1 else 0
                keys = self.decode_raw(uuid, mask, delta=delta, hat=None)
            elif has_hat:
                hat = report[0] & 0x0f
                keys = self.decode_raw(uuid, 0, delta=None, hat=hat)
            else:
                keys = []
        if self._log_count < MAX_LOG_REPORTS:
            print('HID nav report uuid={} bytes={} keys={} forwarded={}'.format(
                uuid, report.hex(), keys, self.forward_keys), flush=True)
            self._log_count += 1
        if self.forward_keys:
            for key in keys:
                self._emit(key)
        return True

    def close(self):
        self.last_mask.clear()
        self.last_hat.clear()
        self.last_buttons.clear()
        self.last_axes.clear()
        self.last_wheel.clear()
        if self.sock is not None:
            self.sock.close()
            self.sock = None
