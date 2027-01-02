"""Bidirectional Wi-Fi AirPlay telephony audio stream for CarPlay."""
import array
import atexit
import copy
import ctypes
import math
import os
import plistlib
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

from . import crypto
from .nativecrypto import NativeChaCha
from .networkdbus import network_interface, network_object
from .qos import DSCP_CS6_TOS, apply_dscp

VOICE_MANAGER = 'org.nemomobile.voicecall.VoiceCallManager'
ROUTE_MANAGER = 'org.nemomobile.Route.Manager'
ROUTE_PATH = '/org/nemomobile/Route/Manager'
VOICECALL_RECORD = 'voicecallrecord'

# CarPlay audioFormat bitmask entries for 16-bit PCM telephony streams:
# (bitmask, sample_rate, spf, channels)
TELEPHONY_CANDIDATES = (
    (0x00000010, 16000, 320, 1),   # 16 kHz mono, 20 ms/packet
    (0x00000040, 24000, 480, 1),   # 24 kHz mono, 20 ms/packet
    (0x00000004, 8000, 160, 1),    # 8 kHz mono, 20 ms/packet
    (0x00008000, 48000, 352, 2),   # 48 kHz stereo PCM fallback
    (0x00000800, 44100, 352, 2),   # 44.1 kHz stereo PCM fallback
)

ALERT_CANDIDATES = (
    (0x00008000, 48000, 352, 2),   # 48 kHz stereo PCM
    (0x00000800, 44100, 352, 2),   # 44.1 kHz stereo PCM
)

SETUP_FALLBACK_STATUSES = (400, 451, 461)


def _has_hal_call_audio():
    return (
        os.path.exists('/usr/bin/sailplay-hal-call-audio')
        and os.path.exists('/usr/lib64/libhardware.so.2')
    )


class _PhoneSpeakerMute:
    """Mute phone SmartPA earpiece/speaker amplifiers during CarPlay calls."""

    CONTROLS = ('aw_dev_0_switch', 'aw_dev_1_switch')

    def __init__(self, log=print):
        self.log = log
        self._lib = None
        self._saved = {}
        self._active = False
        self._lock = threading.Lock()
        self._atexit_registered = False

    def _load(self):
        if self._lib is not None:
            return self._lib
        if not os.path.exists('/usr/lib64/libasound.so.2'):
            return None
        try:
            self._lib = ctypes.CDLL('/usr/lib64/libasound.so.2')
            return self._lib
        except OSError:
            return None

    def _with_ctl(self, fn):
        lib = self._load()
        if lib is None:
            return
        ctl = ctypes.c_void_p()
        if lib.snd_ctl_open(ctypes.byref(ctl), b'hw:0', 0) != 0:
            return
        try:
            fn(lib, ctl)
        finally:
            lib.snd_ctl_close(ctl)

    @staticmethod
    def _rw_enum(lib, ctl, name, new_val=None):
        eid = ctypes.c_void_p()
        ev = ctypes.c_void_p()
        lib.snd_ctl_elem_id_malloc(ctypes.byref(eid))
        lib.snd_ctl_elem_value_malloc(ctypes.byref(ev))
        try:
            lib.snd_ctl_elem_id_set_interface(eid, 2)  # SND_CTL_ELEM_IFACE_MIXER
            lib.snd_ctl_elem_id_set_name(eid, name.encode())
            lib.snd_ctl_elem_value_set_id(ev, eid)
            if lib.snd_ctl_elem_read(ctl, ev) != 0:
                return None
            old = int(lib.snd_ctl_elem_value_get_enumerated(ev, 0))
            if new_val is not None and old != new_val:
                lib.snd_ctl_elem_value_set_enumerated(ev, 0, int(new_val))
                lib.snd_ctl_elem_write(ctl, ev)
            return old
        finally:
            lib.snd_ctl_elem_id_free(eid)
            lib.snd_ctl_elem_value_free(ev)

    def mute(self):
        with self._lock:
            if self._active:
                return
            saved = {}

            def _do(lib, ctl):
                for name in self.CONTROLS:
                    old = self._rw_enum(lib, ctl, name, 0)
                    if old is not None and old != 0:
                        saved[name] = old

            self._with_ctl(_do)
            if saved:
                self._saved = saved
                self._active = True
                if not self._atexit_registered:
                    atexit.register(self.restore)
                    self._atexit_registered = True
                self.log('Telephony phone speaker muted controls={}'.format(saved))

    def enforce(self):
        with self._lock:
            if not self._active:
                return

            def _do(lib, ctl):
                for name in self.CONTROLS:
                    old = self._rw_enum(lib, ctl, name, 0)
                    if old is not None and old != 0 and name not in self._saved:
                        self._saved[name] = old

            self._with_ctl(_do)

    def restore(self):
        with self._lock:
            if not self._active or not self._saved:
                return
            saved = dict(self._saved)
            self._saved.clear()
            self._active = False

            def _do(lib, ctl):
                for name, val in saved.items():
                    self._rw_enum(lib, ctl, name, val)

            self._with_ctl(_do)
            self.log('Telephony phone speaker restored controls={}'.format(saved))


def _audio_type_bucket(entry, target):
    raw = entry.get('audioType')
    if raw is None:
        return 2  # compatibility (omitted audioType)
    if not isinstance(raw, str) or not raw:
        return None
    low = raw.lower()
    if low == target.lower():
        return 0
    if low == 'default':
        return 1
    return None


def telephony_formats(info):
    """Return ordered bidirectional PCM telephony candidates (telephony -> default -> compatibility)."""
    buckets = {0: [], 1: [], 2: []}
    for entry in info.get('audioFormats', []):
        if not isinstance(entry, dict) or int(entry.get('type', 0)) != 100:
            continue
        bucket = _audio_type_bucket(entry, 'telephony')
        if bucket is not None:
            buckets[bucket].append(entry)
    candidates = []
    seen = set()
    for b in (0, 1, 2):
        entries = buckets[b]
        if not entries:
            continue
        for entry in entries:
            in_mask = int(entry.get('audioInputFormats', 0) or 0)
            out_mask = int(entry.get('audioOutputFormats', 0) or 0)
            both = in_mask & out_mask
            for bit, sample_rate, spf, ch in TELEPHONY_CANDIDATES:
                if (both & bit) and bit not in seen:
                    seen.add(bit)
                    candidates.append({'audioFormat': bit, 'sr': sample_rate, 'ch': ch, 'spf': spf})
        if candidates:
            break
    return candidates


def telephony_format(info):
    """Select the primary bidirectional PCM telephony format advertised by the HU."""
    candidates = telephony_formats(info)
    return candidates[0] if candidates else None


def alert_format(info):
    """Select output-only PCM alert ringtone format (alert -> default -> compatibility)."""
    buckets = {0: [], 1: [], 2: []}
    for entry in info.get('audioFormats', []):
        if not isinstance(entry, dict) or int(entry.get('type', 0)) != 100:
            continue
        bucket = _audio_type_bucket(entry, 'alert')
        if bucket is not None:
            buckets[bucket].append(entry)
    for b in (0, 1, 2):
        for entry in buckets[b]:
            out_mask = int(entry.get('audioOutputFormats', 0) or 0)
            for bit, sample_rate, spf, ch in ALERT_CANDIDATES:
                if out_mask & bit:
                    return {'audioFormat': bit, 'sr': sample_rate, 'ch': ch, 'spf': spf}
    return None


def synthesize_ring_pcm(sample_rate=48000, channels=2, duration_ms=200, freq1=440.0, freq2=480.0, amplitude=8000):
    """Synthesize dual-tone ringtone PCM16 little-endian samples."""
    frames = max(1, int(sample_rate * duration_ms // 1000))
    out = array.array('h')
    two_pi = 2.0 * math.pi
    for i in range(frames):
        t = i / float(sample_rate)
        sample = int(amplitude * 0.5 * (math.sin(two_pi * freq1 * t) + math.sin(two_pi * freq2 * t)))
        sample = max(-32768, min(32767, sample))
        for _ in range(channels):
            out.append(sample)
    return out.tobytes()


class TelephonyCipher:
    """Bidirectional ChaCha20-Poly1305 RTP framing for CarPlay telephony audio."""

    def __init__(self, shared, stream_id):
        salt = ('DataStream-Salt' + str(stream_id)).encode()
        out_key = crypto.hkdf_sha512(shared, salt, b'DataStream-Output-Encryption-Key', 32)
        in_key = crypto.hkdf_sha512(shared, salt, b'DataStream-Input-Encryption-Key', 32)
        self.tx_cipher = NativeChaCha(out_key)
        self.rx_cipher = NativeChaCha(in_key)
        self.counter = 0
        self.sequence = 0
        self.timestamp = 0
        self._rx_max_nonce = -1
        self._rx_replay_mask = 0

    def _check_and_record_replay(self, nonce_val):
        if self._rx_max_nonce < 0:
            self._rx_max_nonce = nonce_val
            self._rx_replay_mask = 1
            return
        if nonce_val > self._rx_max_nonce:
            shift = nonce_val - self._rx_max_nonce
            if shift >= 64:
                self._rx_replay_mask = 1
            else:
                self._rx_replay_mask = ((self._rx_replay_mask << shift) | 1) & ((1 << 64) - 1)
            self._rx_max_nonce = nonce_val
            return
        delta = self._rx_max_nonce - nonce_val
        if delta >= 64 or (self._rx_replay_mask & (1 << delta)):
            raise ValueError('telephony RTP replay detected')
        self._rx_replay_mask |= (1 << delta)

    def seal_pcm(self, pcm_le, payload_type=100, channels=1):
        frame_bytes = 2 * channels
        if len(pcm_le) % frame_bytes:
            raise ValueError('unaligned telephony PCM')
        samples = array.array('h')
        samples.frombytes(pcm_le)
        if sys.byteorder == 'little':
            samples.byteswap()
        sample_count = len(pcm_le) // frame_bytes
        header = struct.pack('>BBHII', 128, payload_type, self.sequence, self.timestamp, 0)
        nonce = self.counter.to_bytes(8, 'little')
        payload = self.tx_cipher.seal(bytes(4) + nonce, samples.tobytes(), header[4:12])
        self.sequence = (self.sequence + 1) & 65535
        self.timestamp = (self.timestamp + sample_count) & 0xffffffff
        self.counter += 1
        return header + payload + nonce

    def open_packet(self, packet):
        if len(packet) < 12 + 16 + 8:
            raise ValueError('telephony RTP packet too short')
        v_p_x_cc = packet[0]
        if (v_p_x_cc & 0xc0) != 0x80:
            raise ValueError('invalid telephony RTP version')
        csrc_count = v_p_x_cc & 0x0f
        hdr_len = 12 + csrc_count * 4
        if v_p_x_cc & 0x10:
            if len(packet) < hdr_len + 4 + 16 + 8:
                raise ValueError('telephony RTP extension header truncated')
            ext_words = struct.unpack('>H', packet[hdr_len + 2:hdr_len + 4])[0]
            hdr_len += 4 + ext_words * 4
        if len(packet) < hdr_len + 16 + 8:
            raise ValueError('telephony RTP payload truncated')
        header = packet[:12]
        nonce = packet[-8:]
        sealed = packet[hdr_len:-8]
        nonce_val = int.from_bytes(nonce, 'little')
        # Authenticate before updating replay window.
        pcm_be = self.rx_cipher.open(bytes(4) + nonce, sealed, header[4:12])
        self._check_and_record_replay(nonce_val)
        if len(pcm_be) % 2:
            raise ValueError('unaligned decrypted mono PCM')
        samples = array.array('h')
        samples.frombytes(pcm_be)
        if sys.byteorder == 'little':
            samples.byteswap()
        return samples.tobytes()


class TelephonyAudioStream:
    """Active bidirectional encrypted UDP RTP stream for CarPlay telephony."""

    def __init__(self, client, shared, fmt, log=print):
        self.fmt = dict(fmt)
        self.log = log
        tcp = client.sock.sock
        self.sock = socket.socket(tcp.family, socket.SOCK_DGRAM)
        self.control = None
        try:
            local = list(tcp.getsockname())
            local[1] = 0
            self.sock.bind(tuple(local))
            self.sock.settimeout(0.5)
            apply_dscp(self.sock, DSCP_CS6_TOS)
            self.control = socket.socket(tcp.family, socket.SOCK_DGRAM)
            self.control.bind(tuple(local))
            apply_dscp(self.control, DSCP_CS6_TOS)
            self.stream_id = int.from_bytes(os.urandom(7), 'big') or 1
            self.cipher = TelephonyCipher(shared, self.stream_id)
        except Exception:
            self.sock.close()
            if self.control is not None:
                self.control.close()
            raise
        self.stop = threading.Event()
        self.peer_addr = None
        self.process = None
        self.proc_log = None
        self.tx_thread = None
        self.rx_thread = None
        self.tx_packets = 0
        self.rx_packets = 0
        self.rx_peak = 0
        self.tx_timeouts = 0
        self.rx_errors = 0
        self.speaker_mute = None

    def description(self, profile='full'):
        desc = {
            'type': 100,
            'streamConnectionID': self.stream_id,
            'audioFormat': self.fmt['audioFormat'],
            'audioType': 'telephony',
            'audioLatencyMs': 80,
            'ch': self.fmt['ch'],
            'input': True,
            'dataPort': self.sock.getsockname()[1],
        }
        if profile == 'full':
            desc['controlPort'] = self.control.getsockname()[1]
            desc['ct'] = 1
            desc['sr'] = self.fmt['sr']
            desc['spf'] = self.fmt['spf']
        elif profile == 'no_control_port':
            desc['ct'] = 1
            desc['sr'] = self.fmt['sr']
            desc['spf'] = self.fmt['spf']
        return desc

    def start(self, response, peer, spawn_bridge=True):
        if int(response.get('streamConnectionID', self.stream_id)) != self.stream_id:
            raise ValueError('telephony stream ID mismatch')
        dest = list(peer)
        dest[1] = int(response['dataPort'])
        self.peer_addr = tuple(dest)
        self.log('Telephony audio transport peer={} dataPort={} localDataPort={} response={} sr={} ch={} spf={} streamConnectionID={}'.format(
            peer[0], response['dataPort'], self.sock.getsockname()[1], response,
            self.fmt['sr'], self.fmt['ch'], self.fmt['spf'], self.stream_id))
        if spawn_bridge:
            from .runtime_logging import ProcessOutput
            if _has_hal_call_audio():
                self.speaker_mute = _PhoneSpeakerMute(log=self.log)
                self.speaker_mute.mute()
                cmd = 'exec env HYBRIS_USE_VENDOR_NAMESPACE=yes LD_BIND_NOW=1 /usr/bin/sailplay-hal-call-audio --rate {} --channels {}'.format(
                    self.fmt['sr'], self.fmt['ch'])
                argv = ['su', 'defaultuser', '-s', '/bin/sh', '-c', cmd]
            else:
                cmd = 'exec env XDG_RUNTIME_DIR=/run/user/100000 python3 /opt/sailplay/scripts/call-audio-bridge.py --backend pulse --rate {} --channels {}'.format(
                    self.fmt['sr'], self.fmt['ch'])
                argv = ['su', 'defaultuser', '-s', '/bin/sh', '-c', cmd]
            self.process = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True)
            self.proc_log = ProcessOutput('telephony-bridge', self.process.stderr, self.process.pid)
        self.tx_thread = threading.Thread(target=self._tx_loop, name='telephony-tx', daemon=True)
        self.rx_thread = threading.Thread(target=self._rx_loop, name='telephony-rx', daemon=True)
        self.tx_thread.start()
        self.rx_thread.start()

    def _tx_loop(self):
        frame_bytes = self.fmt['spf'] * self.fmt['ch'] * 2
        interval = self.fmt['spf'] / float(self.fmt['sr'])
        silence = bytes(frame_bytes)
        buf = bytearray()
        last_send = time.monotonic()
        last_log = last_send
        tx_peak = 0
        consecutive_timeouts = 0
        stdout_fd = self.process.stdout.fileno() if self.process and self.process.stdout else None
        try:
            while not self.stop.is_set():
                if stdout_fd is not None:
                    while not self.stop.is_set() and len(buf) < frame_bytes:
                        ready, _, _ = select.select([stdout_fd], [], [], 0.04)
                        if ready:
                            chunk = os.read(stdout_fd, 4096)
                            if not chunk:
                                stdout_fd = None
                                break
                            buf.extend(chunk)
                            if len(buf) > frame_bytes * 8:
                                del buf[:-frame_bytes * 4]
                        elif time.monotonic() - last_send >= 0.06:
                            break
                else:
                    self.stop.wait(interval)
                if self.stop.is_set():
                    break
                if len(buf) >= frame_bytes:
                    pcm = bytes(buf[:frame_bytes])
                    del buf[:frame_bytes]
                    samples = array.array('h')
                    samples.frombytes(pcm)
                    tx_peak = max(tx_peak, max(map(abs, samples), default=0))
                else:
                    pcm = silence
                packet = self.cipher.seal_pcm(pcm, channels=self.fmt['ch'])
                try:
                    self.sock.sendto(packet, self.peer_addr)
                    consecutive_timeouts = 0
                    self.tx_packets += 1
                    last_send = time.monotonic()
                except (socket.timeout, TimeoutError, BlockingIOError):
                    self.tx_timeouts += 1
                    consecutive_timeouts += 1
                    if consecutive_timeouts >= 20:
                        raise TimeoutError('telephony UDP send stalled')
                sent = time.monotonic()
                if sent - last_log >= 10:
                    rx_peak = self.rx_peak
                    self.rx_peak = 0
                    self.log('Telephony RTP txPackets={} rxPackets={} txPeak={} rxPeak={} txTimeouts={} rxErrors={}'.format(
                        self.tx_packets, self.rx_packets, tx_peak, rx_peak, self.tx_timeouts, self.rx_errors))
                    last_log = sent
                    tx_peak = 0
        except Exception as error:
            if not self.stop.is_set():
                self.log('Telephony TX stopped: {} {}'.format(type(error).__name__, error))

    def _rx_loop(self):
        stdin_fd = self.process.stdin.fileno() if self.process and self.process.stdin else None
        first_rx = True
        first_ctrl = True
        sockets = [self.sock] + ([self.control] if self.control is not None else [])
        try:
            while not self.stop.is_set():
                try:
                    ready, _, _ = select.select(sockets, [], [], 0.5)
                except (OSError, ValueError):
                    break
                if not ready:
                    continue
                for sock in ready:
                    try:
                        packet, addr = sock.recvfrom(4096)
                    except (socket.timeout, TimeoutError, BlockingIOError):
                        continue
                    except OSError:
                        return
                    if not packet:
                        continue
                    if sock is self.control:
                        if first_ctrl:
                            first_ctrl = False
                            self.log('Telephony CTRL first packet from={} bytes={} head={}'.format(
                                addr, len(packet), packet[:16].hex()))
                        continue
                    try:
                        pcm_le = self.cipher.open_packet(packet)
                    except Exception as error:
                        self.rx_errors += 1
                        if self.rx_errors <= 3:
                            self.log('Telephony RX decrypt error from={} bytes={} err={}'.format(
                                addr, len(packet), error))
                        continue
                    if first_rx:
                        first_rx = False
                        self.log('Telephony RX first authenticated packet from={} bytes={} pcmBytes={}'.format(
                            addr, len(packet), len(pcm_le)))
                    self.rx_packets += 1
                    rx_samples = array.array('h')
                    rx_samples.frombytes(pcm_le)
                    peak = max(map(abs, rx_samples), default=0)
                    if peak > self.rx_peak:
                        self.rx_peak = peak
                    if stdin_fd is not None:
                        try:
                            view = memoryview(pcm_le)
                            while view:
                                written = os.write(stdin_fd, view)
                                if written <= 0:
                                    raise OSError('short write to telephony bridge')
                                view = view[written:]
                        except OSError:
                            stdin_fd = None
        except Exception as error:
            if not self.stop.is_set():
                self.log('Telephony RX stopped: {} {}'.format(type(error).__name__, error))

    def close(self, client=None):
        self.stop.set()
        if client is not None:
            try:
                status, _, _ = client.request(
                    'TEARDOWN', '/',
                    plistlib.dumps({'streams': [{'type': 100, 'streamConnectionID': self.stream_id}]},
                                   fmt=plistlib.FMT_BINARY),
                    {'Content-Type': 'application/x-apple-binary-plist'})
                self.log('Telephony TEARDOWN status={}'.format(status))
            except Exception as error:
                self.log('Telephony TEARDOWN error: {}'.format(type(error).__name__))
        if self.process is not None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        if self.tx_thread is not None:
            self.tx_thread.join(1.5)
        if self.rx_thread is not None:
            self.rx_thread.join(1.5)
        if self.process is not None:
            for pipe in (self.process.stdin, self.process.stdout):
                try:
                    if pipe:
                        pipe.close()
                except OSError:
                    pass
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                    self.process.wait(timeout=2)
                except Exception:
                    pass
        try:
            self.sock.close()
        except OSError:
            pass
        if self.control is not None:
            try:
                self.control.close()
            except OSError:
                pass
        if self.proc_log is not None:
            self.proc_log.close()
        if self.speaker_mute is not None:
            self.speaker_mute.restore()
            self.speaker_mute = None


class TelephonyCallRouter:
    """Route native Sailfish calls over Wi-Fi AirPlay bidirectional telephony audio."""

    def __init__(self, client, shared, info, modes, mode_lock, mode_revision,
                 media_audio=None, log=print, spawn_bridge=True):
        self.client = client
        self.shared = shared
        self.candidates = telephony_formats(info)
        self.fmt = self.candidates[0] if self.candidates else None
        self.modes = modes
        self.mode_lock = mode_lock
        self.mode_revision = mode_revision
        self.media_audio = media_audio
        self.log = log
        self.spawn_bridge = spawn_bridge
        self.stop = threading.Event()
        self.thread = None
        self.voice = None
        self.routes = None
        self.voicecall_record_enabled = False
        self.stream = None
        self.active_calls = ()
        self.media_suspended = False

    def _set_voicecall_record(self, enable):
        if self.routes is None:
            return
        try:
            if enable and not self.voicecall_record_enabled:
                self.routes.Enable(VOICECALL_RECORD)
                self.voicecall_record_enabled = True
                self.log('Telephony Route.Manager Enable(voicecallrecord)')
            elif not enable and self.voicecall_record_enabled:
                self.routes.Disable(VOICECALL_RECORD)
                self.voicecall_record_enabled = False
                self.log('Telephony Route.Manager Disable(voicecallrecord)')
        except Exception as error:
            name = getattr(error, 'get_dbus_name', lambda: type(error).__name__)()
            self.log('Telephony Route.Manager voicecallrecord={} error={}'.format(enable, name))

    def _set_phone_call_mode(self, active):
        with self.mode_lock:
            for app in self.modes.get('appStates', []):
                if app.get('appStateID') == 2:
                    app['entity'] = 1 if active else 0
            if active:
                for res in self.modes.get('resources', []):
                    if res.get('resourceID') == 2:
                        res['entity'] = 1
                        res['permanentEntity'] = 1
            self.mode_revision[0] += 1
            snapshot = copy.deepcopy(self.modes)
        status, _, body = self.client.request(
            'POST', '/command',
            plistlib.dumps({'type': 'modesChanged', 'params': snapshot}, fmt=plistlib.FMT_BINARY),
            {'Content-Type': 'application/x-apple-binary-plist'})
        result = plistlib.loads(body).get('status', 0) if body else 0
        self.log('Telephony modesChanged phoneCall={} HTTP={} status={}'.format(active, status, result))
        return status == 200 and result == 0

    def _start_call_stream(self):
        if self.stream is not None or self.fmt is None:
            return
        if self.media_audio is not None:
            try:
                self.media_suspended = bool(self.media_audio.suspend(self.client))
            except Exception as error:
                self.log('Telephony media suspend error: {}'.format(type(error).__name__))
        if not _has_hal_call_audio():
            self._set_voicecall_record(True)
        self._set_phone_call_mode(True)
        stream = None
        try:
            response = None
            candidates = getattr(self, 'candidates', None) or ([self.fmt] if self.fmt else [])
            for fmt in candidates:
                stream = TelephonyAudioStream(self.client, self.shared, fmt, log=self.log)
                for profile in ('full', 'no_control_port', 'minimal'):
                    status, _, body = self.client.request(
                        'SETUP', '/setup',
                        plistlib.dumps({'streams': [stream.description(profile=profile)]}, fmt=plistlib.FMT_BINARY),
                        {'Content-Type': 'application/x-apple-binary-plist'})
                    self.log('Telephony SETUP format=0x{:x} profile={} status={}'.format(
                        fmt['audioFormat'], profile, status))
                    if status == 200:
                        response = next(s for s in plistlib.loads(body)['streams'] if s['type'] == 100)
                        self.fmt = fmt
                        break
                    if status not in SETUP_FALLBACK_STATUSES:
                        raise RuntimeError('telephony SETUP rejected status={}'.format(status))
                if response is not None:
                    break
                stream.close(client=None)
                stream = None
            if response is None or stream is None:
                raise RuntimeError('telephony SETUP rejected across all formats/profiles')
            stream.start(response, self.client.sock.sock.getpeername(), spawn_bridge=self.spawn_bridge)
            self.stream = stream
        except Exception as error:
            self.log('Telephony start failed: {} {}'.format(type(error).__name__, error))
            if stream is not None:
                stream.close(client=None)
            self._set_voicecall_record(False)
            self._set_phone_call_mode(False)
            self._resume_media()

    def _resume_media(self):
        if self.stop.is_set():
            self.media_suspended = False
            return
        if self.media_audio is not None and self.media_suspended:
            try:
                self.media_audio.reopen(self.client, self.client.sock.sock.getpeername())
            except Exception as error:
                self.log('Telephony media reopen error: {}'.format(type(error).__name__))
            self.media_suspended = False

    def _stop_call_stream(self):
        if self.stream is not None:
            self.stream.close(client=self.client)
            self.stream = None
        self._set_voicecall_record(False)
        self._set_phone_call_mode(False)
        self._resume_media()

    def poll(self):
        properties = self.voice.GetAll(VOICE_MANAGER)
        calls = tuple(map(str, properties.get('voiceCalls', [])))
        if calls and not self.active_calls:
            self.active_calls = calls
            self.log('Telephony call detected count={}; starting AirPlay telephony stream'.format(len(calls)))
            self._start_call_stream()
        elif not calls and self.active_calls:
            self.active_calls = ()
            self.log('Telephony call ended; stopping AirPlay telephony stream')
            self._stop_call_stream()
        elif calls:
            self.active_calls = calls
            if self.stream is not None and self.stream.speaker_mute is not None:
                self.stream.speaker_mute.enforce()

    def run(self):
        import dbus
        system = None
        session = None
        try:
            system = dbus.SystemBus(private=True)
            self.routes = network_interface(
                network_object(system, ROUTE_MANAGER, ROUTE_PATH), ROUTE_MANAGER)
            session_address = os.environ.get('DBUS_SESSION_BUS_ADDRESS') or \
                'unix:path=/run/user/100000/dbus/user_bus_socket'
            session = dbus.bus.BusConnection(session_address)
            self.voice = network_interface(
                network_object(session, 'org.nemomobile.voicecall', '/'),
                'org.freedesktop.DBus.Properties')
            while not self.stop.is_set():
                try:
                    self.poll()
                except Exception as error:
                    name = getattr(error, 'get_dbus_name', lambda: type(error).__name__)()
                    self.log('Telephony call monitor error=' + name)
                self.stop.wait(0.5)
        except Exception as error:
            name = getattr(error, 'get_dbus_name', lambda: type(error).__name__)()
            self.log('Telephony call monitor init error=' + name)
        finally:
            if self.stream is not None or self.media_suspended or self.voicecall_record_enabled:
                try:
                    self._stop_call_stream()
                except Exception:
                    pass
            if session is not None:
                session.close()
            if system is not None:
                system.close()

    def start(self):
        if self.fmt is not None and self.thread is None and not self.stop.is_set():
            self.thread = threading.Thread(target=self.run, name='telephony-audio', daemon=True)
            self.thread.start()
            self.log('AirPlay telephony call monitor started format={}Hz/{}ch'.format(
                self.fmt['sr'], self.fmt['ch']))

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(5)


class AlertToneStream:
    """Output-only type=100 alert ringtone stream (does not claim microphone)."""

    def __init__(self, client, shared, fmt, log=print):
        self.client = client
        self.fmt = dict(fmt)
        self.log = log
        tcp = client.sock.sock
        self.sock = socket.socket(tcp.family, socket.SOCK_DGRAM)
        try:
            local = list(tcp.getsockname())
            local[1] = 0
            self.sock.bind(tuple(local))
            self.sock.settimeout(0.5)
            apply_dscp(self.sock, DSCP_CS6_TOS)
            self.stream_id = int.from_bytes(os.urandom(7), 'big') or 1
            self.cipher = TelephonyCipher(shared, self.stream_id)
        except Exception:
            self.sock.close()
            raise
        self.active = False

    def description(self):
        return {
            'type': 100,
            'streamConnectionID': self.stream_id,
            'audioFormat': self.fmt['audioFormat'],
            'audioType': 'alert',
            'audioLatencyMs': 100,
            'ct': 1,
            'sr': self.fmt['sr'],
            'ch': self.fmt['ch'],
            'input': False,
            'spf': self.fmt['spf'],
        }

    def start(self, peer):
        status, _, body = self.client.request(
            'SETUP', '/setup',
            plistlib.dumps({'streams': [self.description()]}, fmt=plistlib.FMT_BINARY),
            {'Content-Type': 'application/x-apple-binary-plist'})
        if status != 200:
            raise RuntimeError('alert SETUP rejected status={}'.format(status))
        response = next(s for s in plistlib.loads(body)['streams'] if s['type'] == 100)
        dest = list(peer)
        dest[1] = int(response['dataPort'])
        self.sock.connect(tuple(dest))
        self.active = True
        return response

    def send_burst(self, duration_ms=200):
        """Send one synthesized dual-tone ring burst split into spf-sized RTP packets."""
        if not self.active:
            return 0
        pcm = synthesize_ring_pcm(self.fmt['sr'], self.fmt['ch'], duration_ms=duration_ms)
        step = self.fmt['spf'] * self.fmt['ch'] * 2
        sent = 0
        for offset in range(0, len(pcm), step):
            chunk = pcm[offset:offset + step]
            if len(chunk) < step:
                chunk = chunk + bytes(step - len(chunk))
            self.sock.send(self.cipher.seal_pcm(chunk, payload_type=100, channels=self.fmt['ch']))
            sent += 1
        return sent

    def close(self):
        try:
            if self.active:
                self.client.request(
                    'TEARDOWN', '/',
                    plistlib.dumps(
                        {'streams': [{'type': 100, 'streamConnectionID': self.stream_id}]},
                        fmt=plistlib.FMT_BINARY),
                    {'Content-Type': 'application/x-apple-binary-plist'})
        except Exception:
            pass
        finally:
            self.active = False
            try:
                self.sock.close()
            except OSError:
                pass

