"""Own a temporary Sailife compositor/UI/capture pipeline for projection."""
import os
import fcntl
import pwd
import re
import select
import signal
import stat
import subprocess
import time

RUNTIME_DIR = '/run/sailplay'


def _defaultuser_gid():
    try:
        return pwd.getpwnam('defaultuser').pw_gid
    except KeyError:
        return -1


def ensure_runtime_dir(path=RUNTIME_DIR):
    """Create the root-owned runtime directory readable/searchable by defaultuser."""
    if not os.path.lexists(path):
        os.makedirs(path, mode=0o750, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise RuntimeError('unsafe runtime directory: {}'.format(path))
    gid = _defaultuser_gid()
    if gid >= 0:
        os.chown(path, os.geteuid(), gid)
    os.chmod(path, 0o750)
    return path, gid



def child_pids(parent, proc='/proc'):
    """Direct children of parent.

    Uses /proc/PID/task/PID/children when the kernel provides it
    (CONFIG_PROC_CHILDREN); otherwise scans the PPid field of every
    /proc/*/stat, which works on any kernel.
    """
    try:
        with open('{0}/{1}/task/{1}/children'.format(proc, parent)) as source:
            return [int(pid) for pid in source.read().split()]
    except FileNotFoundError:
        pass
    children = []
    for name in os.listdir(proc):
        if not name.isdigit():
            continue
        try:
            with open('{}/{}/stat'.format(proc, name)) as source:
                stat = source.read()
        except OSError:
            continue
        # The command name may contain spaces or parentheses; PPid is the
        # second field after its closing parenthesis.
        fields = stat.rsplit(')', 1)[-1].split()
        if len(fields) > 1 and fields[1] == str(parent):
            children.append(int(name))
    return sorted(children)

class AnnexBFrames:
    def __init__(self, codec='h264'):
        self.codec = codec
        self.buffer = b''
        self.vps = self.sps = self.pps = None
        self.current = []
        self.started = False

    def feed(self,data):
        import re
        self.buffer += data
        if len(self.buffer)>8*1024*1024:
            raise ValueError('capture NAL exceeds limit')
        matches=list(re.finditer(b'\x00\x00\x00?\x01',self.buffer))
        frames=[]
        for left,right in zip(matches,matches[1:]):
            nal=self.buffer[left.end():right.start()]
            if not nal:
                continue
            if self.codec == 'hevc':
                if len(nal) < 3:
                    continue
                kind = (nal[0] >> 1) & 0x3F
                if kind == 32:
                    self.vps = nal
                elif kind == 33:
                    self.sps = nal
                elif kind == 34:
                    self.pps = nal
                elif (0 <= kind <= 9) or (16 <= kind <= 21):
                    if (nal[2] & 0x80) and self.current:
                        frames.append(self.current)
                        self.current = []
                    if (16 <= kind <= 21) and self.vps and self.sps and self.pps:
                        self.started = True
                    if self.started:
                        self.current.append(nal)
            else:
                kind=nal[0]&31
                if kind in (7,8):
                    if kind==7:
                        self.sps=nal
                    else:
                        self.pps=nal
                elif kind in (1,5):
                    if len(nal)<2:
                        raise ValueError('truncated slice')
                    if nal[1]&128 and self.current:
                        frames.append(self.current)
                        self.current=[]
                    if kind==5 and self.sps and self.pps:
                        self.started=True
                    if self.started:
                        self.current.append(nal)
        if matches:
            self.buffer=self.buffer[matches[-1].start():]
        return frames

    def config(self):
        import struct
        if self.codec == 'hevc':
            if not self.vps or not self.sps or not self.pps:
                raise ValueError('capture HEVC configuration missing')
            # ISO/IEC 14496-15 HEVCDecoderConfigurationRecord (23-byte header + VPS/SPS/PPS)
            header = bytearray(23)
            header[0] = 1        # configurationVersion
            header[1] = 0x01     # Main profile
            header[12] = 120     # general_level_idc (4.0)
            header[13] = 0xF0
            header[15] = 0xFC
            header[16] = 0xFD    # chromaFormat=1 (4:2:0)
            header[17] = 0xF8    # bitDepthLumaMinus8=0
            header[18] = 0xF8    # bitDepthChromaMinus8=0
            header[21] = 0x0F    # lengthSizeMinusOne=3 (4-byte NAL lengths)
            header[22] = 3       # numOfArrays (VPS, SPS, PPS)
            out = bytes(header)
            for ntype, nalu in ((32, self.vps), (33, self.sps), (34, self.pps)):
                out += bytes([0x80 | ntype]) + struct.pack('>HH', 1, len(nalu)) + nalu
            return out
        if not self.sps or not self.pps:
            raise ValueError('capture configuration missing')
        s,p=self.sps,self.pps
        return bytes([1,s[1],s[2],s[3],255,225])+struct.pack('>H',len(s))+s+b'\x01'+struct.pack('>H',len(p))+p


def projected_apps(proc='/proc', workers=False):
    """PID/start-time pairs belonging exclusively to our virtual Wayland output.

    A detached Qt client can outlive its compositor. Require the output and
    either its launcher marker or the exact projection shell entry point.
    """
    result = {}
    for name in os.listdir(proc):
        if not name.isdigit():
            continue
        base = '{}/{}'.format(proc, name)
        try:
            with open(base + '/environ', 'rb') as source:
                env = dict(v.split(b'=', 1) for v in source.read().split(b'\0') if b'=' in v)
            if workers:
                marker = env.get(b'SAILPLAY_DISPLAY_PIPELINE', b'')
                if not re.fullmatch(rb'/run/sailplay/sailplay-display-[0-9]+\.h264', marker):
                    continue
                with open(base + '/cmdline', 'rb') as source:
                    arguments = source.read().split(b'\0')
                compositor = arguments[0] == b'/opt/sailplay/imira-comp'
                capture = arguments[0] == b'/opt/sailplay/sailplay-capture' and marker in arguments
                keyboard = (arguments[0] in (b'/usr/bin/python3', b'/bin/python3')
                            and arguments[1:2] == [b'/opt/sailplay/scripts/keyboard-server.py'])
                input_method = (arguments[:3] == [b'maliit-server', b'-override-address',
                                b'unix:path=/run/user/100000/sailplay-maliit/socket']
                                and env.get(b'CARLIFE_APP_KEY') == b'sailplay-input-method'
                                and env.get(b'WAYLAND_DISPLAY') == b'imira-comp-0')
                if not (compositor or capture or keyboard or input_method):
                    continue
            else:
                if (env.get(b'WAYLAND_DISPLAY') != b'imira-comp-0'
                        or env.get(b'CARLIFE_APP_KEY') == b'sailplay-input-method'):
                    continue
                if not env.get(b'CARLIFE_APP_KEY'):
                    with open(base + '/cmdline', 'rb') as source:
                        arguments = source.read().split(b'\0')
                    if arguments[:2] != [b'/opt/sailplay/carui/carui', b'/opt/sailplay/carui/main.qml']:
                        continue
            with open(base + '/stat') as source:
                stat = source.read().rsplit(')', 1)[-1].split()
            if stat[0] != 'Z':
                result[int(name)] = stat[19]
        except (OSError, ValueError, IndexError):
            continue
    return result


def stop_projected_apps(grace=2, workers=False):
    """Stop detached projected clients while the caller owns the display lock."""
    scan = (lambda: projected_apps(workers=True)) if workers else projected_apps
    owned = scan()
    for pid, started in owned.items():
        if scan().get(pid) != started:
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            print('Projection app cleanup TERM pid={}'.format(pid), flush=True)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + grace
    pending = owned
    while pending and time.monotonic() < deadline:
        current = scan()
        pending = {pid:started for pid,started in owned.items() if current.get(pid) == started}
        if pending:
            time.sleep(.05)
    current = scan()
    for pid, started in pending.items():
        if current.get(pid) != started:
            continue
        try:
            os.kill(pid, signal.SIGKILL)
            print('Projection app cleanup KILL pid={}'.format(pid), flush=True)
        except ProcessLookupError:
            pass


class DisplayPipeline:
    def __init__(self,width=1920,height=720,fps=30,encoded_width=None,encoded_height=None):
        self.width,self.height,self.fps=width,height,fps
        self.encoded_width = encoded_width or width
        self.encoded_height = encoded_height or height
        self.processes=[]
        self.logs=[]
        self.ui=None
        self.comp=None
        self.fd=None
        self.lock_fd=None
        self.fifo=os.path.join(RUNTIME_DIR,'sailplay-display-{}.h264'.format(os.getpid()))

    def launch(self,name,command):
        from .runtime_logging import ProcessOutput
        # Keep su and its child in our process group for complete teardown.
        command = 'exec env SAILPLAY_DISPLAY_PIPELINE=' + self.fifo + ' ' + command
        process=subprocess.Popen(['su','defaultuser','-s','/bin/sh','--session-command',command],
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,start_new_session=True)
        self.processes.append(process)
        self.logs.append(ProcessOutput(name, process.stdout, process.pid))
        print('DISPLAY child started component={} pid={} command={}'.format(name,process.pid,command),flush=True)
        return process

    def start(self,stop=None,*,display=None):
        # BusyBox pgrep -x matches argv, not the short executable name.
        # Serialize startup too: the compositor socket can appear before the
        # process check and a second compositor truncates the shared framebuffer.
        self.lock_fd=os.open('/run/sailplay-display.lock',os.O_CREAT|os.O_RDWR,0o600)
        try:
            fcntl.flock(self.lock_fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.lock_fd)
            self.lock_fd=None
            raise RuntimeError('existing display pipeline active')
        compositors = subprocess.run(['pgrep','-f',r'(^|/)imira-comp( |$)'],
                                     stdout=subprocess.PIPE, text=True)
        owned_workers = projected_apps(workers=True)
        if compositors.returncode == 0 and any(int(pid) not in owned_workers
                                               for pid in compositors.stdout.split()):
            os.close(self.lock_fd)
            self.lock_fd=None
            raise RuntimeError('existing compositor active; refusing conflicting display pipeline')
        # Recover workers that PAM moved outside the service's systemd cgroup.
        stop_projected_apps()
        stop_projected_apps(workers=True)
        if not os.path.exists('/run/display/wayland-0'):
            raise RuntimeError('lipstick display unavailable')
        if display is not None:
            from .displaysettings import publish_display
            publish_display(display)
        _, gid = ensure_runtime_dir()
        if os.path.lexists(self.fifo):
            old = os.lstat(self.fifo)
            if not stat.S_ISFIFO(old.st_mode) or old.st_uid != os.geteuid():
                raise RuntimeError('unsafe display FIFO path')
            os.unlink(self.fifo)
        os.mkfifo(self.fifo,0o620)
        if gid >= 0:
            os.chown(self.fifo,os.geteuid(),gid)
        os.chmod(self.fifo,0o620)
        self.fd=os.open(self.fifo,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
        comp=self.comp=self.launch('comp','env XDG_RUNTIME_DIR=/run/user/100000 WAYLAND_DISPLAY=../../display/wayland-0 '
                         '/opt/sailplay/imira-comp --width {} --height {} --fps {}'.format(self.width,self.height,self.fps))
        deadline=time.monotonic()+8
        while not os.path.exists('/run/user/100000/imira-comp-0'):
            if stop is not None and stop.is_set():
                raise InterruptedError('projection startup stopped')
            if comp.poll() is not None or time.monotonic()>deadline:
                raise RuntimeError('virtual compositor failed to start')
            time.sleep(.1)
        keyboard=self.launch('keyboard','env XDG_RUNTIME_DIR=/run/user/100000 '
                    'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/100000/dbus/user_bus_socket '
                    'python3 /opt/sailplay/scripts/keyboard-server.py')
        deadline=time.monotonic()+8
        while not os.path.exists('/run/user/100000/sailplay-maliit/socket'):
            if stop is not None and stop.is_set():
                raise InterruptedError('projection startup stopped')
            if keyboard.poll() is not None or time.monotonic()>deadline:
                raise RuntimeError('private keyboard failed to start')
            time.sleep(.1)
        self.ui=self.launch('carui','env XDG_RUNTIME_DIR=/run/user/100000 '
                    'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/100000/dbus/user_bus_socket '
                    'QT_IM_MODULE=Maliit MALIIT_SERVER_ADDRESS=unix:path=/run/user/100000/sailplay-maliit/socket '
                    'QT_QPA_PLATFORM=wayland '
                    'WAYLAND_DISPLAY=imira-comp-0 /opt/sailplay/carui/carui /opt/sailplay/carui/main.qml {} {}'.format(self.width,self.height))
        try:
            from .session import selected_video_encoder
            encoder_mode = selected_video_encoder()
        except Exception:
            encoder_mode = 'auto'
        self.codec = os.environ.get('SAILPLAY_ACTIVE_VIDEO_CODEC', 'h264')
        if self.codec not in ('h264', 'hevc'):
            self.codec = 'h264'
        self.capture=self.launch('capture','env XDG_RUNTIME_DIR=/run/user/100000 /opt/sailplay/sailplay-capture '
                    '--input shm --encoder {} --codec {} --out '.format(encoder_mode, self.codec)+self.fifo+' --width {} --height {} --fps {} --bitrate {}'.format(
                        self.encoded_width,self.encoded_height,self.fps,4000000*self.fps//30))
        print('Sailife virtual UI/capture started; dedicated projection FIFO',flush=True)
        return self

    def check_health(self):
        for name,process in (('compositor',self.comp),('carui',self.ui)):
            if process is not None and process.poll() is not None:
                raise RuntimeError('{} exited status={}; rebuilding display session'.format(name,process.returncode))

    def request_keyframe(self):
        # su remains as a parent; never signal the entire group, which would
        # also terminate su. Validate the executable and this pipeline's FIFO.
        parent = self.capture.pid
        if not os.path.exists('/proc/{}'.format(parent)):
            raise RuntimeError('capture process exited before keyframe request')
        candidates = [parent] + child_pids(parent)
        for pid in candidates:
            try:
                executable = os.readlink('/proc/{}/exe'.format(pid))
                if executable != '/opt/sailplay/sailplay-capture':
                    continue
                with open('/proc/{}/cmdline'.format(pid), 'rb') as source:
                    arguments = source.read().split(b'\0')
                if self.fifo.encode() in arguments:
                    os.kill(pid, signal.SIGUSR1)
                    return
            except FileNotFoundError:
                continue
        raise RuntimeError('owned capture process not found for keyframe request')

    def drain(self,max_bytes=8*1024*1024,max_seconds=0.25):
        """Discard stale buffered H.264 bytes from the capture FIFO without blocking."""
        if self.fd is None:
            return 0
        drained=0
        deadline=time.monotonic()+max_seconds
        while drained<max_bytes and time.monotonic()<deadline:
            ready,_,_=select.select([self.fd],[],[],0)
            if not ready:
                break
            data=os.read(self.fd,65536)
            if not data:
                break
            drained+=len(data)
        return drained

    def frames(self,seconds):
        parser=AnnexBFrames(codec=getattr(self, 'codec', 'h264'))
        deadline=time.monotonic()+seconds if seconds else float('inf')
        last_data=time.monotonic()
        while time.monotonic()<deadline:
            self.check_health()
            if self.capture.poll() is not None:
                raise RuntimeError('capture exited')
            ready,_,_=select.select([self.fd],[],[],.2)
            if ready:
                data=os.read(self.fd,65536)
                if not data:
                    time.sleep(.02)
                    continue
                last_data=time.monotonic()
                for frame in parser.feed(data):
                    yield parser.config(),frame
            if time.monotonic()-last_data>8:
                raise TimeoutError('capture produced no frames')

    def close(self):
        # Keep compositor and session bus alive for Qt/location teardown first.
        if self.comp is not None and self.lock_fd is not None:
            stop_projected_apps()
            stop_projected_apps(workers=True)
        for process in reversed(self.processes):
            try:
                os.killpg(process.pid,signal.SIGTERM)
            except ProcessLookupError:
                pass
        time.sleep(.3)
        for process in reversed(self.processes):
            try:
                os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        self.processes = []
        self.comp = self.ui = self.capture = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        for log in self.logs:
            log.close()
        self.logs = []
        if os.path.exists(self.fifo):
            os.unlink(self.fifo)
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd=None
