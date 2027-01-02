"""Finite H.264 demo sender; no compositor, capture or audio changes."""
import re
import socket
import struct
import threading
import time
import plistlib
import os
import stat
import copy
from . import crypto
from .airplaytiming import ntp_epoch_offset, ntp_timestamp
from .controlcipher import ControlCipher
from .rtspclient import EncryptedSocket, connect


def describe_params(value, limit=64):
    """Summarise a command plist for the log, shortening binary payloads."""
    if isinstance(value, dict):
        return {key: describe_params(item, limit) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [describe_params(item, limit) for item in value]
    if isinstance(value, (bytes, bytearray)):
        return 'bytes[{}]:{}{}'.format(len(value), bytes(value[:limit]).hex(),
                                       '...' if len(value) > limit else '')
    return value


def demo_frames(data):
    nals = [n for n in re.split(b'\x00\x00\x00?\x01', data) if n]
    sps = next(n for n in nals if n[0] & 31 == 7)
    pps = next(n for n in nals if n[0] & 31 == 8)
    config = bytes([1, sps[1], sps[2], sps[3], 255, 225]) + struct.pack('>H',len(sps)) + sps
    config += b'\x01' + struct.pack('>H',len(pps)) + pps
    frames, current = [], []
    for nal in nals:
        if nal[0] & 31 not in (1,5):
            continue
        # first_mb_in_slice ue(v)==0 starts with a one bit. Retain other slices.
        if len(nal) < 2:
            raise ValueError('truncated video slice')
        if nal[1] & 128 and current:
            frames.append(current)
            current = []
        current.append(nal)
    if current:
        frames.append(current)
    if not frames or frames[0][0][0] & 31 != 5:
        raise ValueError('demo must begin with IDR')
    return config, frames


def screen_packet_profile(info):
    identity = str(info.get('manufacturer', '')).lower()
    model = str(info.get('model', '')).upper()
    return 'legacy' if 'desay' in identity or model == 'WILDLANDER' else 'ios'


def marelli_carline(info):
    """Fiat/Stellantis head units built on Marelli's CARLINE platform."""
    return 'carline' in str(info.get('model','')).lower()


def keep_bluetooth(info):
    """Whether the head unit keeps its Bluetooth link during projection.

    Honda needs it for iAP2. A Marelli CARLINE unit takes native calls over
    hands-free itself, and refuses the profile once asked to disable
    Bluetooth, which leaves call audio on the phone.
    """
    return 'honda' in str(info.get('model','')).lower() or marelli_carline(info)



def close_session_resources(resources):
    """Release every session resource, preserving the original session error."""
    for name, resource in resources:
        if resource is None:
            continue
        try:
            resource.close()
        except Exception as error:
            print('MEDIA teardown failed resource={} error={!r}'.format(name, error), flush=True)


def is_idr_nal(nal, codec='h264'):
    if not nal:
        return False
    if codec == 'hevc':
        kind = (nal[0] >> 1) & 0x3F
        return 16 <= kind <= 21
    return (nal[0] & 31) == 5


def is_param_set_nal(nal, codec='h264'):
    if not nal:
        return False
    if codec == 'hevc':
        kind = (nal[0] >> 1) & 0x3F
        return kind in (32, 33, 34)
    return (nal[0] & 31) in (7, 8)


class ScreenEncoder:
    def __init__(self, shared, stream_id, packet_profile='ios', epoch_offset_secs=0, encryption='chacha', codec='h264'):
        if packet_profile not in ('ios', 'legacy'):
            raise ValueError('unknown screen packet profile')
        if encryption not in ('chacha', 'aes-ctr'):
            raise ValueError('unknown screen encryption mode')
        if codec not in ('h264', 'hevc'):
            raise ValueError('unknown video codec')
        self.packet_profile = packet_profile
        self.epoch_offset_secs = epoch_offset_secs
        self.encryption = encryption
        self.codec = codec
        self.counter = 0
        if encryption == 'aes-ctr':
            import hashlib
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            session_key = shared[:16] if shared else bytes(16)
            key = hashlib.sha512(b'AirPlayStreamKey' + str(stream_id).encode() + session_key).digest()[:16]
            iv = hashlib.sha512(b'AirPlayStreamIV' + str(stream_id).encode() + session_key).digest()[:16]
            self.key = key
            self.native = None
            self._aes_encryptor = Cipher(algorithms.AES(key), modes.CTR(iv)).encryptor()
        else:
            self.key = crypto.hkdf_sha512(shared, ('DataStream-Salt'+str(stream_id)).encode(),
                                         b'DataStream-Output-Encryption-Key',32)
            from .nativecrypto import NativeChaCha
            self.native = NativeChaCha(self.key)
            self._aes_encryptor = None

    def _timestamp(self, timestamp_ns):
        return ntp_timestamp(timestamp_ns, self.epoch_offset_secs)

    def _header(self,size,payload_type,timestamp_ns,width,height,idr=False):
        # AirPlay screen packets: little-endian size, 2-byte type, 2-byte
        # option, then a fixed-point NTP timestamp. IDR slices are flagged in
        # the second type byte; receivers that ignore the flag still parse the
        # VCL NAL type, but strict head units need it.
        header = bytearray(128)
        struct.pack_into('<I',header,0,size)
        header[4] = payload_type
        if self.packet_profile == 'legacy':
            if payload_type == 1:
                header[6] = 4
                struct.pack_into('<ff',header,16,width,height)
            else:
                struct.pack_into('<Q',header,8,self._timestamp(timestamp_ns))
            return header
        header[5] = 0x10 if idr else 0
        struct.pack_into('<H',header,6,6)
        struct.pack_into('<Q',header,8,self._timestamp(timestamp_ns))
        if payload_type == 1:
            struct.pack_into('<ff',header,16,width,height)
        struct.pack_into('<ff',header,40,width,height)
        struct.pack_into('<ff',header,56,max(0,width-1),max(0,height-1))
        return header

    def config(self, avcc, width, height, timestamp_ns=None):
        if timestamp_ns is None:
            timestamp_ns = time.monotonic_ns()
        header = self._header(len(avcc),1,timestamp_ns,width,height)
        # Unencrypted H.264 SPS/PPS packet option used by iOS senders.
        if self.packet_profile == 'ios':
            header[6:8] = b'\x16\x01'
        return bytes(header)+avcc

    def frame(self, nals, timestamp_ns, width, height, strip_inline_param_sets=False):
        if strip_inline_param_sets:
            nals = [n for n in nals if n and not is_param_set_nal(n, self.codec)]
        body = b''.join(struct.pack('>I',len(n))+n for n in nals)
        idr = any(is_idr_nal(n, self.codec) for n in nals)
        if self.encryption == 'aes-ctr':
            header = self._header(len(body),0,timestamp_ns,width,height,idr)
            encrypted = self._aes_encryptor.update(body)
        else:
            header = self._header(len(body)+16,0,timestamp_ns,width,height,idr)
            encrypted = self.native.seal(crypto.nonce64(self.counter),body,bytes(header))
        self.counter += 1
        return bytes(header)+encrypted


class DemoEvents:
    def __init__(self,address,port,interface,shared,handler=None):
        self.handler=handler
        self.received = 0
        self.last_received = None
        transport = connect(address,port,interface)
        # The touch channel can be idle for minutes while video stays busy.
        transport.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        transport.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 15)
        transport.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5)
        transport.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
        transport.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        # Events is an inbound request channel: phone acts as RTSP server.
        read = crypto.hkdf_sha512(shared,b'Events-Salt',b'Events-Write-Encryption-Key',32)
        write = crypto.hkdf_sha512(shared,b'Events-Salt',b'Events-Read-Encryption-Key',32)
        self.sock = EncryptedSocket(transport.sock,ControlCipher(read,write))
        self.sock.sock.settimeout(None)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run,daemon=True)
        self.thread.start()

    def run(self):
        buf = b''
        try:
            while not self.stop.is_set():
                while b'\r\n\r\n' not in buf:
                    block = self.sock.recv(16384)
                    if not block:
                        print('Demo event channel closed by head unit (received={})'.format(self.received),flush=True)
                        return
                    buf += block
                    if len(buf)>65536:
                        raise ValueError('event header too large')
                head,buf = buf.split(b'\r\n\r\n',1)
                lines = head.decode('ascii').split('\r\n')
                headers = dict(line.lower().split(':',1) for line in lines[1:])
                size = int(headers.get('content-length','0'))
                if not 0<=size<=1048576:
                    raise ValueError('event body too large')
                while len(buf)<size:
                    block = self.sock.recv(16384)
                    if not block:
                        print('Demo event channel closed by head unit (received={})'.format(self.received),flush=True)
                        return
                    buf += block
                body,buf = buf[:size],buf[size:]
                self.received += 1
                self.last_received = time.monotonic()
                print('Demo event: {} bytes={}'.format(lines[0],size),flush=True)
                code=200
                reply=b''
                if body:
                    try:
                        value = plistlib.loads(body)
                        print('Demo event keys={}'.format(sorted(value)),flush=True)
                        print('Event command type={}'.format(value.get('type')),flush=True)
                        if value.get('type') not in ('hidSendReport','forceKeyFrame','iAPSendMessage'):
                            print('Event command detail={}'.format(describe_params(value)),flush=True)
                        if value.get('type')=='iAPSendMessage':
                            # iAP2 tunnelled over the AirPlay event channel;
                            # not handled yet, so record what the HU sends.
                            print('iAP tunnel params={}'.format(
                                describe_params(value.get('params'),2048)),flush=True)
                        if self.handler and lines[0].split()[1]=='/command':
                            result=self.handler(value)
                            if result is not None:
                                reply=plistlib.dumps(result,fmt=plistlib.FMT_BINARY)
                    except Exception as error:
                        print('Event handler failed: {}: {}'.format(type(error).__name__,error),flush=True)
                        code=400
                self.sock.sendall(('RTSP/1.0 {} {}\r\nCSeq: {}\r\nContent-Type: application/x-apple-binary-plist\r\nContent-Length: {}\r\n\r\n'.format(
                    code,'OK' if code==200 else 'Bad Request',headers.get('cseq','0').strip(),len(reply))).encode()+reply)
        except Exception as error:
            if not self.stop.is_set():
                print('Demo event channel: {}: {}'.format(type(error).__name__,error),flush=True)
        finally:
            self.stop.set()

    def close(self):
        self.stop.set()
        try:
            self.sock.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        self.thread.join(1)


class UiCommands:
    """Session-owned pipe accepting only the fixed OEM-screen action."""
    def __init__(self, path='/run/sailplay/sailplay-ui-command'):
        from .display import RUNTIME_DIR, ensure_runtime_dir
        self.path = path
        self.fd = self.writer = None
        self.buffer = b''
        self.resume = threading.Event()
        gid = -1
        if os.path.dirname(path) == RUNTIME_DIR:
            _, gid = ensure_runtime_dir(RUNTIME_DIR)
        if os.path.lexists(path):
            old = os.lstat(path)
            if not stat.S_ISFIFO(old.st_mode) or old.st_uid != os.geteuid():
                raise RuntimeError('unsafe UI command path')
            os.unlink(path)
        os.mkfifo(path, 0o620)
        if gid >= 0:
            os.chown(path, os.geteuid(), gid)
        os.chmod(path, 0o620)
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        self.writer = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        self.identity = os.fstat(self.fd).st_ino

    def return_requested(self):
        try:
            self.buffer += os.read(self.fd, 4096)
        except BlockingIOError:
            pass
        lines = self.buffer.split(b'\n')
        self.buffer = lines.pop()[-128:]
        if b'show-carplay' in lines:
            self.resume.set()
        return b'return-car' in lines

    def close(self):
        for fd in (self.writer, self.fd):
            if fd is not None:
                os.close(fd)
        if os.path.lexists(self.path) and os.lstat(self.path).st_ino == self.identity:
            os.unlink(self.path)


# Waits before retrying a refused audio reopen; then the session is ended.
REOPEN_RETRY_SECONDS=(1,3,6)


class ScreenFeedback:
    """Keep control requests away from the video producer's critical path."""
    def __init__(self,client,commands=None,modes=None,resume=None,screen=None,resource_changed=None,audio=None,duck=None,mode_lock=None,mode_revision=None,reopen_audio=False):
        self.client=client
        self.commands=commands
        self.modes=modes
        self.resume=resume
        self.screen=screen
        self.resource_changed=resource_changed
        self.audio=audio
        self.audio_entity=1
        self.reopen_audio=reopen_audio
        self.reopen_attempts=0
        self.reopen_at=None
        self.duck=duck if duck is not None else [1.0]
        self.mode_lock=mode_lock or threading.RLock()
        self.mode_revision=mode_revision if mode_revision is not None else [0]
        self.stop=threading.Event()
        self.thread=threading.Thread(target=self.run,daemon=True)
        self.thread.start()

    def run(self):
        next_feedback=time.monotonic()
        while not self.stop.wait(0.1):
            try:
                returning=self.commands and self.commands.return_requested()
                resuming=(self.resume is not None and self.resume.is_set()) or (self.commands and self.commands.resume.is_set())
                changed=self.resource_changed is not None and self.resource_changed.is_set()
                if returning or resuming or changed:
                    if changed:self.resource_changed.clear()
                    if resuming:
                        if self.resume is not None:
                            self.resume.clear()
                        if self.commands:
                            self.commands.resume.clear()
                    reason='CarPlay' if resuming else 'OEM' if returning else 'HU resource transfer'
                    print('Screen ownership command: '+reason,flush=True)
                    with self.mode_lock:
                        revision=self.mode_revision[0]
                        proposed=copy.deepcopy(self.modes)
                    if resuming:
                        # Native MODE switches deliver Play + requestUI after
                        # taking BOTH resources for FM. Reclaim both together.
                        for resource in proposed['resources']:
                            if resource['resourceID'] in (1,2):resource.update(entity=1,permanentEntity=1)
                    elif returning:
                        next(r for r in proposed['resources'] if r['resourceID']==1).update(entity=2,permanentEntity=2)
                    owner=next(r['entity'] for r in proposed['resources'] if r['resourceID']==1)
                    payload=plistlib.dumps({'type':'modesChanged','params':proposed},fmt=plistlib.FMT_BINARY)
                    status,_,body=self.client.request('POST','/command',payload,
                        {'Content-Type':'application/x-apple-binary-plist'})
                    command_status=plistlib.loads(body).get('status',0) if body else 0
                    accepted=status==200 and command_status==0
                    if accepted:
                        reopen=False
                        with self.mode_lock:
                            current=self.mode_revision[0]==revision
                            if current:
                                self.modes.update(proposed)
                                self.mode_revision[0]+=1
                                if self.audio:
                                    entity=next(r['entity'] for r in self.modes['resources'] if r['resourceID']==2)
                                    self.audio.gain=self.duck[0] if entity==1 else 0.0
                                    print('Audio resource reconciled entity={} senderGain={}'.format(entity,self.audio.gain),flush=True)
                                    returned=entity==1 and self.audio_entity==2
                                    self.audio_entity=entity
                                    reopen=returned and self.reopen_audio
                        if self.audio and self.audio_entity!=1:
                            # The head unit took audio again: a pending retry is moot.
                            self.reopen_at=None
                        if reopen:
                            # Outside the mode lock: this is two requests to the receiver.
                            self.reopen_attempts=0
                            self.try_reopen()
                        if current and self.screen:self.screen.ownership(owner)
                        elif not current and self.resource_changed is not None:self.resource_changed.set()
                    elif changed:
                        raise RuntimeError('HU resource notification rejected')
                    print('Screen ownership response owner={} status={} command_status={} accepted={}'.format(owner,status,command_status,accepted),flush=True)
                if self.audio is not None and os.path.exists('/tmp/sailplay-audio-reopen'):
                    try:
                        os.unlink('/tmp/sailplay-audio-reopen')
                    except OSError:
                        pass
                    print('Manual audio stream reset requested', flush=True)
                    self.reopen_attempts=0
                    self.try_reopen()
                if self.reopen_at is not None and time.monotonic()>=self.reopen_at:
                    self.try_reopen()
                if self.screen is not None and hasattr(self.screen, 'send_keepalive_if_due'):
                    try:
                        self.screen.send_keepalive_if_due()
                    except OSError:
                        pass
                if time.monotonic()<next_feedback:
                    continue
                status,_,body=self.client.request('POST','/feedback',headers={'User-Agent':'AirPlay/566.25.21'})
                next_feedback=time.monotonic()+1
                print('Screen feedback status={} bytes={}'.format(status,len(body)),flush=True)
            except Exception as error:
                print('Screen feedback failed: {}: {}'.format(type(error).__name__,error),flush=True)
                self.stop.set()
                return

    def try_reopen(self):
        """Reopen main audio; retry a refusal a few times, then end the session.

        A refused SETUP after a successful TEARDOWN leaves the receiver without
        an audio stream. Nothing else would bring one back before the next
        ownership change, so after the last retry the media session is ended
        and the handover reconnects with a fresh one.
        """
        self.reopen_at=None
        self.reopen_attempts+=1
        try:
            if self.audio.reopen(self.client,self.client.sock.sock.getpeername()):
                self.reopen_attempts=0
                return
            failure='SETUP refused'
        except Exception as error:
            failure='{}: {}'.format(type(error).__name__,error)
        if self.reopen_attempts>len(REOPEN_RETRY_SECONDS):
            raise RuntimeError('audio stream could not be reopened ({})'.format(failure))
        delay=REOPEN_RETRY_SECONDS[self.reopen_attempts-1]
        self.reopen_at=time.monotonic()+delay
        print('Audio reopen failed attempt={} retrySeconds={} detail={}'.format(self.reopen_attempts,delay,failure),flush=True)

    def close(self):
        self.stop.set()
        self.thread.join(6)


def send_iap(client,data):
    """Send tunnelled iAP2 bytes to the head unit as an iAPSendMessage command."""
    try:
        status,_,body=client.request('POST','/command',plistlib.dumps(
            {'type':'iAPSendMessage','params':{'data':data}},fmt=plistlib.FMT_BINARY),
            {'Content-Type':'application/x-apple-binary-plist'})
        result=plistlib.loads(body).get('status',0) if body else 0
        print('iAP tunnel sent bytes={} HTTP={} status={} data={}'.format(
            len(data),status,result,describe_params(data,256)),flush=True)
    except Exception as error:
        print('iAP tunnel send failed: {}: {}'.format(type(error).__name__,error),flush=True)


def disable_bluetooth(client,address):
    """Ask the authenticated receiver to hand off BT; leave the adapter powered."""
    import re
    if not re.fullmatch(r'[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}',str(address)):
        raise ValueError('invalid local Bluetooth address')
    print('Bluetooth handoff command requested localAddress={}'.format(address.upper()),flush=True)
    status,_,body=client.request('POST','/command',plistlib.dumps(
        {'type':'disableBluetooth','params':{'deviceID':address.upper()}},fmt=plistlib.FMT_BINARY),
        {'Content-Type':'application/x-apple-binary-plist'})
    result=plistlib.loads(body).get('status',0) if body else 0
    print('Bluetooth handoff localAddress={} HTTP={} result={}'.format(address,status,result),flush=True)
    if status!=200 or result!=0:raise RuntimeError('Bluetooth handoff rejected')


class UdpKeepAlive:
    """Send 4-byte AirPlay UDP keepAlive pings every 5s to keepAlivePort."""

    def __init__(self, address, port, interface, interval=5.0):
        self.interval = interval
        self.stop = threading.Event()
        family = socket.AF_INET6 if ':' in address else socket.AF_INET
        self.sock = socket.socket(family, socket.SOCK_DGRAM)
        dest = (address.split('%')[0], int(port), 0, socket.if_nametoindex(interface)) if family == socket.AF_INET6 else (address, int(port))
        self.dest = dest
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        print('UDP keepAlive started peer={} port={} interval={}s'.format(address, port, interval), flush=True)

    def run(self):
        ping = b'\x00\x04\x00\x00'
        while not self.stop.is_set():
            try:
                self.sock.sendto(ping, self.dest)
            except OSError as error:
                if not self.stop.is_set():
                    print('UDP keepAlive send failed: {}'.format(error), flush=True)
                return
            if self.stop.wait(self.interval):
                return

    def close(self):
        self.stop.set()
        self.thread.join(1)
        try:
            self.sock.close()
        except OSError:
            pass


def log_hid_devices(devices):
    """Log declared /info hidDevices and their raw HID descriptors for knob/button diagnostics."""
    if not isinstance(devices, list):
        return
    print('HID devices declared: {}'.format(len(devices)), flush=True)
    for idx, dev in enumerate(devices):
        if not isinstance(dev, dict):
            continue
        desc = dev.get('hidDescriptor')
        desc_hex = bytes(desc)[:512].hex() if isinstance(desc, (bytes, bytearray)) else ''
        print('HID device[{}] uuid={!r} name={!r} displayUUID={!r} productID={!r} descriptor={}'.format(
            idx, dev.get('uuid'), dev.get('name'), dev.get('displayUUID'),
            dev.get('productID'), desc_hex), flush=True)


def arm_hid_devices(client, info):
    """Send hidSetInputMode=0 for each /info hidDevice so strict HUs report touch/keys."""
    devices = info.get('hidDevices')
    if not isinstance(devices, list):
        return
    headers = {'Content-Type': 'application/x-apple-binary-plist'}
    for dev in devices:
        if not isinstance(dev, dict) or 'uuid' not in dev:
            continue
        uuid_val = dev['uuid']
        payload = {'type': 'hidSetInputMode', 'params': {'uuid': uuid_val, 'hidInputMode': 0}}
        try:
            status, _, _ = client.request('POST', '/command',
                                          plistlib.dumps(payload, fmt=plistlib.FMT_BINARY), headers)
            print('HID input mode armed uuid={!r} status={}'.format(uuid_val, status), flush=True)
        except Exception as error:
            print('HID input mode arm failed uuid={!r}: {}: {}'.format(
                uuid_val, type(error).__name__, error), flush=True)


def run_demo(client,address,interface,shared,setup_info,info,path=None,seconds=15,live=False,on_activity=None,bluetooth_address=None,iap_link=None,bluetooth_device=None):
    session_started = time.monotonic()
    epoch_offset_secs = ntp_epoch_offset()
    phase = 'session-start'
    count = 0
    def checkpoint(stage, before=None):
        now = time.monotonic()
        elapsed = 0 if before is None else now-before
        print('MEDIA stage={} sessionElapsedMs={:.1f} stageElapsedMs={:.1f}'.format(
            stage, (now-session_started)*1000, elapsed*1000),flush=True)
    checkpoint(phase)
    display = info['displays'][0]
    pipeline = None
    width,height,fps=1920,720,30
    if live:
        from .displaysettings import display_safe_insets, load_settings, publish_display, view_area_insets
        current_insets = display_safe_insets(display)
        width,height,fps=load_settings(display=display)
        print('Projection settings: {}x{} {}fps'.format(width,height,fps),flush=True)
    if not live:
        with open(path,'rb') as demo_file:
            config,frames = demo_frames(demo_file.read())
    if not live and (int(display['widthPixels']),int(display['heightPixels'])) != (1920,720):
        raise ValueError('demo requires 1920x720 display')
    stream_id = int.from_bytes(__import__('os').urandom(7),'big') or 1
    touch = audio = power = media = hid_nav = None
    from .vehicletheme import VehicleTheme
    vehicle_theme = VehicleTheme('carplay') if live else None
    resume = threading.Event()
    resource_changed=threading.Event()
    mode_lock=threading.RLock();mode_revision=[0];duck=[1.0]
    modes={'appStates':[{'appStateID':1,'entity':0,'speechMode':-1},
                        {'appStateID':2,'entity':0},{'appStateID':3,'entity':0}],
           'resources':[{'resourceID':r,'entity':1,'permanentEntity':1} for r in (1,2)]}
    keyframe_request=[0.0]
    iap_tunnel=None
    if iap_link:
        # Replies go out at once from the tunnel's own thread; RTSPClient
        # serialises them with the session's other control requests.
        from .iaptunnel import IAPTunnel
        # The iAP2 link can deliver StartHID before the media keys exist.
        iap_hid_descriptors={}
        def iap_hid(kind,component,data=b''):
            if kind=='start':iap_hid_descriptors[component]=data
            elif kind=='stop':iap_hid_descriptors.pop(component,None)
            if not media and not hid_nav:return
            if kind=='stop':
                if media:media.iap_stop(component)
                if hid_nav:hid_nav.iap_stop(component)
            elif kind=='start':
                desc=iap_hid_descriptors.pop(component)
                if media:media.iap_start(component,desc)
                if hid_nav:hid_nav.iap_start(component,desc)
            else:
                if component in iap_hid_descriptors:
                    desc=iap_hid_descriptors.pop(component)
                    if media:media.iap_start(component,desc)
                    if hid_nav:hid_nav.iap_start(component,desc)
                handled_iap=media.iap_report(component,data) if media else False
                if hid_nav and not handled_iap:
                    hid_nav.iap_report(component,data)
        iap_tunnel=IAPTunnel(lambda sock,stop:iap_link(sock,stop,on_hid=iap_hid),lambda data:send_iap(client,data))
    def event_command(value):
        nonlocal current_insets
        if live and value.get('type') == 'updateViewArea':
            params = value.get('params')
            if not isinstance(params, dict) or params.get('uuid') != display['uuid']:
                return {'status': -6705}
            index = params.get('viewAreaIndex')
            insets = view_area_insets(display, index)
            if insets is None:
                return {'status': -6705}
            if insets != current_insets:
                publish_display(display, insets=insets)
                current_insets = insets
                print('Display view area changed index={} insets={}'.format(index, insets), flush=True)
            return {'status': 0}
        if vehicle_theme is not None:
            result = vehicle_theme.command(value)
            if result is not None:
                return result
        if value.get('type')=='iAPSendMessage' and iap_tunnel:
            from .iaptunnel import tunnel_payload
            data=tunnel_payload(value)
            if data:
                iap_tunnel.feed(data)
            return {'status':0}
        if value.get('type')=='forceKeyFrame':
            now=time.monotonic()
            if pipeline is not None and now-keyframe_request[0]>=0.5:
                keyframe_request[0]=now
                try:
                    pipeline.request_keyframe()
                    print('HU requested keyframe; capture IDR requested',flush=True)
                except Exception as error:
                    print('Keyframe request failed: {}: {}'.format(type(error).__name__,error),flush=True)
            return {'status':0}
        handled=media.command(value) if media else False
        if hid_nav and not handled:
            handled=hid_nav.command(value)
        if touch and not handled:
            handled=bool(touch.command(value))
        if value.get('type')=='hidSendReport' and not handled:
            if unhandled_hid_reports[0] < 200:
                raw=bytes(value.get('hidReport',b''))
                print('HID unhandled report uuid={!r} bytes={}'.format(
                    value.get('uuid'),raw.hex()),flush=True)
                unhandled_hid_reports[0]+=1
        if value.get('type')=='requestUI':
            resume.set()
            return {'status':0}
        if value.get('type')=='changeModes':
            print('HU mode transfer request resources={}'.format(
                value.get('params',{}).get('resources',[])),flush=True)
            with mode_lock:
                for request in value.get('params',{}).get('resources',[]):
                    resource=next((r for r in modes['resources'] if r['resourceID']==request.get('resourceID')),None)
                    if resource is not None:
                        transfer=request.get('transferType')
                        if transfer in (1,3): resource['entity']=2
                        elif transfer==2:resource['entity']=1
                        elif transfer==4:resource['entity']=resource['permanentEntity']
                        if transfer in (1,2):resource['permanentEntity']=resource['entity']

                if audio:
                    audio.gain=duck[0] if modes['resources'][1]['entity']==1 else 0.0
                    print('Audio ownership entity={} senderGain={}'.format(
                        modes['resources'][1]['entity'],audio.gain),flush=True)
                mode_revision[0]+=1
                if screen:screen.expect_owner(modes['resources'][0]['entity'])
                resource_changed.set()
            print('HU mode request applied: {}'.format(modes['resources']),flush=True)
            return {'status':0,'params':copy.deepcopy(modes)}
        if audio and value.get('type') in ('duckAudio','unduckAudio'):
            volume=max(-144,min(0,float(value.get('params',{}).get('volume',0))))
            with mode_lock:
                duck[0]=10**(volume/20) if value['type']=='duckAudio' else 1.0
                audio.gain=duck[0] if modes['resources'][1]['entity']==1 else 0.0
            print('Audio duck command={} volumeDb={} senderGain={}'.format(
                value['type'],volume,audio.gain),flush=True)
    if live:
        unhandled_hid_reports=[0]
        log_hid_devices(info.get('hidDevices',[]))
        from .mediakeys import MediaKeys
        media=MediaKeys(info.get('hidDevices',[]))
        from .displaysettings import load_non_touch_inversion, load_non_touch_keys
        from .hidnav import HidNavigation
        rev_v, rev_h = load_non_touch_inversion()
        hid_nav=HidNavigation(
            info.get('hidDevices',[]),
            forward_keys=load_non_touch_keys(),
            reverse_vertical=rev_v,
            reverse_horizontal=rev_h,
        )
        from .touch import TouchInput
        try:
            touch=TouchInput(info.get('hidDevices',[]),display['uuid'],width,height)
        except ValueError:
            if not hid_nav.devices:
                raise
            hid_nav.enable_forwarding()
            print('Touch HID absent; continuing with rotary/dpad HID navigation',flush=True)
    events = None
    video = None
    feedback = None
    ended_audio = None
    audio_prep_thread = None
    call_audio = None
    mobile_data = None
    commands = None
    screen = None
    udp_keepalive = None
    try:
        if live:
            vehicle_theme.start()
            from .projectionpower import ProjectionPower
            power = ProjectionPower(lambda: {
                'events': events.received if events else 0,
                'event_age': round(time.monotonic() - events.last_received, 1)
                             if events and events.last_received is not None else None,
                'event_thread_alive': bool(events and events.thread.is_alive()),
            })
            power.start()
        first_live_frame = None
        payload = {'streams':[{'type':110,'streamConnectionID':stream_id,'latencyMs':100,'uuid':display['uuid']}]}
        if live:
            from .audio import AudioSender
            audio=AudioSender(client,shared,info,epoch_offset_secs=epoch_offset_secs)
            if bluetooth_address and not keep_bluetooth(info):
                phase = 'bluetooth-handoff'
                before = time.monotonic()
                checkpoint(phase + '-start')
                disable_bluetooth(client,bluetooth_address)
                checkpoint(phase + '-complete', before)
            elif bluetooth_address:
                # The HU needs its Bluetooth link for iAP2 call/media control.
                # Asking a Honda to disable it ends CarPlay after the next
                # accessory timeout and removes the wireless CarPlay record.
                # A Marelli CARLINE unit needs it for hands-free call audio.
                print('Keeping accessory Bluetooth enabled for {}'.format(
                    info.get('model')),flush=True)
            from .bluezadapter import previous_head_unit
            from .telephony import TelephonyCallRouter, telephony_format
            use_airplay_telephony = not marelli_carline(info) and telephony_format(info) is not None
            if not use_airplay_telephony:
                from .callaudio import CallAudioRouter
                call_audio = CallAudioRouter(bluetooth_device or previous_head_unit(),
                                             keep_connected=marelli_carline(info))
                call_audio.start()
            from .mobiledata import MobileDataKeeper
            mobile_data = MobileDataKeeper()
            mobile_data.start()
            # Prepare local audio capture in parallel with DisplayPipeline before
            # connecting DemoEvents so strict head units (e.g. BMW AirTunes/490.0)
            # receive RECORD + Screen SETUP + /feedback within <0.5s of event connect.
            audio_prep_error = []
            audio_prep_before = time.monotonic()
            checkpoint('audio-prepare-start')
            def _prepare_audio():
                try:
                    audio.prepare()
                except Exception as exc:
                    audio_prep_error.append(exc)
            audio_prep_thread = threading.Thread(target=_prepare_audio, daemon=True)
            audio_prep_thread.start()
            commands = UiCommands()
            from .display import DisplayPipeline
            pipeline = DisplayPipeline(width,height,fps)
            phase = 'display-start'
            before = time.monotonic()
            checkpoint(phase + '-start')
            pipeline.start(display=display)
            source = pipeline.frames(seconds)
            first_live_frame = next(source)
            checkpoint(phase + '-first-frame-ready', before)
            print('Live screen first IDR ready: {} bytes'.format(sum(map(len,first_live_frame[1]))),flush=True)
            phase = 'audio-prepare'
            audio_prep_thread.join()
            if audio_prep_error:
                raise audio_prep_error[0]
            checkpoint('audio-prepare-ready', audio_prep_before)
        phase = 'event-connect'
        before = time.monotonic()
        checkpoint(phase + '-start')
        events = DemoEvents(address,int(setup_info['eventPort']),interface,shared,
                            event_command)
        checkpoint(phase + '-ready', before)
        if live and info.get('hidDevices'):
            arm_hid_devices(client, info)
        if setup_info.get('keepAlivePort'):
            try:
                udp_keepalive = UdpKeepAlive(address, int(setup_info['keepAlivePort']), interface)
            except Exception as error:
                print('UDP keepAlive start failed: {}: {}'.format(type(error).__name__, error), flush=True)
        # Start the session before adding streams. HSAE starts audio receive
        # workers from SETUP only when the session's started flag is already set;
        # RECORD after stream SETUP starts ALSA but leaves the UDP queue unread.
        phase = 'record'
        before = time.monotonic()
        checkpoint(phase + '-start')
        status,_,_ = client.request('RECORD','/')
        checkpoint(phase + '-complete', before)
        print('Demo RECORD before stream SETUP status={}'.format(status),flush=True)
        if status!=200:
            raise RuntimeError('media RECORD rejected')
        phase = 'screen-setup'
        before = time.monotonic()
        checkpoint(phase + '-start')
        status,_,body = client.request('SETUP','/setup',plistlib.dumps(payload,fmt=plistlib.FMT_BINARY),
            {'Content-Type':'application/x-apple-binary-plist'})
        checkpoint(phase + '-complete', before)
        print('Demo screen SETUP status={}'.format(status),flush=True)
        if status!=200:
            raise RuntimeError('media SETUP rejected')
        response = plistlib.loads(body)
        print('Demo screen response={}'.format(response),flush=True)
        stream = next(s for s in response['streams'] if s['type']==110)
        phase = 'video-connect'
        before = time.monotonic()
        checkpoint(phase + '-start')
        video = connect(address,int(stream['dataPort']),interface).sock
        from .runtime_logging import socket_endpoint
        print('VIDEO connected local={} peer={}'.format(
            socket_endpoint(video,'getsockname'),socket_endpoint(video,'getpeername')),flush=True)
        checkpoint(phase + '-ready', before)
        if audio:
            # Phone is the resource arbiter: it asserts ownership using modesChanged.
            # changeModes requests travel from the head unit to the phone.
            request={'type':'modesChanged','params':modes}
            phase = 'audio-resource'
            before = time.monotonic()
            checkpoint(phase + '-start')
            mode_status,_,mode_body=client.request('POST','/command',plistlib.dumps(request,fmt=plistlib.FMT_BINARY),
                                      {'Content-Type':'application/x-apple-binary-plist'})
            checkpoint(phase + '-complete', before)
            print('Audio resource request status={}'.format(mode_status),flush=True)
            if mode_status!=200 or (mode_body and plistlib.loads(mode_body).get('status',0)!=0):
                raise RuntimeError('HU did not grant audio resource')
            phase = 'audio-setup'
            before = time.monotonic()
            checkpoint(phase + '-start')
            audio_status,_,audio_body=client.request('SETUP','/setup',
                plistlib.dumps({'streams':[audio.description()]},fmt=plistlib.FMT_BINARY),
                {'Content-Type':'application/x-apple-binary-plist'})
            checkpoint(phase + '-complete', before)
            print('Audio SETUP after capture ready/resource claim status={}'.format(audio_status),flush=True)
            if audio_status!=200:raise RuntimeError('audio SETUP rejected')
            audio_stream=next(s for s in plistlib.loads(audio_body)['streams'] if s['type']==audio.description()['type'])
            audio.start(audio_stream,client.sock.sock.getpeername())
        if live and call_audio is None:
            from .telephony import TelephonyCallRouter, telephony_format
            if not marelli_carline(info) and telephony_format(info) is not None:
                call_audio = TelephonyCallRouter(client, shared, info, modes, mode_lock, mode_revision,
                                                 media_audio=audio)
                call_audio.start()
        packet_profile = screen_packet_profile(info)
        print('Screen packet profile={}'.format(packet_profile),flush=True)
        video_codec = getattr(pipeline, 'codec', 'h264') if live else 'h264'
        if video_codec not in ('h264', 'hevc'):
            video_codec = 'h264'
        encoder = ScreenEncoder(shared,stream_id,packet_profile,epoch_offset_secs=epoch_offset_secs,codec=video_codec)
        if live:
            from .screenstream import ScreenStream
            screen=ScreenStream(client,address,interface,shared,display,video,stream_id,width,height,
                                request_keyframe=pipeline.request_keyframe,packet_profile=packet_profile,
                                resume_record=not marelli_carline(info),
                                keepalive_stats=bool(info.get('keepAliveSendStatsAsBody')),fps=fps,
                                epoch_offset_secs=epoch_offset_secs,codec=video_codec)
            feedback=ScreenFeedback(client,commands,modes,resume,screen,resource_changed,audio,duck,mode_lock,mode_revision,
                                    reopen_audio=marelli_carline(info))
        if live:
            drained = pipeline.drain()
            refreshed = False
            if drained:
                try:
                    pipeline.request_keyframe()
                    refreshed = True
                except Exception as error:
                    print('Keyframe request after FIFO drain failed: {}: {}'.format(
                        type(error).__name__, error), flush=True)
            if refreshed:
                print('Drained {} stale capture bytes; waiting for fresh IDR'.format(drained), flush=True)
                source = pipeline.frames(seconds)
            else:
                import itertools
                source = itertools.chain([first_live_frame],source)
        else:
            source = ((config,nals) for nals in frames[:seconds*30])
        start = time.monotonic()
        last_keepalive = start
        phase = 'video-streaming'
        previous_config = None
        for config,nals in source:
            if audio and audio.stop.is_set():
                print('Audio stream ended; continuing screen-only projection',flush=True)
                ended_audio, audio = audio, None
            if events and events.stop.is_set():
                raise RuntimeError('touch/event channel ended; reconnecting media session')
            if feedback and feedback.stop.is_set():
                raise RuntimeError('control feedback ended')
            if on_activity:
                on_activity()
            if live and not screen.send(config,nals,time.monotonic_ns()):
                continue
            if config!=previous_config:
                if not live:
                    video.sendall(encoder.config(config,width,height,time.monotonic_ns()))
                previous_config=config
                print('Screen configuration sent: {} bytes'.format(len(config)),flush=True)
            delay = 0 if live else start+count/30-time.monotonic()
            if delay>0:
                time.sleep(delay)
            packet=encoder.frame(nals,time.monotonic_ns(),width,height) if not live else None
            before=time.monotonic()
            try:
                if not live:
                    video.sendall(packet)
            except Exception as error:
                print('VIDEO failed t={:.3f} frame={} error={}'.format(time.monotonic(),count,type(error).__name__),flush=True)
                raise
            count+=1
            if count==1:
                keyframe_request[0]=0.0
                print('Screen first IDR sent',flush=True)
                checkpoint('first-video-frame-sent')
                if audio and media:media.started()
            now=time.monotonic()
            if not live and now-last_keepalive>=1:
                video.sendall(struct.pack('<IB',0,2)+bytes(123))
                last_keepalive=now
            if count%300==0:
                print('Demo video sent {} frames in {:.2f}s'.format(count,time.monotonic()-start),flush=True)
        print('Demo complete: {} frames'.format(count),flush=True)
    except Exception as error:
        print('MEDIA failed stage={} sessionElapsedMs={:.1f} frames={} error={} errno={}'.format(
            phase,(time.monotonic()-session_started)*1000,count,type(error).__name__,getattr(error,'errno',None)),flush=True)
        raise
    finally:
        checkpoint('teardown-start')
        if audio_prep_thread is not None and audio_prep_thread.is_alive():
            audio.stop.set()
            audio_prep_thread.join()
        close_session_resources((
            ('vehicle_theme', vehicle_theme),
            ('feedback', feedback),
            ('events', events),
            ('iap_tunnel', iap_tunnel),
            ('media', media),
            ('power', power),
            ('call_audio', call_audio),
            ('mobile_data', mobile_data),
            ('audio', audio),
            ('ended_audio', ended_audio),
            ('udp_keepalive', udp_keepalive),
            ('screen', screen),
            ('commands', commands),
            ('pipeline', pipeline),
            ('video', video),
            ('touch', touch),
            ('hid_nav', hid_nav),
        ))
        try:
            client.request('TEARDOWN','/')
        except Exception:
            pass
        checkpoint('teardown-complete')
