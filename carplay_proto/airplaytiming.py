"""Peer-restricted RTCP timing responder for AirPlay session bootstrap."""
import socket
import struct
import threading
import time
from .qos import DSCP_CS6_TOS, apply_dscp


NTP_EPOCH_OFFSET = 2208988800


def ntp_epoch_offset():
    """Seconds between time.monotonic_ns()=0 and the NTP 1900 epoch."""
    return int(time.time()) + NTP_EPOCH_OFFSET - (time.monotonic_ns() // 1000000000)


def ntp_timestamp(nanos, epoch_offset_secs=0):
    seconds, fraction = divmod(nanos, 1000000000)
    return (((seconds + epoch_offset_secs) & 0xffffffff) << 32) | ((fraction << 32) // 1000000000)


def timing_response(request, received_ns, sent_ns, epoch_offset_secs=0):
    if len(request) == 32 and (request[0] & 0xc0) == 0x80 and request[1] == 0xd2:
        return (b'\x80\xd3\x00\x07' + request[4:8] + request[24:32] +
                struct.pack('>QQ',
                            ntp_timestamp(received_ns, epoch_offset_secs),
                            ntp_timestamp(sent_ns, epoch_offset_secs)))
    if len(request) == 48 and (request[0] & 0x07) == 3 and ((request[0] >> 3) & 0x07) in (3, 4):
        received_ntp = ntp_timestamp(received_ns, epoch_offset_secs)
        sent_ntp = ntp_timestamp(sent_ns, epoch_offset_secs)
        header = struct.pack('>BBBBII4s',
                             (request[0] & 0x38) | 0x04,
                             1,
                             request[2],
                             0xe3,
                             0,
                             0,
                             b'XNU1')
        return (header +
                struct.pack('>Q', received_ntp) +
                request[40:48] +
                struct.pack('>QQ', received_ntp, sent_ntp))
    return None


class TimingServer:
    def __init__(self, tcp_socket):
        self.peer = tcp_socket.getpeername()[0]
        local = list(tcp_socket.getsockname())
        local[1] = 0
        self.sock = socket.socket(tcp_socket.family, socket.SOCK_DGRAM)
        self.sock.bind(tuple(local))
        self.sock.settimeout(0.2)
        apply_dscp(self.sock, DSCP_CS6_TOS)
        self.port = self.sock.getsockname()[1]
        self.epoch_offset_secs = ntp_epoch_offset()
        self.stop = threading.Event()
        self.requests = self.responses = self.rejected = 0
        self.max_service_us = 0.0
        self.last_response_at = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:
                request, peer = self.sock.recvfrom(256)
                received = time.monotonic_ns()
                self.requests += 1
                if peer[0] == self.peer:
                    sent = time.monotonic_ns()
                    response = timing_response(request, received, sent, self.epoch_offset_secs)
                    if response is not None:
                        self.sock.sendto(response,peer)
                        self.responses += 1
                        service_us = max(0.0, (sent - received) / 1000.0)
                        if service_us > self.max_service_us:
                            self.max_service_us = service_us
                        self.last_response_at = time.monotonic()
                        if self.responses == 1:
                            print('AirPlay timing first response peer={} localPort={} bytes={} clock=ntp1900'.format(
                                peer[0],self.port,len(response)),flush=True)
                        continue
                self.rejected += 1
            except socket.timeout:
                pass
            except OSError:
                return

    def close(self):
        self.stop.set()
        self.thread.join(0.5)
        self.sock.close()
        print('AirPlay timing stopped requests={} responses={} rejected={} maxServiceUs={:.1f}'.format(
            self.requests,self.responses,self.rejected,self.max_service_us),flush=True)
