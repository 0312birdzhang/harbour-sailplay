"""Bounded plain RTSP transport for initial AirPlay discovery."""
import errno
import logging
import plistlib
import socket
import threading
import time


def classify_incoming_teardown(body):
    """Classify an incoming RTSP TEARDOWN body per HyperCar rtsp.rs.

    Distinguishes:
    - ('whole_session', []) for an empty request body
    - ('empty_streams', []) for a binary plist containing an empty streams list
      (must not be treated blindly as a full-session disconnect)
    - ('streams', streams_list) for stream-specific teardown requests
    """
    if not body:
        return 'whole_session', []
    try:
        parsed = plistlib.loads(body)
    except Exception:
        return 'unknown', []
    if not isinstance(parsed, dict):
        return 'unknown', []
    streams = parsed.get('streams')
    if streams is None:
        return 'whole_session', []
    if isinstance(streams, list):
        if not streams:
            return 'empty_streams', []
        return 'streams', streams
    return 'unknown', []


class RTSPClient:
    def __init__(self, sock):
        self.sock, self.sequence, self.buffer = sock, 0, b''
        self._broken = False
        self._closing = False
        # Requests come from the session thread, the feedback thread and the
        # iAP2 tunnel; each request/response pair must not interleave.
        self.lock = threading.RLock()

    def close_gate(self):
        """Reject new control requests once whole-session teardown begins."""
        with self.lock:
            self._closing = True

    def teardown_session(self, timeout=5.0):
        """Send whole-session TEARDOWN / (no streams/teardownType) with bounded budget.

        Matches 24A446 normal-disconnect behavior (spec 88): blocks concurrent
        control requests via _closing, sends a single whole-session TEARDOWN,
        and never raises if the peer already closed the socket.
        """
        with self.lock:
            if self._closing or self._broken:
                self._closing = True
                return None
            self._closing = True
            prev_timeout = None
            raw_sock = getattr(self.sock, 'sock', self.sock)
            try:
                if hasattr(raw_sock, 'gettimeout'):
                    prev_timeout = raw_sock.gettimeout()
                if hasattr(raw_sock, 'settimeout'):
                    raw_sock.settimeout(timeout)
                status, _, _ = self._request('TEARDOWN', '/', b'', {'User-Agent': 'AirPlay/566.25.21'})
                return status
            except Exception:
                self._broken = True
                return None
            finally:
                if prev_timeout is not None and hasattr(raw_sock, 'settimeout'):
                    try:
                        raw_sock.settimeout(prev_timeout)
                    except OSError:
                        pass

    def enable_encryption(self, keys):
        from .controlcipher import ControlCipher
        with self.lock:
            self.sock = EncryptedSocket(self.sock, ControlCipher(keys.read_key, keys.write_key), self.buffer)
            self.buffer = b''

    def request(self, method, path, body=b'', headers=None):
        with self.lock:
            if self._closing:
                raise OSError('RTSP control stream is closing')
            if self._broken:
                raise OSError('RTSP control stream desynchronized')
            try:
                return self._request(method, path, body, headers)
            except Exception:
                self._broken = True
                raise

    def _request(self, method, path, body=b'', headers=None):
        # Retry receiving the SAME feedback response; never resend a request
        # or advance CSeq after a receive timeout on the encrypted stream.
        self.receive_deadline=time.monotonic()+20 if path=='/feedback' else None
        self.sequence += 1
        fields = {'CSeq': str(self.sequence), 'Content-Length': str(len(body)),
                  'User-Agent': 'Sailplay/0.1'}
        fields.update(headers or {})
        if any('\r' in str(v) or '\n' in str(v) for v in list(fields) + list(fields.values())):
            raise ValueError('invalid RTSP header')
        self.sock.sendall(('{} {} RTSP/1.0\r\n'.format(method, path) + ''.join(
            '{}: {}\r\n'.format(k, v) for k, v in fields.items()) + '\r\n').encode('ascii') + body)
        while b'\r\n\r\n' not in self.buffer:
            if len(self.buffer) > 65536:
                raise ValueError('oversized RTSP header')
            self._receive()
        head, self.buffer = self.buffer.split(b'\r\n\r\n', 1)
        lines = head.decode('ascii').split('\r\n')
        status = int(lines[0].split()[1])
        response = {}
        for line in lines[1:]:
            key, value = line.split(':', 1)
            key = key.lower()
            if key in response:
                raise ValueError('duplicate RTSP header')
            response[key] = value.strip()
        if response.get('cseq') != str(self.sequence):
            raise ValueError('RTSP sequence mismatch')
        size = int(response.get('content-length', '0'))
        if not 0 <= size <= 4 * 1024 * 1024:
            raise ValueError('oversized RTSP body')
        while len(self.buffer) < size:
            self._receive()
        payload, self.buffer = self.buffer[:size], self.buffer[size:]
        return status, response, payload

    def _receive(self):
        while True:
            try:
                data = self.sock.recv(16384)
                break
            except socket.timeout:
                if self.receive_deadline is None or time.monotonic()>=self.receive_deadline:raise
                print('RTSP feedback response delayed; retaining request CSeq={}'.format(self.sequence),flush=True)
        if not data:
            raise EOFError('RTSP peer closed')
        self.buffer += data


class EncryptedSocket:
    def __init__(self, sock, cipher, initial=b''):
        self.sock, self.cipher = sock, cipher
        self.encrypted, self.plain = initial, b''

    def sendall(self, data):
        self.sock.sendall(self.cipher.encrypt(data))

    def recv(self, size):
        while not self.plain:
            result = self.cipher.decrypt(self.encrypted)
            self.encrypted = result.rest
            self.plain += result.data
            if self.plain:
                break
            data = self.sock.recv(16384)
            if not data:
                if self.encrypted:
                    raise EOFError('truncated encrypted control frame')
                return b''
            self.encrypted += data
        data, self.plain = self.plain[:size], self.plain[size:]
        return data

    def close(self):
        self.sock.close()


def configure_tcp_liveness(sock):
    """Enable TCP_NODELAY and fast keepalive/user-timeout detection (~19-20s)."""
    for level, opt, val in (
        (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
        (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
        (socket.IPPROTO_TCP, getattr(socket, 'TCP_KEEPIDLE', None), 10),
        (socket.IPPROTO_TCP, getattr(socket, 'TCP_KEEPINTVL', None), 3),
        (socket.IPPROTO_TCP, getattr(socket, 'TCP_KEEPCNT', None), 3),
        (socket.IPPROTO_TCP, getattr(socket, 'TCP_USER_TIMEOUT', 18), 20000),
    ):
        if opt is None:
            continue
        try:
            sock.setsockopt(level, opt, val)
        except OSError:
            pass


def connect(address, port, interface, timeout=5, bind_device=False, source_address_wait=0,
            refused_wait=0):
    # A link-local IPv6 destination requires the Wi-Fi interface scope ID.
    family = socket.AF_INET6 if ':' in address else socket.AF_INET
    started = time.monotonic()
    deadline = started + source_address_wait
    # A head unit can hand out its Wi-Fi credentials before its AirPlay server
    # listens; the control connection is then refused for several seconds.
    refused_deadline = started + refused_wait
    attempts = 0
    refused = 0
    while True:
        sock = socket.socket(family, socket.SOCK_STREAM)
        attempts += 1
        try:
            sock.settimeout(timeout)
            if bind_device:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b'\0')
            destination = (address.split('%')[0], port, 0, socket.if_nametoindex(interface)) if family == socket.AF_INET6 else (address, port)
            sock.connect(destination)
            configure_tcp_liveness(sock)
            if refused:
                logging.info('AirPlay receiver listening address=%s port=%s refusedAttempts=%d elapsedMs=%.1f',
                             address, port, refused, (time.monotonic() - started) * 1000)
            elif attempts > 1:
                logging.info('AirPlay IPv6 source address ready interface=%s attempts=%d elapsedMs=%.1f',
                             interface, attempts, (time.monotonic() - started) * 1000)
            return RTSPClient(sock)
        except OSError as error:
            sock.close()
            if error.errno == errno.ECONNREFUSED:
                remaining = refused_deadline - time.monotonic()
                if remaining <= 0:
                    raise
                if not refused:
                    logging.info('AirPlay receiver not listening yet address=%s port=%s waitSeconds=%s',
                                 address, port, refused_wait)
                refused += 1
                time.sleep(min(.5, remaining))
                continue
            remaining = deadline - time.monotonic()
            if family != socket.AF_INET6 or error.errno != errno.EADDRNOTAVAIL or remaining <= 0:
                raise
            if attempts == 1:
                logging.info('AirPlay IPv6 source address pending interface=%s waitSeconds=%s',
                             interface, source_address_wait)
            time.sleep(min(.2, remaining))
        except BaseException:
            sock.close()
            raise
