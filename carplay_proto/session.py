"""Exclusive projection ownership shared by CarPlay and Android Auto."""
import configparser
import fcntl
import json
import os
import tempfile
import time
import uuid


LOCK_PATH = '/run/sailplay-media.lock'
STATUS_PATH = '/run/sailplay-projection.ini'
FALLBACK_PATH = '/run/sailplay-carplay-fallback.json'
SETTINGS_PATH = '/home/defaultuser/.config/sailplay/projection.ini'
HEADUNITS_PATH = '/home/defaultuser/.config/sailplay/headunits.json'
PROTOCOLS = ('auto', 'carplay', 'android-auto')


class SessionBusy(RuntimeError):
    pass


def selected_protocol(path=SETTINGS_PATH):
    settings = configparser.ConfigParser()
    settings.read(path)
    protocol = settings.get('Projection', 'protocol', fallback='auto')
    if protocol not in PROTOCOLS:
        raise ValueError('invalid projection protocol setting')
    return protocol


def selected_audio_format(path=SETTINGS_PATH):
    settings = configparser.ConfigParser()
    settings.read(path)
    fmt = settings.get('Projection', 'audioFormat', fallback='auto').strip().lower()
    return fmt if fmt in ('auto', 'pcm', 'aac') else 'auto'


def selected_video_encoder(path=SETTINGS_PATH):
    settings = configparser.ConfigParser()
    settings.read(path)
    enc = settings.get('Projection', 'videoEncoder', fallback='auto').strip().lower()
    return enc if enc in ('auto', 'droidmedia', 'x264') else 'auto'


def selected_video_codec(path=SETTINGS_PATH):
    settings = configparser.ConfigParser()
    settings.read(path)
    codec = settings.get('Projection', 'videoCodec', fallback='h264').strip().lower()
    return codec if codec in ('h264', 'hevc') else 'h264'


def read_owner(descriptor):
    os.lseek(descriptor, 0, os.SEEK_SET)
    data = os.read(descriptor, 16385)
    if len(data) > 16384:
        raise ValueError('projection ownership record exceeds limit')
    if not data:
        return {}
    value = json.loads(data.decode('utf-8'))
    if not isinstance(value, dict):
        raise ValueError('invalid projection ownership record')
    return value


def current_owner(path=LOCK_PATH):
    try:
        descriptor = os.open(path + '.json', os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return {}
    try:
        return read_owner(descriptor)
    finally:
        os.close(descriptor)


class SessionLease:
    def __init__(self, protocol, lock_path=LOCK_PATH, status_path=STATUS_PATH):
        self.protocol, self.lock_path, self.status_path = protocol, lock_path, status_path
        self.descriptor = None
        self.identity = uuid.uuid4().hex
        self.state = {}
        self.previous = {}
        self.telemetry = {}
        self._last_telemetry_write = 0.0

    def acquire(self, expected=None):
        """A restore job supplies the identity of the session that created it."""
        if self.descriptor is not None:
            raise RuntimeError('projection lease is already held')
        descriptor = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            if expected is not None:
                return False
            raise SessionBusy('another projection session owns Wi-Fi and media')
        try:
            previous = current_owner(self.lock_path)
            if expected is not None and previous.get('id') != expected:
                os.close(descriptor)
                return False
            self.descriptor = descriptor
            self.previous = previous
            if expected is not None:
                self.identity = expected
            self.state = dict(id=self.identity, protocol=self.protocol, pid=os.getpid(),
                              phase='connecting', network=previous.get('network'))
            self.save()
        except Exception:
            if self.descriptor is not None:
                self.descriptor = None
            os.close(descriptor)
            raise
        return True

    def save(self):
        if self.descriptor is None:
            raise RuntimeError('projection lease is not held')
        data = json.dumps(self.state, ensure_ascii=True).encode('utf-8')
        if len(data) > 16384:
            raise ValueError('projection ownership record exceeds limit')
        # Keep the lock inode stable and replace its journal atomically. A crash
        # during a write must leave the preceding network recovery plan readable.
        descriptor, temporary = tempfile.mkstemp(prefix='.sailplay-owner-',
                                                  dir=os.path.dirname(self.lock_path))
        try:
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.lock_path + '.json')
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        if self.status_path is not None:
            self._write_status_file()

    def _write_status_file(self):
        if self.status_path is None:
            return
        descriptor, temporary = tempfile.mkstemp(prefix='.sailplay-projection-',
                                                  dir=os.path.dirname(self.status_path))
        try:
            with os.fdopen(descriptor, 'w') as stream:
                stream.write('[Projection]\nprotocol={}\nstate={}\n'.format(
                    self.protocol, self.state.get('phase', 'idle')))
                for key, value in self.telemetry.items():
                    if value is None:
                        continue
                    safe = str(value).replace('\r', ' ').replace('\n', ' ')
                    stream.write('{}={}\n'.format(key, safe))
                os.fchmod(stream.fileno(), 0o644)
            os.replace(temporary, self.status_path)
            self._last_telemetry_write = time.monotonic()
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def update(self, **values):
        previous = self.state
        self.state = dict(previous, **values)
        try:
            self.save()
        except Exception:
            self.state = previous
            raise

    def phase(self, value):
        if value == 'projecting' and 'connectedAt' not in self.telemetry:
            self.telemetry['connectedAt'] = int(time.time())
        elif value == 'idle':
            self.telemetry.clear()
        self.update(phase=value)

    def update_telemetry(self, force=False, **values):
        changed = False
        for key, value in values.items():
            if value is None:
                if key in self.telemetry:
                    del self.telemetry[key]
                    changed = True
            elif self.telemetry.get(key) != value:
                self.telemetry[key] = value
                changed = True
        if not changed or self.descriptor is None:
            return
        now = time.monotonic()
        if force or (now - self._last_telemetry_write) >= 1.0:
            self._write_status_file()
        if values.get('deviceName'):
            try:
                record_head_unit(
                    name=values.get('deviceName'),
                    model=values.get('deviceModel') or self.telemetry.get('deviceModel', ''),
                    protocol=self.protocol,
                    declared_display=values.get('declaredDisplay') or self.telemetry.get('declaredDisplay', ''),
                )
            except Exception:
                pass

    def streaming(self):
        """Record once that this session reached media streaming."""
        if not self.state.get('streaming'):
            self.update(streaming=True)

    def plan_network(self, old, target, forget=False, wifi_path=None, powered=True, debug=None):
        if old == target and wifi_path is None and not debug:
            return
        self.update(network=dict(old=old, target=target, forget=bool(forget),
                                 wifi_path=wifi_path, powered=bool(powered), debug=debug))

    def network_restored(self):
        self.update(network=None)

    def close(self):
        if self.descriptor is None:
            return
        try:
            self.phase('idle')
        finally:
            os.close(self.descriptor)
            self.descriptor = None

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, kind, value, traceback):
        self.close()


def _write_fallback_devices(devices, path):
    directory = os.path.dirname(path) or '.'
    os.makedirs(directory, exist_ok=True)
    data = json.dumps(sorted(devices), ensure_ascii=True).encode('utf-8')
    descriptor, temporary = tempfile.mkstemp(prefix='.sailplay-fallback-', dir=directory)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            if hasattr(os, 'fchmod'):
                os.fchmod(stream.fileno(), 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def carplay_fallback_devices(path=FALLBACK_PATH):
    try:
        with open(path, 'r', encoding='utf-8') as stream:
            value = json.load(stream)
    except (FileNotFoundError, OSError, ValueError):
        return set()
    if not isinstance(value, list):
        return set()
    return {str(item) for item in value if isinstance(item, str)}


def mark_carplay_fallback(device, path=FALLBACK_PATH):
    if not device:
        return
    devices = carplay_fallback_devices(path)
    target = str(device)
    if target not in devices:
        devices.add(target)
        _write_fallback_devices(devices, path)


def clear_carplay_fallback(device=None, path=FALLBACK_PATH):
    if device is None:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        return
    devices = carplay_fallback_devices(path)
    target = str(device)
    if target in devices:
        devices.discard(target)
        _write_fallback_devices(devices, path)


def record_head_unit(name, model='', protocol='', declared_display='', path=HEADUNITS_PATH):
    clean_name = str(name or '').strip()
    if not clean_name:
        return
    directory = os.path.dirname(path) or '.'
    os.makedirs(directory, exist_ok=True)
    items = []
    try:
        with open(path, 'r', encoding='utf-8') as stream:
            loaded = json.load(stream)
            if isinstance(loaded, list):
                items = [x for x in loaded if isinstance(x, dict) and x.get('name')]
    except (FileNotFoundError, OSError, ValueError):
        items = []
    items = [x for x in items if x.get('name') != clean_name]
    items.insert(0, {
        'name': clean_name,
        'model': str(model or '').strip(),
        'protocol': str(protocol or '').strip(),
        'declaredDisplay': str(declared_display or '').strip(),
        'lastConnected': int(time.time()),
    })
    items = items[:10]
    data = json.dumps(items, ensure_ascii=False, indent=2).encode('utf-8')
    descriptor, temporary = tempfile.mkstemp(prefix='.sailplay-headunits-', dir=directory)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            if hasattr(os, 'fchmod'):
                os.fchmod(stream.fileno(), 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
