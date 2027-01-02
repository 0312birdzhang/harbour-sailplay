#!/usr/bin/env python3
"""Temporary BlueZ phone-role RFCOMM/iAP2 probe, not a CarPlay sender yet.

Requires Sailfish python3-dbus and python3-gobject. Pair using system UI first.
No Wi-Fi changes, pairing-agent replacement or persistent adapter changes.
"""
import argparse
import hashlib
import logging
import os
import signal
import socket
import sys
import threading
import time
import uuid
import struct
import json
import subprocess
import fcntl

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carplay_proto.bluezadapter import (select_adapter, adapter_name, select_head_unit,
                                        previous_head_unit, remember_head_unit, authenticated_head_unit)
from carplay_proto.projectionpower import with_connection_power, ProfileConnectionPower
from carplay_proto.runtime_logging import RepeatGate, socket_endpoint
from carplay_proto.iap2link import (ACK, DETECT, EAK, RST, SYN, Decoder,
                                   Packet, encode, parse_synchronization,
                                   synchronization)
from carplay_proto.identification import (IdentificationState,
                                          MSG_CANCEL_IDENTIFICATION,
                                          MSG_IDENTIFICATION_REJECTED,
                                          MSG_IDENTIFICATION_UPDATE)
from carplay_proto.wire import Frame, Framer, encode_param, parse_params
from carplay_proto.accessoryauth import PinnedAccessory, paired_accessory
from carplay_proto.wireless import (parse_wifi_configuration, offers_wireless_carplay, WifiRequestWatch,
                                    peer_supports_wifi_configuration_request,
                                    request_wifi_configuration,
                                    parse_start_session, StartSession)
from carplay_proto.navigation import NavigationSubscription, START as NAV_START, STOP as NAV_STOP
from carplay_proto.navigationproviders import ProviderNavigationFeed
from carplay_proto.navigationsender import NavigationSender
from carplay_proto.nowplaying import (NowPlayingFeed, NowPlayingSender, NowPlayingSubscription,
                                      START as NP_START, STOP as NP_STOP)
from carplay_proto.session import clear_carplay_fallback, mark_carplay_fallback

PHONE_UUID = '00000000-deca-fade-deca-deafdecacafe'
ACCESSORY_UUID = '00000000-deca-fade-deca-deafdecacaff'
IAP_V2_UUID = '02030302-1d19-415f-86f2-22a2106a0a77'
PROFILE_PATH = '/org/sailplay/wireless_phone'
CARPLAY_REJECTION_FALLBACK_THRESHOLD = 2


def text_value(payload):
    return payload.split(b'\x00', 1)[0].decode('utf-8', 'replace')


def payload_hex(payload, limit=512):
    suffix = '...' if len(payload) > limit else ''
    return payload[:limit].hex() + suffix


def parse_ea_protocols(frame):
    protocols = []
    for parameter in frame.parameters():
        if parameter.id != 10:
            continue
        try:
            nested = {item.id: item.payload for item in parse_params(parameter.payload)}
        except ValueError:
            logging.warning('invalid EA protocol group=%d payload=%s',
                            parameter.id, payload_hex(parameter.payload))
            continue
        identifier = nested.get(0, b'')[:1]
        if not identifier:
            continue
        name = text_value(nested.get(1, b''))
        protocols.append((identifier[0], name))
        logging.info('EA protocol id=%d name=%r', identifier[0], name)
    return protocols


def parse_component_ids(frame):
    identifiers = []
    for parameter in frame.parameters():
        if parameter.id != 0:
            continue
        if len(parameter.payload) != 2:
            logging.warning('invalid Bluetooth component identifier payload=%s',
                            payload_hex(parameter.payload))
            continue
        identifiers.append(struct.unpack('>H', parameter.payload)[0])
    return identifiers


def service_record(channel):
    if not 1 <= channel <= 30:
        raise ValueError('invalid RFCOMM channel')
    return '''<?xml version="1.0"?>
<record>
 <attribute id="0x0001"><sequence><uuid value="%s"/><uuid value="%s"/></sequence></attribute>
 <attribute id="0x0004"><sequence>
  <sequence><uuid value="0x0100"/></sequence>
  <sequence><uuid value="0x0003"/><uint8 value="%d"/></sequence>
 </sequence></attribute>
 <attribute id="0x0005"><sequence><uuid value="0x1002"/></sequence></attribute>
 <attribute id="0x0009"><sequence><sequence>
  <uuid value="0x1101"/><uint16 value="0x0102"/>
 </sequence></sequence></attribute>
 <attribute id="0x0100"><text value="Wireless iAP v2"/></attribute>
</record>''' % (PHONE_UUID, IAP_V2_UUID, channel)


# StartHID, AccessoryHIDReport and StopHID, sent by the accessory.
HID_MESSAGES = {0x6800: 'start', 0x6802: 'report', 0x6803: 'stop'}


def parse_hid_message(frame):
    """Return (kind, component, data): the descriptor of a start, the report of a report."""
    kind = HID_MESSAGES[frame.message_id]
    values = {parameter.id: parameter.payload for parameter in frame.parameters()}
    if len(values.get(0, b'')) != 2:
        raise ValueError('missing HID component identifier')
    data = values.get({'start': 4, 'report': 1}.get(kind), b'')
    if kind != 'stop' and not 0 < len(data) <= 4096:
        raise ValueError('missing or oversized HID ' + ('descriptor' if kind == 'start' else 'report'))
    return kind, struct.unpack('>H', values[0])[0], bytes(data)


class UnsupportedAccessory(Exception):
    """The identified iAP2 accessory is not a wireless CarPlay head unit."""


def retire_worker(worker):
    """A new BlueZ channel supersedes the previous channel for that device."""
    if worker is None:
        return
    stop, thread, sock = worker
    stop.set()
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    thread.join(1)
    if thread.is_alive():
        logging.warning('old RFCOMM worker still unwinding; socket has been shut down')


def media_active(path='/run/sailplay-media.lock'):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True
    finally:
        os.close(fd)


HANDOVER_HEARTBEAT = '/tmp/sailplay-handover-heartbeat'


def media_established(path='/run/sailplay-media.lock'):
    """True once the worker holding the media lease has streamed a frame."""
    from carplay_proto.session import current_owner
    try:
        return media_active(path) and bool(current_owner(path).get('streaming'))
    except (OSError, ValueError):
        return False


def touch_handover_heartbeat():
    """Keep the independent restore worker from reviving the old network."""
    import stat
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
    try:
        descriptor = os.open(HANDOVER_HEARTBEAT, flags, 0o600)
    except OSError:
        return
    try:
        st = os.fstat(descriptor)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
            return
        os.utime(descriptor, None)
    finally:
        os.close(descriptor)


def probe(sock, stop, duration, certificate_out=None, accessory_key=None,
          announce_wireless=False, local_address=None, session_out=None, wifi_handover=False,sustained=False,
          local_name='SailfishOS', paired_pin_path=None, on_authenticated=None,
          transport='bluetooth', connection_role='unknown', bluetooth_device=None,
          on_unsupported=None, on_hid=None, on_rejected=None):
    started = time.monotonic()
    phase = 'detection'
    received_bytes = 0
    exit_reason = 'duration'
    # Filled from the accessory's iAP2 IdentificationInformation message.
    # Keep this separate from the Bluetooth alias: it is the name reported by
    # the CarPlay head unit itself and is useful when several vehicles are
    # paired.  A missing or malformed identity must not prevent projection.
    head_unit_identity = {'name': None, 'model': None, 'manufacturer': None}
    head_unit_identity_received = False
    logging.info('iAP2 connection start transport=%s role=%s local=%s peer=%s durationSeconds=%s',
                 transport, connection_role, socket_endpoint(sock,'getsockname'), socket_endpoint(sock,'getpeername'), duration)
    handover_started = False
    handover_command = None
    def retry_handover():
        command = list(handover_command)
        command[1] = '--unit=sailplay-handover-{}-{}'.format(os.getpid(), time.monotonic_ns())
        logging.info('Authenticated Bluetooth remains connected; retrying retired Wi-Fi/AirPlay handover')
        try:
            subprocess.run(command, check=True, timeout=10)
        except (subprocess.SubprocessError, OSError):
            logging.exception('Wi-Fi/AirPlay handover retry launch failed')
    from carplay_proto.wifiretry import HandoverRetry
    handover_retry = HandoverRetry(media_active, retry_handover, established=media_established)

    def write_session(start):
        import tempfile
        from carplay_proto.display import RUNTIME_DIR, ensure_runtime_dir
        parent = os.path.dirname(os.path.abspath(session_out))
        if parent == RUNTIME_DIR:
            ensure_runtime_dir(RUNTIME_DIR)
        descriptor, temp_path = tempfile.mkstemp(prefix='.sailplay-session-', dir=parent)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, 'w') as output:
                session_data = start.as_dict()
                session_data['device_name'] = local_name
                session_data['bluetooth_address'] = local_address
                session_data['head_unit'] = dict(head_unit_identity)
                if bluetooth_device:
                    session_data['bluetooth_device'] = bluetooth_device
                json.dump(session_data, output)
                output.flush()
            os.replace(temp_path, session_out)
        except BaseException:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            raise

    def start_handover(trigger):
        nonlocal handover_started, handover_command
        if not wifi_handover or handover_started:
            return
        handover_command=['systemd-run', '--unit=sailplay-handover-{}-{}'.format(os.getpid(),time.monotonic_ns()),
            sys.executable, os.path.join(os.path.dirname(__file__), 'wifi-session-probe.py'),
            '--connect', '--direct-passphrase',
            '--restore-after', '90']
        if sustained:
            handover_command.append('--sustained')
        subprocess.run(handover_command,check=True)
        handover_started = True
        touch_handover_heartbeat()
        handover_retry.arm()
        logging.info('%s triggered independent Wi-Fi/AirPlay handover unit=%s elapsedMs=%.1f',
                     trigger, handover_command[1], (time.monotonic() - started) * 1000)

    decoder, csm = Decoder(), Framer()
    deadline = time.monotonic() + duration if duration else float('inf')
    sync_at = 0
    peer_syn = False
    local_syn_acked = False
    last_rx = None
    session = None
    negotiated = False
    outgoing = []
    pending = None
    sequence = 0
    syn_seq = None
    last_syn_key = None
    retry_at = 0
    retries = 0
    ack_timeout_s = 1.0
    max_retransmissions = 5
    pending_ack_recoveries = 0
    identification_state = IdentificationState(transport=transport)
    detection_deadline = time.monotonic() + 15
    authenticator = None
    authenticated = False
    peer_received_messages = set()
    peer_sent_messages = set()
    wifi_request = WifiRequestWatch()
    wifi_config = None
    navigation = NavigationSubscription()
    navigation_feed = ProviderNavigationFeed()
    navigation_check_at = 0
    navigation_status = None
    navigation_sender = NavigationSender()
    navigation_batch = []
    snapshot = None
    now_playing = NowPlayingSubscription()
    now_playing_feed = NowPlayingFeed()
    now_playing_sender = NowPlayingSender()
    now_playing_snapshot = None
    sock.settimeout(0.2)
    try:
        authenticator = PinnedAccessory(accessory_key) if (accessory_key and os.path.exists(accessory_key)) else None
        while not stop.is_set() and time.monotonic() < deadline:
            handover_retry.poll()
            if handover_started:
                touch_handover_heartbeat()
            now = time.monotonic()
            if authenticated and now >= navigation_check_at:
                navigation_check_at = now + 1
                snapshot = navigation_feed.poll()
                nav = snapshot['navigation'] if snapshot else {}
                status = (navigation_feed.reason, nav.get('state'), nav.get('maneuver'), navigation.component)
                if status != navigation_status:
                    navigation_status = status
                    logging.info('navigation feed=%s state=%s maneuver=%s component=%s', *status)
            if wifi_request.overdue():
                logging.warning('head unit left the Wi-Fi configuration request (0x5702) unanswered for %d s; '
                                'it is not offering wireless CarPlay on this link', wifi_request.patience)
            if not negotiated and now >= detection_deadline:
                raise ValueError('iAP2 handshake timeout; release RFCOMM for retry')
            if sync_at and not local_syn_acked and now >= sync_at:
                sock.sendall(encode(Packet(SYN | ACK, syn_seq, last_rx, 0, sync_payload)))
                sync_at = now + 1
            if authenticated and now_playing.subscribed:
                now_playing_snapshot = now_playing_feed.update(now)
            if authenticated and pending is None and not outgoing:
                if not navigation_batch:
                    outgoing.extend(now_playing_sender.frames(now_playing_snapshot, now_playing, peer_received_messages))
                    navigation_batch = navigation_sender.frames(snapshot, navigation, peer_received_messages)
                if navigation_batch and not outgoing:
                    outgoing.append(navigation_batch.pop(0))
            if negotiated and pending is None and outgoing:
                sequence = (sequence + 1) & 255
                frame = outgoing.pop(0)
                logging.info('CSM tx message=0x%04x body_bytes=%d', frame.message_id, len(frame.body))
                if frame.message_id == 0x5702:
                    wifi_request.requested()
                pending = Packet(ACK, sequence, last_rx, session, frame.encoded())
                retries = 0
                retry_at = 0
            if pending is not None and now >= retry_at:
                if retries >= max_retransmissions:
                    raise ValueError('control packet acknowledgement timeout')
                sock.sendall(encode(pending._replace(acknowledgement=last_rx)))
                retries += 1
                retry_at = now + ack_timeout_s
            try:
                raw = sock.recv(4096)
            except socket.timeout:
                continue
            if not raw:
                exit_reason = 'peer EOF'
                break
            received_bytes += len(raw)
            for packet in decoder.feed(raw):
                if transport == 'airplay':
                    if packet == DETECT:
                        logging.info('link rx DETECT')
                    else:
                        logging.info('link rx control=0x%02x seq=%d ack=%d session=%s bytes=%d',
                                     packet.control, packet.sequence, packet.acknowledgement,
                                     packet.session, len(packet.payload or b''))
                if packet == DETECT:
                    if not sync_at:
                        logging.info('peer iAP2 detection confirmed')
                        # Phone is the iAP2 host: echo DETECT and wait for accessory SYN.
                        sock.sendall(DETECT)
                    elif transport == 'airplay':
                        # The head unit dropped this link and is starting over;
                        # end it so the tunnel answers the next DETECT afresh.
                        raise ValueError('peer restarted the iAP2 link (DETECT after sync)')
                    continue
                if packet.control & RST:
                    raise ValueError('peer reset link')
                if packet.control & SYN:
                    if packet.control & ACK:
                        if sync_at and packet.acknowledgement == syn_seq:
                            local_syn_acked = True
                    else:
                        phase = 'synchronization'
                        limits, sessions = parse_synchronization(packet.payload or b'')
                        logging.info('peer SYN limits=%s sessions=%s', limits, sessions)
                        controls = [s[0] for s in sessions if s[1] == 0 and s[2] in (1, 2)]
                        if not controls:
                            raise ValueError('peer has no compatible control session')
                        session = controls[0]
                        ack_timeout_s = max(0.5, min(5.0, limits[3] / 1000.0)) if limits[3] else 2.0
                        max_retransmissions = max(3, min(10, limits[5] or 5))
                        peer_syn = True
                        last_rx = packet.sequence
                        sync_payload = packet.payload
                        syn_key = (packet.sequence, packet.payload)
                        if syn_seq is None:
                            syn_seq = 0
                            sequence = 0
                        elif syn_key != last_syn_key:
                            syn_seq = (sequence + 1) & 255
                            sequence = syn_seq
                            local_syn_acked = False
                        last_syn_key = syn_key
                        sock.sendall(encode(Packet(SYN | ACK, syn_seq, last_rx, 0, sync_payload)))
                        sync_at = time.monotonic() + ack_timeout_s
                if sync_at and not local_syn_acked and packet.control == ACK and packet.acknowledgement != syn_seq:
                    if pending_ack_recoveries < 1:
                        pending_ack_recoveries += 1
                        logging.warning('iAP2 out-of-window ACK during initial handshake (ack=%d expected=%d); '
                                        'sending zero-seq RST and waiting for fresh SYN',
                                        packet.acknowledgement, syn_seq)
                        sock.sendall(encode(Packet(RST, 0, 0, 0, None)))
                        peer_syn = False
                        sync_at = 0
                        last_rx = None
                        syn_seq = None
                        last_syn_key = None
                        continue
                if sync_at and packet.control & ACK and packet.acknowledgement == syn_seq:
                    local_syn_acked = True
                if pending is not None and packet.control & ACK and packet.acknowledgement == pending.sequence:
                    pending = None
                if peer_syn and local_syn_acked and not negotiated:
                    negotiated = True
                    phase = 'identification'
                    start_frame = identification_state.start()
                    if start_frame is not None:
                        outgoing.append(start_frame)
                    logging.info('iAP2 link negotiated; requesting accessory identification elapsedMs=%.1f '
                                 'ackTimeoutMs=%.0f maxRetransmit=%d',
                                 (time.monotonic() - started) * 1000,
                                 ack_timeout_s * 1000, max_retransmissions)
                if packet.control & EAK:
                    logging.warning('peer extended ACK; probe has no queued control packets')
                if packet.control & ~(ACK) == 0 and packet.payload is not None:
                    if not negotiated:
                        raise ValueError('data before synchronization completed')
                    if packet.sequence == ((last_rx + 1) & 255):
                        last_rx = packet.sequence
                        if packet.session == session:
                            for frame in csm.offer(packet.payload):
                                # Never log Wi-Fi credentials or authentication bodies.
                                logging.info('CSM rx message=0x%04x body_bytes=%d',
                                             frame.message_id, len(frame.body))
                                if transport == 'airplay' and frame.message_id not in (
                                        0xaa01, 0xaa03, 0x5703, 0x4301):
                                    # Bodies identify what the head unit expects
                                    # next; credentials and auth are never logged.
                                    logging.info('CSM rx body=%s', payload_hex(frame.body, 4096))
                                if frame.message_id == 0x1d01:
                                    accepted, response_frame, id_summary = identification_state.process_info(
                                        frame, strict=False)
                                    head_unit_identity_received = True
                                    if not accepted:
                                        logging.warning('head-unit identification rejected reasons=%s; '
                                                        'requesting resubmission on same link',
                                                        id_summary['local_rejection_reasons'])
                                        if response_frame is not None:
                                            outgoing.append(response_frame)
                                        continue
                                    peer_sent_messages = set(identification_state.sent_messages)
                                    peer_received_messages = set(identification_state.received_messages)
                                    if peer_sent_messages:
                                        logging.info('accessory sent message IDs=%s',
                                                     ','.join('0x%04x' % value for value in sorted(peer_sent_messages)))
                                    if peer_received_messages:
                                        logging.info('accessory received message IDs=%s',
                                                     ','.join('0x%04x' % value for value in sorted(peer_received_messages)))
                                    head_unit_identity.update({
                                        'name': id_summary['name'] or None,
                                        'model': id_summary['model'] or None,
                                        'manufacturer': id_summary['manufacturer'] or None,
                                    })
                                    logging.info('head-unit identity name=%r model=%r manufacturer=%r '
                                                 'required_ok=%d/12 components=%s power=%s max_ma=%s',
                                                 head_unit_identity['name'] or '<unknown>',
                                                 head_unit_identity['model'] or '<unknown>',
                                                 head_unit_identity['manufacturer'] or '<unknown>',
                                                 id_summary['required_success_count'],
                                                 id_summary['transport_components'],
                                                 id_summary['power_source_type'],
                                                 id_summary['max_current_ma'])
                                    if not all(head_unit_identity.values()):
                                        logging.warning('head-unit identity incomplete; missing=%s',
                                                        ','.join(key for key, value in head_unit_identity.items()
                                                                if not value))
                                    logging.info('identification parameter ids=%s',
                                                 identification_state.present_ids)
                                    if identification_state.present_ids:
                                        try:
                                            parse_ea_protocols(frame)
                                        except ValueError:
                                            pass
                                    if transport == 'bluetooth' and not offers_wireless_carplay(
                                            peer_sent_messages, peer_received_messages):
                                        raise UnsupportedAccessory()
                                    outgoing.extend([Frame(0x1d02, b''), Frame(0xaa00, b'')])
                                elif frame.message_id == MSG_CANCEL_IDENTIFICATION:
                                    identification_state.cancel()
                                    logging.info('iAP2 identification cancelled by peer (0x1D05)')
                                elif frame.message_id == MSG_IDENTIFICATION_UPDATE:
                                    try:
                                        updated = identification_state.process_update(frame)
                                        head_unit_identity.update({
                                            'name': identification_state.fields.get('name') or head_unit_identity['name'],
                                            'model': identification_state.fields.get('model') or head_unit_identity['model'],
                                            'manufacturer': identification_state.fields.get('manufacturer') or head_unit_identity['manufacturer'],
                                        })
                                        logging.info('iAP2 identification updated (0x1D06) fields=%s', updated)
                                    except ValueError as error:
                                        logging.warning('ignoring malformed 0x1D06 IdentificationUpdate: %s', error)
                                elif frame.message_id == 0xaa01:
                                    phase = 'authentication'
                                    parameters = frame.parameters()
                                    certificates = [p.payload for p in parameters if p.id == 0]
                                    if len(certificates) != 1 or not certificates[0]:
                                        raise ValueError('invalid accessory certificate message')
                                    certificate = certificates[0]
                                    logging.info('accessory certificate sha256=%s bytes=%d',
                                                 hashlib.sha256(certificate).hexdigest(), len(certificate))
                                    if certificate_out:
                                        descriptor = os.open(certificate_out, os.O_WRONLY | os.O_CREAT |
                                                             os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                                        with os.fdopen(descriptor, 'wb') as output:
                                            output.write(certificate)
                                    if paired_pin_path:
                                        authenticator = paired_accessory(certificate, paired_pin_path, authenticator)
                                    if authenticator:
                                        logging.info('accessory authentication algorithm=%s key_bits=%d public_key_bytes=%d challenge_bytes=%d',
                                                     authenticator.algorithm, authenticator.key_info['key_bits'],
                                                     len(authenticator.public_key), authenticator.key_info['challenge_bytes'])
                                        challenge = authenticator.begin(certificate)
                                        outgoing.append(Frame(0xaa02, encode_param(0, challenge)))
                                        logging.info('accessory certificate selected; random challenge queued')
                                    else:
                                        logging.info('accessory certificate received; challenge verification disabled')
                                elif frame.message_id == 0xaa03:
                                    if not authenticator or authenticated:
                                        raise ValueError('unexpected authentication response')
                                    signatures = [p.payload for p in frame.parameters() if p.id == 0]
                                    if len(signatures) != 1:
                                        raise ValueError('invalid authentication response')
                                    logging.info('accessory challenge response algorithm=%s signature_bytes=%d',
                                                 authenticator.algorithm, len(signatures[0]))
                                    authenticator.verify(signatures[0])
                                    authenticated = True
                                    phase = 'authenticated'
                                    logging.info('iAP2 accessory authenticated elapsedMs=%.1f',
                                                 (time.monotonic() - started) * 1000)
                                    if on_authenticated:
                                        on_authenticated()
                                    outgoing.append(Frame(0xaa05, b''))
                                    if transport != 'airplay':
                                        # EA sessions require a matching accessory application.
                                        if peer_supports_wifi_configuration_request(peer_received_messages, peer_sent_messages):
                                            outgoing.append(request_wifi_configuration())
                                            logging.info('pinned accessory challenge signature VERIFIED; '
                                                         'Wi-Fi configuration request queued after authentication')
                                        else:
                                            logging.info('pinned accessory challenge signature VERIFIED; '
                                                         'waiting for notification-driven Wi-Fi handover '
                                                         '(peer does not advertise 0x5702)')
                                    if announce_wireless:
                                        if not local_address:
                                            raise ValueError('missing local Bluetooth transport identity')
                                        device_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, 'org.sailplay:' + local_address)).upper()
                                        outgoing.extend([
                                            Frame(0x4e0c, encode_param(0, device_id.encode('ascii') + b'\x00')),
                                            Frame(0x4e0a, encode_param(0, device_language().encode('ascii') + b'\x00')),
                                            device_time_frame(),
                                            Frame(0x4e09, encode_param(0, local_name.encode('utf-8') + b'\x00')),
                                            Frame(0x4e0e, encode_param(0, local_address.encode('ascii') + b'\x00')),
                                            Frame(0x4e0d, encode_param(0, b'\x01')),
                                        ])
                                        if 0x4300 in peer_received_messages:
                                            # Existing xcertplay receiver's grouped availability layout.
                                            wired = encode_param(0, b'\x00')
                                            wireless = (encode_param(0, b'\x01') +
                                                        encode_param(1, local_address.encode('ascii') + b'\x00'))
                                            outgoing.append(Frame(0x4300, encode_param(0, wired) +
                                                                   encode_param(1, wireless)))
                                            logging.info('HU advertises 4300; diagnostic grouped CarPlayAvailability queued')
                                        logging.info('DIAGNOSTIC wireless capability notification queued; no media sender yet')
                                    if transport == 'airplay':
                                        # Wi-Fi is already up; only the link and
                                        # authentication are needed here.
                                        logging.info('iAP2 over AirPlay: accessory authenticated')
                                        for frame in device_notifications(local_name, local_address,
                                                                          peer_received_messages, peer_sent_messages):
                                            outgoing.append(frame)
                                            logging.info('device notification queued message=0x%04x',
                                                         frame.message_id)
                                        # A CarPlay accessory's wireless control sequence
                                        # expects the device to request the Wi-Fi
                                        # configuration on this link too (it lists 0x5702
                                        # as received and answers with 0x5703).
                                        if peer_supports_wifi_configuration_request(peer_received_messages, peer_sent_messages):
                                            outgoing.append(request_wifi_configuration())
                                            logging.info('Wi-Fi configuration requested over AirPlay link')
                                elif frame.message_id in (NAV_START, NAV_STOP):
                                    if not authenticated:
                                        logging.warning('ignoring navigation subscription before authentication')
                                        continue
                                    try:
                                        if not navigation.offer(frame):
                                            continue
                                    except ValueError as error:
                                        logging.warning('invalid navigation subscription: %s', error)
                                        continue
                                    navigation_batch = []
                                    navigation_sender.reset()
                                    navigation_check_at = 0
                                    logging.info('navigation subscription message=0x%04x component=%s options=%s', frame.message_id,
                                                 navigation.component, sorted(navigation.options))
                                elif authenticated and frame.message_id in (NP_START, NP_STOP):
                                    now_playing.handle(frame)
                                    now_playing_sender.reset()
                                    now_playing_feed.reset()
                                    now_playing_snapshot = None
                                    if frame.message_id == NP_START:
                                        reply = initial_update(frame, peer_received_messages)
                                        if reply is not None:
                                            outgoing.append(reply)
                                    logging.info('NowPlaying subscription message=0x%04x subscribed=%s',
                                                 frame.message_id, now_playing.subscribed)
                                elif authenticated and frame.message_id in INITIAL_UPDATES:
                                    reply = initial_update(frame, peer_received_messages)
                                    if reply is not None:
                                        outgoing.append(reply)
                                        logging.info('initial update queued message=0x%04x for request=0x%04x body=%s',
                                                     reply.message_id, frame.message_id, payload_hex(reply.body))
                                    else:
                                        logging.info('no initial update for request=0x%04x', frame.message_id)
                                elif frame.message_id in HID_MESSAGES:
                                    # StartHID carries the report descriptor of an
                                    # iAP2 HID component (steering-wheel media keys);
                                    # AccessoryHIDReport carries its key state.
                                    if not authenticated:
                                        logging.warning('ignoring HID message before authentication')
                                        continue
                                    try:
                                        kind, component, data = parse_hid_message(frame)
                                    except ValueError as error:
                                        logging.warning('invalid HID message=0x%04x: %s', frame.message_id, error)
                                        continue
                                    if on_hid:
                                        try:
                                            on_hid(kind, component, data)
                                        except Exception as error:
                                            logging.warning('HID %s component=%d not handled: %s',
                                                            kind, component, type(error).__name__)
                                elif frame.message_id == 0x4e01:
                                    logging.info('Bluetooth component information body=%s', payload_hex(frame.body))
                                elif frame.message_id == 0x4e03:
                                    component_ids = parse_component_ids(frame)
                                    logging.info('Bluetooth connection updates requested components=%s body=%s',
                                                 component_ids, payload_hex(frame.body))
                                    for component_id in component_ids:
                                        profiles = encode_param(7, b'')
                                        outgoing.append(Frame(0x4e04,
                                                              encode_param(0, struct.pack('>H', component_id)) +
                                                              encode_param(1, profiles)))
                                        logging.info('Bluetooth connection update queued component=%d profiles=iAP2Link',
                                                     component_id)
                                elif frame.message_id == 0x4e05:
                                    logging.info('Bluetooth connection updates stopped body=%s', payload_hex(frame.body))
                                elif frame.message_id == 0xea02:
                                    bundle = ''
                                    for parameter in frame.parameters():
                                        if parameter.id == 0:
                                            bundle = text_value(parameter.payload)
                                    logging.info('accessory app launch requested bundle=%r body=%s',
                                                 bundle, payload_hex(frame.body))
                                elif frame.message_id == 0xea03:
                                    logging.info('EA session status body=%s', payload_hex(frame.body))
                                elif frame.message_id == 0x5703:
                                    if not authenticated:
                                        raise ValueError('Wi-Fi credentials arrived before authentication')
                                    config = parse_wifi_configuration(frame)
                                    wifi_request.answered()
                                    wifi_config = config
                                    logging.info('accessory Wi-Fi configuration received: %r', config)
                                    # Some head units (Honda) never send
                                    # CarPlayStartSession over Bluetooth; they
                                    # expect the phone to join their access point
                                    # and find AirPlay on the default port.
                                    if session_out:
                                        write_session(StartSession(config, [], 7000, {}))
                                        start_handover('Wi-Fi configuration')
                                elif frame.message_id == 0x4301:
                                    if not authenticated:
                                        raise ValueError('StartSession before authentication')
                                    start = parse_start_session(frame, wifi_config)
                                    wifi_request.answered()
                                    logging.info('parsed CarPlay StartSession: %r', start)
                                    if session_out:
                                        write_session(start)
                                        start_handover('StartSession')
                    elif packet.sequence != last_rx:
                        # A stale window means this RFCOMM link is poisoned;
                        # exit and let the advertiser relaunch a clean probe.
                        raise ValueError('out-of-order packet; restarting probe')
                    # An ACK-only packet carries our last sent sequence number;
                    # head units ignore one numbered 0 and keep retransmitting.
                    sock.sendall(encode(Packet(ACK, sequence, last_rx, 0, None)))
        logging.info('probe ended; checksum errors=%d', decoder.errors)
    except UnsupportedAccessory:
        exit_reason = 'unsupported accessory'
        logging.info('accessory declares no CarPlay messages; not a head unit, ignoring device=%s '
                     'until it reconnects', bluetooth_device)
        if on_unsupported:
            on_unsupported()
    except (OSError, ValueError) as error:
        exit_reason = 'failure'
        logging.exception('probe failed transport=%s role=%s phase=%s elapsedMs=%.1f receivedBytes=%d',
                          transport, connection_role, phase, (time.monotonic() - started) * 1000, received_bytes)
        if (transport == 'bluetooth' and received_bytes == 0
                and isinstance(error, ConnectionResetError) and on_rejected):
            on_rejected()
    finally:
        now_playing_feed.close()
        if not head_unit_identity_received:
            logging.warning('head-unit identity unavailable: accessory did not provide IdentificationInformation')
        elif not head_unit_identity['name']:
            logging.warning('head-unit name unavailable; model=%r manufacturer=%r',
                            head_unit_identity['model'] or '<unknown>',
                            head_unit_identity['manufacturer'] or '<unknown>')
        logging.info('iAP2 connection ended transport=%s role=%s phase=%s reason=%s elapsedMs=%.1f receivedBytes=%d negotiated=%s authenticated=%s',
                     transport, connection_role, phase, 'stopped' if stop.is_set() else exit_reason,
                     (time.monotonic() - started) * 1000, received_bytes, negotiated, authenticated)
        if transport == 'bluetooth':
            # BlueZ retains a duplicate of the handed-over RFCOMM descriptor.
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        sock.close()


# Start... request -> the update an iPhone sends straight away in reply.
INITIAL_UPDATES = {
    0xae00: 0xae01,  # StartPowerUpdates -> PowerUpdate
    0x4157: 0x4158,  # StartCommunicationsUpdates -> CommunicationsUpdate
    0x5000: 0x5001,  # StartNowPlayingUpdates -> NowPlayingUpdate
    0x4c00: 0x4c01,  # StartMediaLibraryInformation -> MediaLibraryInformation
}


def battery_charge_level(path='/sys/class/power_supply/battery/capacity'):
    """Battery level as iAP2 U16 percentage (0..100), or None."""
    try:
        with open(path) as source:
            return max(0, min(100, int(source.read().strip())))
    except (OSError, ValueError):
        return None


def initial_update(request, received_message_ids):
    """Minimal first update for a Start... request, or None.

    Only the battery level is filled in (PowerUpdate parameter 6, the only
    one the Honda asks for). The other updates are sent empty, meaning
    nothing to report: no call data, nothing playing, no media library.
    """
    reply_id = INITIAL_UPDATES.get(request.message_id)
    if reply_id is None or (received_message_ids and reply_id not in received_message_ids):
        return None
    if reply_id == 0xae01:
        requested = {parameter.id for parameter in request.parameters()}
        level = battery_charge_level()
        body = encode_param(6, struct.pack('>H', level)) if 6 in requested and level is not None else b''
        return Frame(0xae01, body)
    return Frame(reply_id, b'')


def device_language():
    language = (os.environ.get('LANG') or 'en').split('_')[0].split('.')[0].lower()
    return language if language.isalpha() and 2 <= len(language) <= 3 else 'en'


def device_time_frame():
    """Build iAP2 0x4E0B DeviceTimeUpdate (unix seconds, tz minutes, DST)."""
    local = time.localtime()
    tz_minutes = int(getattr(local, 'tm_gmtoff', 0) // 60)
    dst = 1 if local.tm_isdst > 0 else 0
    return Frame(0x4e0b,
                 encode_param(0, struct.pack('>Q', int(time.time()))) +
                 encode_param(1, struct.pack('>h', tz_minutes)) +
                 encode_param(2, bytes([dst])))


def device_notifications(local_name, local_address, received_message_ids, sent_message_ids=None):
    """Device updates an iPhone sends once the accessory is authenticated.

    Filter by the accessory's received list only when it declares a full
    capability list; sparse or empty lists send all notifications so head
    units like Audi MIB3 still receive 0x4e0d/0x4e0e.
    """
    frames = [Frame(0x4e09, encode_param(0, local_name.encode('utf-8') + b'\x00'))]
    if local_address:
        device_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, 'org.sailplay:' + local_address)).upper()
        frames[:0] = [Frame(0x4e0c, encode_param(0, device_id.encode('ascii') + b'\x00'))]
        frames.append(Frame(0x4e0e, encode_param(0, local_address.encode('ascii') + b'\x00')))
    frames.append(Frame(0x4e0a, encode_param(0, device_language().encode('ascii') + b'\x00')))
    frames.append(device_time_frame())
    frames.append(Frame(0x4e0d, encode_param(0, b'\x01')))
    received = set(received_message_ids)
    if sent_message_ids is not None:
        full_list = len(received | set(sent_message_ids)) >= 10
    else:
        full_list = len(received) >= 7
    if received and full_list:
        frames = [frame for frame in frames if frame.message_id in received]
    return frames


def airplay_link(sock, stop, local_name='SailfishOS', local_address=None,
                 accessory_directory='/var/lib/sailplay/accessories', on_hid=None):
    """Run the phone side of an iAP2 link tunnelled through AirPlay.

    Authenticates the accessory against the pin saved for the last head unit
    over Bluetooth. No Wi-Fi request or handover: Wi-Fi is already in use.
    """
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(stream=sys.stdout, level=logging.INFO,
                            format='iAP tunnel: %(message)s')
    device = previous_head_unit()
    pin_path = (os.path.join(accessory_directory, device.rsplit('/', 1)[1] + '.json')
                if device else None)
    logging.info('starting over AirPlay; accessory pin=%s', pin_path)
    probe(sock, stop, 0, local_name=local_name, local_address=local_address,
          paired_pin_path=pin_path, transport='airplay', on_hid=on_hid)


PROFILE_UNAVAILABLE = 'org.bluez.Error.BREDR.ProfileUnavailable'


class AudioOnlyReconnect:
    """Decide when to reconnect a head unit that is connected for audio only.

    Some head units start wireless CarPlay only themselves, right after their
    Bluetooth link comes up, and only if the phone's SDP lists the Sailplay
    record at that moment. Connected while Sailplay was stopped, they stay on
    HFP/A2DP, offer no iAP2 channel, and ConnectProfile answers
    ProfileUnavailable. A reconnect makes them look again. Only for a head
    unit that has authenticated as a CarPlay receiver before, and only once per
    Sailplay start, so a plain car radio never loops.
    """

    # A head unit that starts CarPlay itself reads the phone's SDP and opens the
    # iAP2 channel within a few seconds of its link coming up; disconnecting it
    # earlier interrupts exactly that and it then stays away.
    GRACE_SECONDS = 8

    def __init__(self, authenticated=None, clock=time.monotonic):
        self.authenticated = authenticated or authenticated_head_unit
        self.clock = clock
        self.done = set()
        self.connected_at = {}

    def connected(self, device):
        self.connected_at[str(device)] = self.clock()

    def disconnected(self, device):
        self.connected_at.pop(str(device), None)

    def should_reconnect(self, device, error_name, connected):
        if error_name != PROFILE_UNAVAILABLE or not connected or not device:
            return False
        since = self.connected_at.get(str(device))
        if since is not None and self.clock() - since < self.GRACE_SECONDS:
            return False
        if str(device) in self.done or not self.authenticated(device):
            return False
        self.done.add(str(device))
        return True


def seed_connected(objects, gate):
    """Record devices whose link was already up before the signal subscription."""
    for path, interfaces in objects.items():
        if interfaces.get('org.bluez.Device1', {}).get('Connected'):
            gate.connected(str(path))


def reconnect_head_unit(device, schedule, delay_ms=2000):
    """Disconnect a Device1 interface and connect it again after delay_ms."""
    def connected(error=None):
        if error is not None:
            logging.warning('head unit reconnect failed: %s %s', error.get_dbus_name(), str(error))
        else:
            logging.info('head unit reconnected; waiting for it to offer CarPlay')

    def connect_again():
        device.Connect(reply_handler=connected, error_handler=connected, timeout=20)
        return False

    def disconnected(error=None):
        if error is not None:
            logging.warning('head unit disconnect failed: %s %s', error.get_dbus_name(), str(error))
        schedule(delay_ms, connect_again)

    device.Disconnect(reply_handler=disconnected, error_handler=disconnected, timeout=10)


def bluez_restarted(name, new_owner):
    """True when a NameOwnerChanged signal announces a new bluetoothd."""
    return str(name) == 'org.bluez' and bool(str(new_owner))


def adapter_service_churn(interface, values):
    """An adapter change limited to its service list and class of device.

    Device changes are never churn: their UUIDs matter to a handover.
    """
    return (str(interface) == 'org.bluez.Adapter1' and bool(values)
            and set(values) <= {'UUIDs', 'Class'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--channel', type=int, default=19)
    parser.add_argument('--seconds', type=int, default=60)
    parser.add_argument('--sustained', action='store_true')
    parser.add_argument('--device', help='paired BlueZ Device1 path to connect to')
    parser.add_argument('--certificate-out', help='save public accessory certificate for offline verification')
    parser.add_argument('--accessory-key', help='offline-extracted pinned accessory public-key JSON')
    parser.add_argument('--announce-wireless', action='store_true',
                        help='diagnostic capability announcement; media sender is not implemented')
    parser.add_argument('--session-out', help='write private StartSession parameters to a mode-0600 file')
    parser.add_argument('--wifi-handover', action='store_true')
    args = parser.parse_args()
    if not 1 <= args.channel <= 30 or not 0 <= args.seconds <= 3600:
        parser.error('channel must be 1..30; seconds must be 0..3600 (0 is continuous)')
    import dbus
    import dbus.service
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    objects = dbus.Interface(bus.get_object('org.bluez', '/'),
                             'org.freedesktop.DBus.ObjectManager').GetManagedObjects()
    adapter, args.device = select_adapter(objects, args.device)
    args.device = select_head_unit(objects, args.device, previous_head_unit())
    if (args.device and authenticated_head_unit(args.device)
            and objects.get(args.device, {}).get('org.bluez.Device1', {}).get('Connected')):
        remember_head_unit(args.device)
    adapter, args.device = select_adapter(objects, args.device)
    logging.info('using Bluetooth adapter %s, target %s', adapter, args.device)
    def snapshot(objects):
        for path, interfaces in objects.items():
            if 'org.bluez.Adapter1' in interfaces:
                props = interfaces['org.bluez.Adapter1']
                logging.info('adapter snapshot path=%s state=%s', path,
                             {k: str(props.get(k)) for k in ('Alias', 'Powered', 'Connectable', 'Discoverable', 'Pairable', 'Class', 'UUIDs')})
            elif 'org.bluez.Device1' in interfaces:
                props = interfaces['org.bluez.Device1']
                logging.info('device snapshot path=%s state=%s', path,
                             {k: str(props.get(k)) for k in ('Alias', 'Paired', 'Connected', 'ServicesResolved', 'UUIDs')})
    snapshot(objects)
    local_address = str(dbus.Interface(bus.get_object('org.bluez', adapter),
                            'org.freedesktop.DBus.Properties').Get('org.bluez.Adapter1', 'Address'))
    loop = GLib.MainLoop()
    workers = {}
    # Connected accessories identified as something other than a head unit.
    ignored = set()
    rejections = {}
    profile_power = ProfileConnectionPower()
    audio_only = AudioOnlyReconnect()

    def mark_unsupported(device_path):
        ignored.add(device_path)
        mark_carplay_fallback(device_path)

    def record_rejection(device_path):
        count = rejections.get(device_path, 0) + 1
        rejections[device_path] = count
        if count >= CARPLAY_REJECTION_FALLBACK_THRESHOLD:
            ignored.add(device_path)
            mark_carplay_fallback(device_path)
            logging.warning('CarPlay RFCOMM rejected %d times with 0 bytes on device=%s; '
                            'pausing CarPlay retries and allowing Android Auto fallback until Bluetooth reconnects',
                            count, device_path)

    class Profile(dbus.service.Object):
        @dbus.service.method('org.bluez.Profile1', in_signature='', out_signature='')
        def Release(self):
            logging.warning('BlueZ released CarPlay profile')
            loop.quit()

        @dbus.service.method('org.bluez.Profile1', in_signature='oha{sv}', out_signature='')
        def NewConnection(self, device, fd, properties):
            sock = socket.socket(fileno=fd.take())
            previous = workers.pop(str(device), None)
            if previous:
                logging.info('replacing previous RFCOMM channel for %s', device)
                retire_worker(previous)
            stop = threading.Event()
            certificate_directory = '/var/lib/sailplay/accessories'
            os.makedirs(certificate_directory, mode=0o700, exist_ok=True)
            certificate_path = os.path.join(certificate_directory, str(device).rsplit('/', 1)[1] + '.der')
            device_props = dbus.Interface(bus.get_object('org.bluez', device),
                                         'org.freedesktop.DBus.Properties').GetAll('org.bluez.Device1')
            pin_path = certificate_path[:-4] + '.json' if device_props.get('Paired') else None
            adapter_props = dbus.Interface(bus.get_object('org.bluez', adapter),
                                          'org.freedesktop.DBus.Properties').GetAll('org.bluez.Adapter1')
            thread = threading.Thread(target=with_connection_power, args=(probe, sock, stop, args.seconds,
                                                         args.certificate_out or certificate_path, args.accessory_key,
                                                         args.announce_wireless, local_address, args.session_out, args.wifi_handover,args.sustained,
                                                         adapter_name(adapter_props), pin_path,
                                                          (lambda: remember_head_unit(str(device))) if pin_path else None),
                                      kwargs={'connection_role': self.role, 'bluetooth_device': str(device),
                                              'on_unsupported': lambda dev=str(device): mark_unsupported(dev),
                                              'on_rejected': lambda dev=str(device): record_rejection(dev)},
                                      name='RFCOMM-' + self.role)
            workers[str(device)] = (stop, thread, sock)
            logging.info('RFCOMM connected device=%s role=%s profile=%s fd=%d local=%s peer=%s properties=%s',
                         device, self.role, self.__dbus_object_path__, sock.fileno(),
                         socket_endpoint(sock,'getsockname'), socket_endpoint(sock,'getpeername'),
                         sorted(str(key) for key in properties))
            thread.start()

        @dbus.service.method('org.bluez.Profile1', in_signature='o', out_signature='')
        def RequestDisconnection(self, device):
            logging.info('BlueZ requested RFCOMM disconnection device=%s', device)
            worker = workers.pop(str(device), None)
            retire_worker(worker)

    profile = Profile(bus, PROFILE_PATH)
    profile.role = 'server'
    client_profile = Profile(bus, PROFILE_PATH + '_client')
    client_profile.role = 'client'
    manager = dbus.Interface(bus.get_object('org.bluez', '/org/bluez'),
                             'org.bluez.ProfileManager1')
    manager.RegisterProfile(PROFILE_PATH, PHONE_UUID, {
        'Name': 'Sailplay wireless phone probe', 'Role': 'server',
        'Channel': dbus.UInt16(args.channel), 'RequireAuthentication': True,
        'RequireAuthorization': False, 'ServiceRecord': service_record(args.channel),
    })
    try:
        manager.RegisterProfile(PROFILE_PATH + '_client', ACCESSORY_UUID, {
            'Role': 'client', 'RequireAuthentication': True,
        })
    except Exception:
        manager.UnregisterProfile(PROFILE_PATH)
        raise
    if args.device:
        connecting = [False]
        last_state = [None, 0]
        def connect():
            objects = dbus.Interface(bus.get_object('org.bluez', '/'),
                                     'org.freedesktop.DBus.ObjectManager').GetManagedObjects()
            selected = select_head_unit(objects, args.device, previous_head_unit(), ignored)
            if selected and selected.startswith(adapter + '/') and selected != args.device:
                logging.info('switching active CarPlay target: %s', selected)
                retire_worker(workers.pop(args.device, None))
                args.device = selected
            worker = workers.get(args.device)
            active = media_active()
            if active:
                profile_power.close()
            state = (args.device, bool(objects.get(args.device, {}).get('org.bluez.Device1', {}).get('Connected')),
                     connecting[0], bool(worker and worker[1].is_alive()), active)
            if state != last_state[0] or time.monotonic() - last_state[1] >= 60:
                logging.info('connection checkpoint target=%s bluetooth=%s pending=%s worker=%s media=%s', *state)
                last_state[:] = [state, time.monotonic()]
            if connecting[0] or (worker and worker[1].is_alive()) or active or args.device in ignored:
                return False
            def done(error=None):
                connecting[0] = False
                if error:
                    logging.warning('CarPlay profile connection failed target=%s: %s %s', args.device, error.get_dbus_name(), str(error))
                    try:
                        still_connected = bool(dbus.Interface(bus.get_object('org.bluez', args.device),
                            'org.freedesktop.DBus.Properties').Get('org.bluez.Device1', 'Connected'))
                    except dbus.DBusException as state_error:
                        # The gate is not used up; the next attempt 10 s later asks again.
                        logging.info('head unit connection state unavailable target=%s: %s',
                                     args.device, state_error.get_dbus_name())
                        still_connected = False
                    if audio_only.should_reconnect(args.device, error.get_dbus_name(), still_connected):
                        logging.info('head unit is connected for audio only; reconnecting it once so it offers '
                                     'CarPlay again target=%s', args.device)
                        reconnect_head_unit(dbus.Interface(bus.get_object('org.bluez', args.device),
                                                           'org.bluez.Device1'), GLib.timeout_add)
                else:
                    logging.info('CarPlay profile connection requested')
            try:
                connecting[0] = True
                device = dbus.Interface(bus.get_object('org.bluez', args.device), 'org.bluez.Device1')
                connected = dbus.Interface(bus.get_object('org.bluez', args.device),
                                           'org.freedesktop.DBus.Properties').Get('org.bluez.Device1', 'Connected')
                if not connected:
                    connecting[0] = False
                    return False
                profile_power.open()
                logging.info('requesting CarPlay RFCOMM profile target=%s', args.device)
                device.ConnectProfile(ACCESSORY_UUID, reply_handler=done, error_handler=done, timeout=12)
            except dbus.DBusException as error:
                done(error)
            return False
        service_churn = RepeatGate()
        def device_changed(interface, changed, invalidated, path=None):
            safe = {str(k): str(v) for k, v in changed.items() if k in
                    ('Powered', 'Connectable', 'Discoverable', 'Pairable', 'Alias', 'Class', 'UUIDs', 'Paired', 'Connected', 'ServicesResolved')}
            # Another service re-registering its profiles in a loop changes only
            # the adapter's service list and class, several times a second.
            churn = adapter_service_churn(interface, safe)
            skipped = service_churn.admit((str(path), tuple(sorted(safe)))) if churn else 0
            if safe and skipped is not None:
                logging.info('BlueZ state change path=%s interface=%s values=%s%s', path, interface, safe,
                             ' similarChangesNotLogged={}'.format(skipped) if skipped else '')
            if path == adapter and interface == 'org.bluez.Adapter1' and 'Powered' in changed:
                # Re-register SDP and reapply the EIR through our systemd restart.
                # Existing sockets/profiles cannot represent a new controller lifetime.
                logging.info('Bluetooth power changed; rebuilding phone advertisement and profiles')
                loop.quit()
                return
            if interface == 'org.bluez.Device1' and 'Connected' in changed:
                if changed['Connected']:
                    audio_only.connected(str(path))
                else:
                    audio_only.disconnected(str(path))
            if interface == 'org.bluez.Device1' and 'Connected' in changed and not changed['Connected']:
                ignored.discard(str(path))
                rejections.pop(str(path), None)
                clear_carplay_fallback(str(path))
            if interface == 'org.bluez.Device1' and 'Connected' in changed and changed['Connected']:
                GLib.timeout_add(1000, connect)
            if path == args.device and interface == 'org.bluez.Device1' and 'Connected' in changed:
                if changed['Connected']:
                    profile_power.open()
                    logging.info('HU Bluetooth connected; scheduling CarPlay profile handshake')
                    GLib.timeout_add(1000, connect)
                else:
                    profile_power.close()
                    logging.info('HU Bluetooth disconnected; retiring old RFCOMM channel')
                    retire_worker(workers.pop(args.device, None))
        bus.add_signal_receiver(device_changed, signal_name='PropertiesChanged',
                                dbus_interface='org.freedesktop.DBus.Properties',
                                bus_name='org.bluez', path_keyword='path')
        # A head unit whose link came up while the service was starting sent its
        # Connected signal before the subscription: give it the grace period too.
        try:
            objects = dbus.Interface(bus.get_object('org.bluez', '/'),
                                     'org.freedesktop.DBus.ObjectManager').GetManagedObjects()
        except dbus.DBusException as error:
            logging.warning('could not read connected devices at start: %s', error)
            objects = {}
        seed_connected(objects, audio_only)
        GLib.idle_add(connect)
        # A failed attempt must not require another Bluetooth Connected signal.
        def retry():
            try:
                connect()
            except dbus.DBusException as error:
                # Keep the timer: an exception would silently remove it.
                logging.warning('CarPlay connection check failed: %s', error.get_dbus_name())
            return True
        GLib.timeout_add_seconds(10, retry)
    def bluez_owner_changed(name, old_owner, new_owner):
        if bluez_restarted(name, new_owner):
            # A new bluetoothd knows neither our SDP record nor our profiles;
            # the car then connects, finds no CarPlay service and hangs up.
            logging.info('BlueZ restarted; rebuilding phone advertisement and profiles')
            loop.quit()
    bus.add_signal_receiver(bluez_owner_changed, signal_name='NameOwnerChanged',
                            dbus_interface='org.freedesktop.DBus', bus_name='org.freedesktop.DBus',
                            path='/org/freedesktop/DBus', arg0='org.bluez')
    logging.info('phone profile registered; waiting for RFCOMM connection')
    if args.seconds:
        GLib.timeout_add_seconds(args.seconds, lambda: (loop.quit(), False)[1])
    def _handle_term(*_args):
        GLib.idle_add(loop.quit)
    signal.signal(signal.SIGTERM, _handle_term)
    try:
        loop.run()
    except KeyboardInterrupt:
        pass
    finally:
        profile_power.close()
        for worker in workers.values():
            retire_worker(worker)
        for path in (PROFILE_PATH + '_client', PROFILE_PATH):
            try:
                manager.UnregisterProfile(path)
            except dbus.DBusException:
                logging.warning('BlueZ profile already released')
        profile.remove_from_connection()
        client_profile.remove_from_connection()


if __name__ == '__main__':
    from carplay_proto.runtime_logging import configure
    configure('bluetooth-session')
    main()
