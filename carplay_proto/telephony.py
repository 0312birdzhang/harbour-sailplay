"""CarPlay native bidirectional telephony audio stream (RTSP type=100, audioType='telephony')."""
import array
import copy
import os
import plistlib
import socket
import struct
import subprocess
import sys
import threading
import time

from . import crypto
from .nativecrypto import NativeChaCha

# CarPlay PCM audioFormat bitmask -> (sample_rate, channels, samples_per_frame_20ms)
TELEPHONY_FORMATS = (
    (0x00000010, 16000, 1, 320),   # 16 kHz 16-bit mono (wideband speech, preferred)
    (0x00000040, 24000, 1, 480),   # 24 kHz 16-bit mono
    (0x00000004, 8000, 1, 160),    # 8 kHz 16-bit mono (narrowband)
    (0x00008000, 48000, 2, 960),   # 48 kHz 16-bit stereo fallback
)


def negotiate_telephony_format(info):
    """Pick the best PCM format advertised by the HU for audioType='telephony'."""
    for entry in info.get('audioFormats', []):
        if int(entry.get('type', 0)) != 100 or entry.get('audioType') != 'telephony':
            continue
        out_mask = int(entry.get('audioOutputFormats', 0))
        in_mask = int(entry.get('audioInputFormats', 0))
        common = out_mask & in_mask if in_mask else out_mask
        for bit, sr, ch, spf in TELEPHONY_FORMATS:
            if common & bit:
                return {'audioFormat': bit, 'sr': sr, 'ch': ch, 'spf': spf, 'input': bool(in_mask & bit)}
        for bit, sr, ch, spf in TELEPHONY_FORMATS:
            if out_mask & bit:
                return {'audioFormat': bit, 'sr': sr, 'ch': ch, 'spf': spf, 'input': False}
    return None


class TelephonyCodec:
    """Bidirectional ChaCha20-Poly1305 RTP codec for CarPlay telephony."""
    def __init__(self, shared, stream_id):
        salt = ('DataStream-Salt' + str(stream_id)).encode()
        out_key = crypto.hkdf_sha512(shared, salt, b'DataStream-Output-Encryption-Key', 32)
        in_key = crypto.hkdf_sha512(shared, salt, b'DataStream-Input-Encryption-Key', 32)
        self.tx_cipher = NativeChaCha(out_key)
        self.rx_cipher = NativeChaCha(in_key)
        self.tx_counter = 0
        self.tx_seq = 0
        self.tx_ts = 0

    def encode(self, pcm_le, channels):
        frame_bytes = 2 * channels
        if len(pcm_le) % frame_bytes:
            raise ValueError('unaligned telephony PCM')
        pcm = array.array('h')
        pcm.frombytes(pcm_le)
        if sys.byteorder == 'little':
            pcm.byteswap()
        samples = len(pcm_le) // frame_bytes
        header = struct.pack('>BBHII', 128, 100, self.tx_seq, self.tx_ts, 0)
        nonce = self.tx_counter.to_bytes(8, 'little')
        payload = self.tx_cipher.seal(bytes(4) + nonce, pcm.tobytes(), header[4:12])
        self.tx_seq = (self.tx_seq + 1) & 0xffff
        self.tx_ts = (self.tx_ts + samples) & 0xffffffff
        self.tx_counter += 1
        return header + payload + nonce

    def decode(self, packet):
        if len(packet) <= 36:
            return b''
        header = packet[:12]
        nonce = packet[-8:]
        ciphertext = packet[12:-8]
        plain = self.rx_cipher.open(bytes(4) + nonce, ciphertext, header[4:12])
        if not plain or len(plain) % 2:
            return b''
        pcm = array.array('h')
        pcm.frombytes(plain)
        if sys.byteorder == 'little':
            pcm.byteswap()
        return pcm.tobytes()


class TelephonyAudio:
    """Monitors SailfishOS VoiceCallManager and bridges active calls over CarPlay telephony."""
    def __init__(self, client, shared, info, modes, mode_lock, main_audio=None, duck=None, log=print):
        self.client = client
        self.shared = shared
        self.info = info
        self.modes = modes
        self.mode_lock = mode_lock
        self.main_audio = main_audio
        self.duck = duck if duck is not None else [1.0]
        self.log = log
        self.fmt = negotiate_telephony_format(info)
        self.stop = threading.Event()
        self.thread = None
        self.active = False
        self.stream_id = None
        self.sock = None
        self.control = None
        self.codec = None
        self.tx_proc = None
        self.rx_proc = None
        self.tx_thread = None
        self.rx_thread = None
        self.call_stop = threading.Event()

    def start(self):
        if not self.fmt:
            self.log('CarPlay telephony: HU does not advertise supported telephony PCM format')
            return False
        self.log('CarPlay telephony ready: sr={} ch={} spf={} format=0x{:x} input={}'.format(
            self.fmt['sr'], self.fmt['ch'], self.fmt['spf'], self.fmt['audioFormat'], self.fmt['input']))
        self.thread = threading.Thread(target=self._monitor, daemon=True)
        self.thread.start()
        return True

    def _has_active_call(self):
        try:
            result = subprocess.run(
                ['su', 'defaultuser', '-s', '/bin/sh', '-c',
                 'exec env DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/100000/dbus/user_bus_socket '
                 'python3 -c "import dbus; b=dbus.SessionBus(); '
                 'p=dbus.Interface(b.get_object(\'org.nemomobile.voicecall\',\'/\'),\'org.freedesktop.DBus.Properties\')'
                 '.GetAll(\'org.nemomobile.voicecall.VoiceCallManager\'); '
                 'print(len(p.get(\'voiceCalls\',[])))"'],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2, universal_newlines=True)
            return result.returncode == 0 and int(result.stdout.strip() or '0') > 0
        except Exception:
            return False

    def _send_phone_mode(self, active):
        headers = {'Content-Type': 'application/x-apple-binary-plist'}
        with self.mode_lock:
            payload_modes = copy.deepcopy(self.modes)
            payload_modes['appStates'] = [{'appStateID': 1, 'entity': 1 if active else 0}]
            if self.main_audio:
                self.main_audio.gain = 0.0 if active else (
                    self.duck[0] if self.modes['resources'][1]['entity'] == 1 else 0.0)
        try:
            status, _, _ = self.client.request(
                'POST', '/command',
                plistlib.dumps({'type': 'modesChanged', 'params': payload_modes}, fmt=plistlib.FMT_BINARY),
                headers)
            self.log('CarPlay telephony modesChanged active={} status={}'.format(active, status))
            return status == 200
        except Exception as error:
            self.log('CarPlay telephony modesChanged failed: {}: {}'.format(type(error).__name__, error))
            return False

    def _start_call_stream(self):
        if self.active:
            return
        self.call_stop.clear()
        self._send_phone_mode(True)
        tcp = self.client.sock.sock
        sock = socket.socket(tcp.family, socket.SOCK_DGRAM)
        control = socket.socket(tcp.family, socket.SOCK_DGRAM)
        try:
            local = list(tcp.getsockname())
            local[1] = 0
            sock.bind(tuple(local))
            sock.settimeout(0.5)
            control.bind(tuple(local))
            stream_id = int.from_bytes(os.urandom(7), 'big') or 1
            desc = {
                'type': 100,
                'streamConnectionID': stream_id,
                'audioFormat': self.fmt['audioFormat'],
                'audioType': 'telephony',
                'audioLatencyMs': 100,
                'ct': 1,
                'sr': self.fmt['sr'],
                'ch': self.fmt['ch'],
                'input': self.fmt['input'],
                'controlPort': control.getsockname()[1],
                'spf': self.fmt['spf'],
            }
            headers = {'Content-Type': 'application/x-apple-binary-plist'}
            status, _, body = self.client.request(
                'SETUP', '/setup',
                plistlib.dumps({'streams': [desc]}, fmt=plistlib.FMT_BINARY), headers)
            self.log('CarPlay telephony SETUP status={}'.format(status))
            if status != 200:
                sock.close()
                control.close()
                self._send_phone_mode(False)
                return
            resp = next(s for s in plistlib.loads(body)['streams'] if s['type'] == 100)
            peer = list(tcp.getpeername())
            peer[1] = int(resp['dataPort'])
            sock.connect(tuple(peer))
            self.sock = sock
            self.control = control
            self.stream_id = stream_id
            self.codec = TelephonyCodec(self.shared, stream_id)
            self.active = True
            self.tx_thread = threading.Thread(target=self._run_downlink, daemon=True)
            self.tx_thread.start()
            if self.fmt['input']:
                self.rx_thread = threading.Thread(target=self._run_uplink, daemon=True)
                self.rx_thread.start()
            self.log('CarPlay telephony stream started peerPort={} input={}'.format(
                resp['dataPort'], self.fmt['input']))
        except Exception as error:
            self.log('CarPlay telephony start failed: {}: {}'.format(type(error).__name__, error))
            try:
                sock.close()
            except Exception:
                pass
            try:
                control.close()
            except Exception:
                pass
            self._send_phone_mode(False)

    def _run_downlink(self):
        sr, ch, spf = self.fmt['sr'], self.fmt['ch'], self.fmt['spf']
        chunk_bytes = spf * ch * 2
        try:
            self.tx_proc = subprocess.Popen(
                ['su', 'defaultuser', '-s', '/bin/sh', '-c',
                 'exec env XDG_RUNTIME_DIR=/run/user/100000 python3 /opt/sailplay/scripts/telephony-audio.py downlink {} {}'.format(sr, ch)],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            buf = bytearray()
            while not self.call_stop.is_set() and not self.stop.is_set():
                data = self.tx_proc.stdout.read(chunk_bytes - len(buf))
                if not data:
                    break
                buf.extend(data)
                if len(buf) >= chunk_bytes:
                    pkt = self.codec.encode(bytes(buf[:chunk_bytes]), ch)
                    del buf[:chunk_bytes]
                    try:
                        self.sock.send(pkt)
                    except OSError:
                        break
        except Exception as error:
            self.log('CarPlay telephony downlink error: {}: {}'.format(type(error).__name__, error))
        finally:
            if self.tx_proc:
                try:
                    self.tx_proc.terminate()
                    self.tx_proc.wait(timeout=1)
                except Exception:
                    pass
                self.tx_proc = None

    def _run_uplink(self):
        sr, ch = self.fmt['sr'], self.fmt['ch']
        try:
            self.rx_proc = subprocess.Popen(
                ['su', 'defaultuser', '-s', '/bin/sh', '-c',
                 'exec env XDG_RUNTIME_DIR=/run/user/100000 python3 /opt/sailplay/scripts/telephony-audio.py uplink {} {}'.format(sr, ch)],
                stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
            while not self.call_stop.is_set() and not self.stop.is_set():
                try:
                    pkt = self.sock.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not pkt:
                    continue
                try:
                    pcm = self.codec.decode(pkt)
                    if pcm and self.rx_proc and self.rx_proc.stdin:
                        self.rx_proc.stdin.write(pcm)
                        self.rx_proc.stdin.flush()
                except Exception:
                    continue
        except Exception as error:
            self.log('CarPlay telephony uplink error: {}: {}'.format(type(error).__name__, error))
        finally:
            if self.rx_proc:
                try:
                    if self.rx_proc.stdin:
                        self.rx_proc.stdin.close()
                    self.rx_proc.terminate()
                    self.rx_proc.wait(timeout=1)
                except Exception:
                    pass
                self.rx_proc = None

    def _stop_call_stream(self):
        if not self.active:
            return
        self.call_stop.set()
        if self.tx_proc:
            try:
                self.tx_proc.terminate()
            except Exception:
                pass
        if self.rx_proc:
            try:
                self.rx_proc.terminate()
            except Exception:
                pass
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
        if self.control:
            try:
                self.control.close()
            except Exception:
                pass
            self.control = None
        if self.tx_thread:
            self.tx_thread.join(1.5)
            self.tx_thread = None
        if self.rx_thread:
            self.rx_thread.join(1.5)
            self.rx_thread = None
        if self.stream_id is not None:
            try:
                headers = {'Content-Type': 'application/x-apple-binary-plist'}
                self.client.request(
                    'TEARDOWN', '/',
                    plistlib.dumps({'streams': [{'type': 100, 'streamConnectionID': self.stream_id}]},
                                   fmt=plistlib.FMT_BINARY), headers)
            except Exception:
                pass
            self.stream_id = None
        self.active = False
        self._send_phone_mode(False)
        self.log('CarPlay telephony stream stopped')

    def _monitor(self):
        while not self.stop.is_set():
            has_call = self._has_active_call()
            if has_call and not self.active:
                self._start_call_stream()
            elif not has_call and self.active:
                self._stop_call_stream()
            self.stop.wait(0.5)
        self._stop_call_stream()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(3.0)
            self.thread = None
        self._stop_call_stream()
