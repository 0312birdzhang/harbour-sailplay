"""Wi-Fi DSCP / QoS socket tagging aligned with HyperCar traffic_qos.rs.

DSCP values (shifted left by 2 bits for IP_TOS / IPV6_TCLASS):
- CS4 (DSCP 32 -> TOS 0x80): main media RTP/RTCP
- CS6 (DSCP 48 -> TOS 0xC0): telephony, navigation, voice, RTCP timing (0xD2/0xD3)
"""
import socket

DSCP_CS4_TOS = 32 << 2  # 0x80
DSCP_CS6_TOS = 48 << 2  # 0xC0


def apply_dscp(sock, tos_value):
    """Best-effort DSCP tagging on an IPv4 or IPv6 socket. Returns applied value or None."""
    if sock is None:
        return None
    try:
        family = sock.family
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_TCLASS, int(tos_value))
            return sock.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_TCLASS)
        if family == socket.AF_INET:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, int(tos_value))
            return sock.getsockopt(socket.IPPROTO_IP, socket.IP_TOS)
    except OSError:
        return None
    return None
