"""Advertise _carplay-ctrl._tcp over mDNS and accept /ctrl-int/1/connect invites."""
import ipaddress
import socket
import struct
import threading


SERVICE_NAME = (b'_carplay-ctrl', b'_tcp', b'local')
MDNS_ADDR = ('224.0.0.251', 5353)
MDNS_ADDR6 = ('ff02::fb', 5353, 0, 0)


def _encode_name(labels):
    return b''.join(bytes([len(label)]) + label for label in labels) + b'\x00'


def _encode_txt(entries):
    out = bytearray()
    for key, value in entries:
        item = '{}={}'.format(key, value).encode('utf-8')
        out.append(len(item))
        out.extend(item)
    return bytes(out) or b'\x00'


def build_ctrl_announcement(bt_address, port, ipv4_address, instance_name='sender',
                            srcvers='950.7.1', ttl=120, ipv6_address=None):
    """Build an mDNS response advertising _carplay-ctrl._tcp on a fixed TCP port."""
    inst_label = instance_name.encode('ascii', 'ignore') or b'sender'
    instance = (inst_label,) + SERVICE_NAME
    host = (inst_label, b'local')

    ptr_rdata = _encode_name(instance)
    srv_rdata = struct.pack('!3H', 0, 0, int(port)) + _encode_name(host)
    txt_rdata = _encode_txt([
        ('id', str(bt_address).upper()),
        ('name', instance_name),
        ('srcvers', srcvers),
    ])

    records = [
        (SERVICE_NAME, 12, 0x0001, ttl, ptr_rdata),
        (instance, 33, 0x8001, ttl, srv_rdata),
        (instance, 16, 0x8001, ttl, txt_rdata),
    ]
    if ipv4_address:
        addr = ipaddress.IPv4Address(ipv4_address)
        records.append((host, 1, 0x8001, ttl, addr.packed))
    if ipv6_address:
        addr6 = ipaddress.IPv6Address(str(ipv6_address).split('%')[0])
        records.append((host, 28, 0x8001, ttl, addr6.packed))

    header = struct.pack('!6H', 0, 0x8400, 0, len(records), 0, 0)
    body = bytearray()
    for name, kind, cls, rttl, rdata in records:
        body.extend(_encode_name(name))
        body.extend(struct.pack('!HHIH', kind, cls, rttl, len(rdata)))
        body.extend(rdata)
    return header + bytes(body)


class CarPlayCtrlAdvertiser:
    """Fixed-port /ctrl-int/1/connect listener + _carplay-ctrl._tcp mDNS announcer."""

    def __init__(self, bt_address, ipv4_address=None, on_invite=None, instance_name='sender',
                 ipv6_address=None, interface=None):
        self.bt_address = str(bt_address or '00:00:00:00:00:00').upper()
        self.ipv4_address = ipv4_address
        self.ipv6_address = ipv6_address
        self.interface = interface
        self.on_invite = on_invite
        self.instance_name = instance_name
        self.invited_peers = []
        self.stop = threading.Event()
        self.server = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        try:
            self.server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.server.bind(('::', 0))
        except OSError:
            self.server.close()
            self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.server.bind(('0.0.0.0', 0))
        self.server.listen(4)
        self.server.settimeout(0.5)
        self.port = self.server.getsockname()[1]
        self.mdns_sock = None
        self.mdns_sock6 = None
        self.accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self.announce_thread = None

    def start(self):
        self.accept_thread.start()
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            if self.ipv4_address:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                                socket.inet_aton(self.ipv4_address))
            self.mdns_sock = sock
        except OSError:
            if self.mdns_sock is not None:
                self.mdns_sock.close()
                self.mdns_sock = None
        if self.ipv6_address:
            try:
                sock6 = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
                sock6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
                if self.interface:
                    sock6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF,
                                     struct.pack('@I', socket.if_nametoindex(self.interface)))
                self.mdns_sock6 = sock6
            except OSError:
                if self.mdns_sock6 is not None:
                    self.mdns_sock6.close()
                    self.mdns_sock6 = None
        if self.mdns_sock is not None or self.mdns_sock6 is not None:
            self.announce_thread = threading.Thread(target=self._announce_loop, daemon=True)
            self.announce_thread.start()

    def _announce_loop(self):
        packet = build_ctrl_announcement(
            self.bt_address, self.port, self.ipv4_address,
            instance_name=self.instance_name, ipv6_address=self.ipv6_address)
        while not self.stop.is_set():
            if self.mdns_sock is not None:
                try:
                    self.mdns_sock.sendto(packet, MDNS_ADDR)
                except OSError:
                    self.mdns_sock.close()
                    self.mdns_sock = None
            if self.mdns_sock6 is not None:
                try:
                    scope = socket.if_nametoindex(self.interface) if self.interface else 0
                    self.mdns_sock6.sendto(packet, ('ff02::fb', 5353, 0, scope))
                except OSError:
                    self.mdns_sock6.close()
                    self.mdns_sock6 = None
            if self.mdns_sock is None and self.mdns_sock6 is None:
                return
            if self.stop.wait(2.0):
                return

    def _accept_loop(self):
        while not self.stop.is_set():
            try:
                conn, peer = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                conn.settimeout(2.0)
                request = conn.recv(2048)
                peer_ip = peer[0]
                if peer_ip.startswith('::ffff:'):
                    peer_ip = peer_ip[7:]
                if b'/ctrl-int/1/connect' in request:
                    conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
                    if peer_ip not in self.invited_peers:
                        self.invited_peers.append(peer_ip)
                    if self.on_invite:
                        self.on_invite(peer_ip)
                else:
                    conn.sendall(b'HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
            except OSError:
                pass
            finally:
                conn.close()

    def close(self):
        self.stop.set()
        try:
            self.server.close()
        except OSError:
            pass
        if self.mdns_sock is not None:
            try:
                self.mdns_sock.close()
            except OSError:
                pass
        if self.mdns_sock6 is not None:
            try:
                self.mdns_sock6.close()
            except OSError:
                pass
        if self.accept_thread.is_alive():
            self.accept_thread.join(1)
        if self.announce_thread and self.announce_thread.is_alive():
            self.announce_thread.join(1)
