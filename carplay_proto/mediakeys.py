"""Consumer-page HID media keys and session-owned player control."""
import os
import queue
import subprocess
import threading
import time

ACTIONS={
    (12,0xb0):'Play',(12,0xb1):'Pause',(12,0xb5):'Next',(12,0xb6):'Previous',(12,0xb7):'Pause',(12,0xcd):'PlayPause',
    # Telephony page (0x0B): steering-wheel phone / hook / drop / mute keys.
    (11,0x20):'PhoneButton',(11,0x21):'PhoneButton',(11,0x26):'PhoneHangup',(11,0x2f):'PhoneMute',
}
MARKER='/run/sailplay-media-active'

def consumer_layout(descriptor):
    page=size=count=report=minimum=0;usages=[];low=high=None;offsets={};layouts={};stack=[];i=0
    while i<len(descriptor):
        prefix=descriptor[i];i+=1
        if prefix==254:
            if i+2>len(descriptor):raise ValueError('truncated HID long item')
            n=descriptor[i];i+=2+n;continue
        n=(0,1,2,4)[prefix&3]
        if i+n>len(descriptor):raise ValueError('truncated HID item')
        value=int.from_bytes(descriptor[i:i+n],'little');i+=n
        kind=(prefix>>2)&3;tag=prefix>>4
        if kind==1:
            if tag==0:page=value
            elif tag==1:minimum=value
            elif tag==7:size=value
            elif tag==8:report=value
            elif tag==9:count=value
            elif tag==10:stack.append((page,size,count,report,minimum))
            elif tag==11:page,size,count,report,minimum=stack.pop()
        elif kind==2:
            if tag==0:usages.append((page,value))
            elif tag==1:low=value
            elif tag==2:high=value
        elif kind==0:
            if tag==8:
                if size>32 or count>256:raise ValueError('oversized HID media field')
                offset=offsets.get(report,0)
                if low is not None and high is not None:usages.extend((page,u) for u in range(low,min(high,low+255)+1))
                if not value&1 and any((pg,u) in ACTIONS for pg,u in usages):
                    layouts.setdefault(report,[]).append((offset,size,count,bool(value&2),minimum,tuple(usages)))
                offsets[report]=offset+size*count
            usages=[];low=high=None
    return layouts

def pressed_usages(layouts,data):
    report=data[0] if 0 not in layouts and data else 0
    if report not in layouts:raise ValueError('unknown media report')
    body=data[1:] if report else data;bits=int.from_bytes(body,'little');pressed=set()
    for offset,size,count,variable,minimum,usages in layouts[report]:
        if offset+size*count>len(body)*8:raise ValueError('short media report')
        for index in range(count):
            value=(bits>>(offset+size*index))&((1<<size)-1)
            if not variable and minimum == 0 and value == 0:
                continue
            usage=usages[min(index,len(usages)-1)] if variable else usages[value-minimum] if 0<=value-minimum<len(usages) else None
            if usage and usage in ACTIONS and (not variable or value):pressed.add(usage)
    return pressed

class MediaKeys:
    def __init__(self,devices):
        self.layouts={};self.pressed={};self.active=False;self.last_resumed_at=0.0
        for device in devices:
            try:layout=consumer_layout(bytes(device.get('hidDescriptor',b'')))
            except (ValueError,IndexError):continue
            if layout:self.layouts[str(device['uuid'])]=layout
        self.pending=queue.Queue(16);self.stop=threading.Event()
        self.thread=threading.Thread(target=self.run,daemon=True);self.thread.start()
        print('Media HID channels={}'.format(sorted(self.layouts)),flush=True)
    def call(self,action):
        try:
            result=subprocess.run(['su','defaultuser','-s','/bin/sh','-c',
                'exec env XDG_RUNTIME_DIR=/run/user/100000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/100000/dbus/user_bus_socket python3 /opt/sailplay/scripts/media-control.py '+action],
                stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=4,universal_newlines=True)
            print('Media control {} exit={} {}'.format(action,result.returncode,result.stdout.strip()[:500]),flush=True)
            return result.returncode == 0 and any(token in result.stdout for token in (' delivered to ', 'already playing', 'resume skipped'))
        except Exception as error:print('Media control failed {} {}'.format(action,type(error).__name__),flush=True)
        return False
    def command(self,value):
        key=str(value.get('uuid'))
        if value.get('type')!='hidSendReport' or key not in self.layouts:return False
        data=bytes(value.get('hidReport',b''));now=pressed_usages(self.layouts[key],data)
        for usage in sorted(now-self.pressed.get(key,set())):
            action=ACTIONS[usage]
            print('Media HID uuid={} report={} page=0x{:x} usage=0x{:x} action={}'.format(key,data.hex(),usage[0],usage[1],action),flush=True)
            try:self.pending.put_nowait(action)
            except queue.Full:print('Media control queue full',flush=True)
        self.pressed[key]=now
        return True
    # Some head units declare no AirPlay media HID device and send the
    # steering-wheel keys as an iAP2 HID component instead.
    def iap_start(self,component,descriptor):
        key='iap:{}'.format(component)
        raw=bytes(descriptor)
        try:layout=consumer_layout(raw)
        except (ValueError,IndexError):layout={}
        self.pressed.pop(key,None)
        if layout:self.layouts[key]=layout
        else:self.layouts.pop(key,None)
        print('Media iAP2 HID component={} mediaKeys={} descriptor={}'.format(
            component,bool(layout),raw[:512].hex()),flush=True)
    def iap_stop(self,component):
        key='iap:{}'.format(component)
        self.layouts.pop(key,None);self.pressed.pop(key,None)
    def iap_report(self,component,data):
        raw=bytes(data)
        handled=self.command({'type':'hidSendReport','uuid':'iap:{}'.format(component),'hidReport':raw})
        if not handled:
            count=getattr(self,'_unhandled_iap_reports',0)
            if count<200:
                print('HID iAP2 unhandled report component={} bytes={}'.format(component,raw.hex()),flush=True)
                self._unhandled_iap_reports=count+1
        return handled
    def run(self):
        while not self.stop.is_set():
            try:action=self.pending.get(timeout=.1)
            except queue.Empty:continue
            if self.stop.is_set():continue
            if action == 'ResumePreferred':
                # The background player can register after the audio channel.
                # Retry only until a player accepts Play, never toggle playback.
                for _ in range(15):
                    if self.stop.is_set():break
                    if self.call(action):
                        self.last_resumed_at=time.monotonic()
                        break
                    if self.stop.wait(.5):break
            else:self.call(action)
    def started(self):
        if self.active:return
        self.active=True
        fd=os.open(MARKER,os.O_CREAT|os.O_WRONLY|os.O_TRUNC|os.O_NOFOLLOW,0o600);os.close(fd)
        try:self.pending.put_nowait('ResumePreferred')
        except queue.Full:print('Media control queue full on start',flush=True)
    def close(self):
        self.stop.set();self.thread.join(4.5)
        if self.active:
            if not self.call('PausePlaying') and time.monotonic() - self.last_resumed_at < 3.0:
                time.sleep(0.4)
                self.call('PausePlaying')
            try:os.unlink(MARKER)
            except FileNotFoundError:pass


class TouchpadSwipeTracker:
    """Convert Digitizers Touch Pad (page 0x0D, usage 0x05) swipes into d-pad directions.

    Records touch origin per (device_uuid, report_id), emits at most one
    direction ('up', 'down', 'left', 'right') per contact once movement exceeds
    threshold, and resets on release or explicit screen-ownership reset.
    """

    def __init__(self, threshold=40):
        self.threshold = max(1, int(threshold))
        self._contacts = {}

    def reset(self):
        self._contacts.clear()

    def update(self, device_uuid, report_id, touching, x, y):
        key = (device_uuid, report_id)
        if not touching:
            self._contacts.pop(key, None)
            return None
        state = self._contacts.get(key)
        if state is None:
            self._contacts[key] = {'x0': x, 'y0': y, 'emitted': False}
            return None
        if state['emitted']:
            return None
        dx = x - state['x0']
        dy = y - state['y0']
        if abs(dx) < self.threshold and abs(dy) < self.threshold:
            return None
        state['emitted'] = True
        if abs(dx) >= abs(dy):
            return 'right' if dx > 0 else 'left'
        return 'down' if dy > 0 else 'up'


class PlayPauseDeduplicator:
    """Suppress duplicate combined play/pause (0xCD/0xE2) across AirPlay and iAP2 transports."""

    def __init__(self, window_s=0.18, clock=time.monotonic):
        self.window_s = float(window_s)
        self.clock = clock
        self._last_at = None
        self._last_source = None

    def allow(self, source):
        now = self.clock()
        if (self._last_at is not None
                and source != self._last_source
                and (now - self._last_at) < self.window_s):
            return False
        self._last_at = now
        self._last_source = source
        return True

