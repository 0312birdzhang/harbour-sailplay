"""48 kHz stereo playback over CarPlay's encrypted RTP audio stream."""
import array
import configparser
import logging
import os
import select
import signal
import socket
import struct
import subprocess
import threading
import time
from . import crypto
from .airplaytiming import ntp_epoch_offset, ntp_timestamp
from .nativecrypto import NativeChaCha
from .qos import DSCP_CS4_TOS, apply_dscp

# Receiver protocol compatibility build, not the Sailfish OS release.
# The HSAE receiver compares 13A1 against this %d%c%d value to choose
# timestamp+SSRC (8-byte) RTP AAD. "5.2" compares older and selects 12-byte AAD.
AUDIO_COMPAT_BUILD = '21A329'
# 24A1 is an experimental iOS 27 compatibility identity, not a verified release.
IOS_COMPAT_BUILDS = {9: '13A344', 17: AUDIO_COMPAT_BUILD, 27: '24A1'}


def audio_compat_build(path='/home/defaultuser/.config/sailplay/projection.ini'):
    override = os.environ.get('SAILPLAY_OS_BUILD')
    if override in IOS_COMPAT_BUILDS.values():
        return override
    settings = configparser.ConfigParser()
    try:
        settings.read(path)
        version = settings.getint('CarPlay', 'iosVersion', fallback=17)
        return IOS_COMPAT_BUILDS.get(version, AUDIO_COMPAT_BUILD)
    except (OSError, ValueError, configparser.Error):
        return AUDIO_COMPAT_BUILD


def audio_sync_packet(seq, current_ts, next_ts, timestamp_ns, first=False, epoch_offset_secs=0):
    """Build a 20-byte AirPlay RTCP audio sync packet (PT=84, M=1 -> 0xD4, length=4)."""
    del seq  # Retained in signature for backwards compatibility; RTCP length is always 4 (20 bytes).
    ntp_val = ntp_timestamp(timestamp_ns, epoch_offset_secs)
    return struct.pack('>BBHIQI',
                       0x90 if first else 0x80,
                       0xd4,
                       0x0004,
                       current_ts & 0xffffffff,
                       ntp_val,
                       next_ts & 0xffffffff)


def audio_retransmit_miss_packet(seq):
    """Build an 8-byte RTCP 0xD6 futile/miss response carrying the requested sequence number."""
    return struct.pack('>BBHHH', 0x80, 0xd6, 1, seq & 0xffff, 0)


def audio_latency_ms(info, stream_type, audio_type='media', default_ms=200):
    """Resolve output latency in ms from /info.audioLatencies, avoiding 0ms queue bugs."""
    latencies = info.get('audioLatencies') if isinstance(info, dict) else None
    if isinstance(latencies, list):
        for entry in latencies:
            if not isinstance(entry, dict):
                continue
            try:
                if int(entry.get('type', -1)) != int(stream_type):
                    continue
            except (TypeError, ValueError):
                continue
            entry_role = entry.get('audioType')
            if entry_role is not None and isinstance(entry_role, str) and entry_role.lower() != audio_type.lower():
                continue
            raw_us = entry.get('outputLatencyMicros')
            if isinstance(raw_us, (int, float)) and raw_us > 0:
                ms = int(round(raw_us / 1000.0))
                if ms > 0:
                    return ms
    return default_ms


def media_latency_ms(info, aac):
    """Latency announced for the main media stream.

    Head units may declare the output latency of their own hardware (12 ms on
    a Marelli unit), which is far less than the buffering the sender needs:
    announcing it gives choppy audio. Never go below the value used before
    the declared latency was read.
    """
    declared = audio_latency_ms(info, 102 if aac else 100, 'media', default_ms=1000 if aac else 200)
    return max(declared, 1000 if aac else 100)


def parse_retransmit_request(packet):
    """Parse an AirPlay RTCP 0xD5/0xD6 retransmit request and return seq, or None."""
    if not packet or len(packet) < 8:
        return None
    if (packet[0] & 0xc0) != 0x80 or packet[1] not in (0xd5, 0xd6):
        return None
    return struct.unpack('>H', packet[4:6])[0]


class ResendCache:
    """Fixed-size ring buffer of sealed RTP audio packets keyed by 16-bit seq."""

    def __init__(self, capacity=512):
        self._capacity = capacity
        self._slots = [None] * capacity
        self._lock = threading.Lock()

    def put(self, seq, packet):
        seq &= 0xffff
        with self._lock:
            self._slots[seq % self._capacity] = (seq, packet)

    def get(self, seq):
        seq &= 0xffff
        with self._lock:
            entry = self._slots[seq % self._capacity]
            if entry is not None and entry[0] == seq:
                return entry[1]
            return None

    def clear(self):
        with self._lock:
            self._slots = [None] * self._capacity


class AudioEncoder:
    def __init__(self,shared,stream_id):
        key=crypto.hkdf_sha512(shared,('DataStream-Salt'+str(stream_id)).encode(),b'DataStream-Output-Encryption-Key',32)
        self.cipher=NativeChaCha(key);self.counter=0;self.sequence=0;self.timestamp=0;self.marker_pending=True
    def packet(self,pcm_le):
        if len(pcm_le)%4:raise ValueError('unaligned stereo PCM')
        pcm=array.array('h');pcm.frombytes(pcm_le)
        if __import__('sys').byteorder=='little':pcm.byteswap()
        return self.encoded_packet(pcm.tobytes(),100,len(pcm_le)//4)
    def encoded_packet(self,data,payload_type=102,samples=1024):
        pt_byte=payload_type | (0x80 if self.marker_pending else 0)
        self.marker_pending=False
        header=struct.pack('>BBHII',128,pt_byte,self.sequence,self.timestamp,0)
        nonce=self.counter.to_bytes(8,'little')
        payload=self.cipher.seal(bytes(4)+nonce,data,header[4:12])
        self.sequence=(self.sequence+1)&65535;self.timestamp=(self.timestamp+samples)&0xffffffff;self.counter+=1
        return header+payload+nonce


def select_audio_format_mask(info, raw_type, audio_type='media', direction='output'):
    """Select audio format bitmask per 24A446 capability-selection rules (spec 12).

    Scans info['audioFormats'] in order for entries matching raw_type:
    - Stops at the first entry with missing/non-str audioType or exact audioType
      match, even if its mask is 0 (never merges multiple entries).
    - Tracks the latest preceding 'default' entry mask (0 also overwrites).
    - Falls back to that preceding default mask only when selected mask is 0
      and info['manufacturer'] starts with 'Apple'.
    Returns (mask, used_fallback).
    """
    formats = info.get('audioFormats')
    if not isinstance(formats, list):
        return 0, False
    key = 'audioInputFormats' if direction == 'input' else 'audioOutputFormats'
    manufacturer = info.get('manufacturer')
    is_apple = isinstance(manufacturer, str) and manufacturer.startswith('Apple')
    prior_default = 0
    selected = 0
    matched = False
    used_fallback = False

    for entry in formats:
        if not isinstance(entry, dict):
            continue
        try:
            entry_type = int(entry.get('type', -1))
        except (TypeError, ValueError):
            continue
        if entry_type != raw_type:
            continue
        entry_audio_type = entry.get('audioType')
        try:
            mask = int(entry.get(key, 0) or 0)
        except (TypeError, ValueError):
            mask = 0
        if not isinstance(entry_audio_type, str):
            selected = mask
            matched = True
            used_fallback = True
            break
        if entry_audio_type == audio_type:
            selected = mask
            matched = True
            break
        if entry_audio_type == 'default':
            prior_default = mask

    if (not matched or selected == 0) and prior_default != 0 and is_apple:
        return prior_default, True
    return selected, used_fallback


class AudioSender:
    def __init__(self,client,shared,info,epoch_offset_secs=None):
        aac_mask, _ = select_audio_format_mask(info, 102, 'media', 'output')
        pcm_mask, _ = select_audio_format_mask(info, 100, 'media', 'output')
        try:
            from .session import selected_audio_format
            pref = selected_audio_format()
        except Exception:
            pref = 'auto'
        if pref == 'pcm' and (pcm_mask & 32768):
            self.aac, self.sample_rate, self.audio_format = False, 48000, 32768
        elif pref == 'pcm' and (pcm_mask & 2048):
            self.aac, self.sample_rate, self.audio_format = False, 44100, 2048
        elif aac_mask & 8388608:
            self.aac, self.sample_rate, self.audio_format = True, 48000, 8388608
        elif aac_mask & 4194304:
            self.aac, self.sample_rate, self.audio_format = True, 44100, 4194304
        elif pcm_mask & 32768:
            self.aac, self.sample_rate, self.audio_format = False, 48000, 32768
        elif pcm_mask & 2048:
            self.aac, self.sample_rate, self.audio_format = False, 44100, 2048
        else:
            raise ValueError('HU does not advertise PCM or AAC-LC 48000/44100 stereo on main audio')
        self.aac_capture = None
        tcp=client.sock.sock
        self.sock=socket.socket(tcp.family,socket.SOCK_DGRAM)
        self.control=None
        self.control_thread=None
        self.sync_sock=None
        self.sync_thread=None
        self.resend_cache=ResendCache()
        self.epoch_offset_secs=ntp_epoch_offset() if epoch_offset_secs is None else epoch_offset_secs
        try:
            local=list(tcp.getsockname());local[1]=0;self.sock.bind(tuple(local));self.sock.settimeout(.5)
            apply_dscp(self.sock, DSCP_CS4_TOS)
            self.control=socket.socket(tcp.family,socket.SOCK_DGRAM);self.control.bind(tuple(local));self.control.settimeout(.5)
            apply_dscp(self.control, DSCP_CS4_TOS)
            self.stream_id=int.from_bytes(os.urandom(7),'big') or 1
            self.encoder=AudioEncoder(shared,self.stream_id)
        except Exception:
            self.sock.close()
            if self.control is not None:self.control.close()
            raise
        self.torn_down=False
        self.stop=threading.Event();self.thread=None;self.process=None;self.log=None
        self.gain=1.0
        self.receiver_info=info
        self.shared=shared;self.send_lock=threading.Lock()
    def description(self):
        kind = 102 if self.aac else 100
        latency = media_latency_ms(self.receiver_info, self.aac)
        return {'type':kind,'streamConnectionID':self.stream_id,'audioFormat':self.audio_format,'audioType':'media',
                'audioLatencyMs':latency,'ct':4 if self.aac else 1,'sr':self.sample_rate,'ch':2,'input':False,'controlPort':self.control.getsockname()[1],
                'spf':1024 if self.aac else 352}
    def _start_control_reader(self):
        def run_control():
            resends = 0
            while not self.stop.is_set():
                try:
                    data, peer = self.control.recvfrom(256)
                except socket.timeout:
                    continue
                except OSError:
                    return
                seq = parse_retransmit_request(data)
                if seq is None:
                    continue
                cached = self.resend_cache.get(seq)
                if cached is None:
                    try:
                        self.control.sendto(audio_retransmit_miss_packet(seq), peer)
                    except OSError:
                        pass
                    continue
                with self.send_lock:
                    if not self.torn_down:
                        try:
                            self.sock.send(cached)
                            resends += 1
                            if resends <= 5 or resends % 50 == 0:
                                print('Audio RTCP resend seq={} total={}'.format(seq, resends), flush=True)
                        except OSError:
                            pass
        self.control_thread = threading.Thread(target=run_control, daemon=True)
        self.control_thread.start()
    def _start_sync(self,peer,control_port):
        if not control_port or int(control_port) <= 0:
            return
        try:
            sock = socket.socket(self.sock.family, socket.SOCK_DGRAM)
            dest = list(peer); dest[1] = int(control_port)
            sock.connect(tuple(dest))
        except OSError as error:
            print('Audio RTCP sync socket failed: {}'.format(error), flush=True)
            return
        self.sync_sock = sock
        self._sync_first = True
        self._sync_control_port = int(control_port)
        spf = 1024 if self.aac else 352
        def run_sync():
            seq = 0
            while not self.stop.is_set():
                try:
                    with self.send_lock:
                        torn_down = self.torn_down
                        next_ts = self.encoder.timestamp
                        first = self._sync_first
                        sync_sock = self.sync_sock
                        ctrl_port = self._sync_control_port
                    if not torn_down and sync_sock is not None:
                        current_ts = max(0, next_ts - spf)
                        pkt = audio_sync_packet(seq, current_ts, next_ts, time.monotonic_ns(),
                                                first=first, epoch_offset_secs=self.epoch_offset_secs)
                        sync_sock.send(pkt)
                        if first:
                            print('Audio RTCP 0xD4 sync started controlPort={} ts={}->{}'.format(
                                ctrl_port, current_ts, next_ts), flush=True)
                            with self.send_lock:
                                self._sync_first = False
                        seq = (seq + 1) & 0xffff
                except OSError as error:
                    if not self.stop.is_set():
                        print('Audio RTCP 0xD4 sync stopped: {}'.format(error), flush=True)
                    return
                if self.stop.wait(1.0):
                    return
        self.sync_thread = threading.Thread(target=run_sync, daemon=True)
        self.sync_thread.start()
    def start(self,response,peer):
        if int(response.get('streamConnectionID',self.stream_id))!=self.stream_id:raise ValueError('audio stream ID mismatch')
        dest=list(peer);dest[1]=int(response['dataPort']);self.sock.connect(tuple(dest))
        print('Audio negotiated codec={} streamType={} RTPtype={}'.format('AAC-LC' if self.aac else 'PCM',102 if self.aac else 100,102 if self.aac else 100),flush=True)
        print('Audio transport peer={} dataPort={} receiverControlPort={} senderControlPort={} AADbytes=8 streamConnectionID={} receiverStreamConnectionID={}'.format(
            peer[0], response['dataPort'], response.get('controlPort'), self.control.getsockname()[1],
            self.stream_id, response.get('streamConnectionID')), flush=True)
        if self.process is None:self.prepare()
        self.thread=threading.Thread(target=self.run_aac if self.aac else self.run,daemon=True);self.thread.start()
        self._start_control_reader()
        self._start_sync(peer, response.get('controlPort'))
        print('Audio RTP sender started: {} {}Hz stereo encrypted spf={}'.format('AAC-LC' if self.aac else 'PCM',self.sample_rate,1024 if self.aac else 352),flush=True)
    def suspend(self,client):
        """Temporarily tear down the media audio stream so telephony can own main audio."""
        import plistlib
        kind=102 if self.aac else 100
        headers={'Content-Type':'application/x-apple-binary-plist'}
        with self.send_lock:
            if self.torn_down:return True
            status,_,_=client.request('TEARDOWN','/',plistlib.dumps(
                {'streams':[{'type':kind,'streamConnectionID':self.stream_id}]},fmt=plistlib.FMT_BINARY),headers)
            print('Audio suspend TEARDOWN status={}'.format(status),flush=True)
            self.torn_down=status==200
            return self.torn_down

    def reopen(self,client,peer):
        """Replace the receiver's audio stream, keeping the capture running.

        A Marelli CARLINE unit stops rendering main audio after it borrowed
        the resource for a phone call: RTP keeps flowing, but the sample
        clock it reports in /feedback jumps and then stays frozen. It plays
        again when given a fresh stream once it hands audio back.

        Returns False when the receiver refuses the new stream. If the old one
        was already torn down by then, nothing is sent to it any more and the
        next call goes straight to SETUP: the caller must retry or recover.
        """
        import plistlib
        from .qos import apply_dscp, DSCP_CS4_TOS
        kind=102 if self.aac else 100
        headers={'Content-Type':'application/x-apple-binary-plist'}
        with self.send_lock:
            if self.stop.is_set():return False
            if not self.torn_down:
                status,_,_=client.request('TEARDOWN','/',plistlib.dumps(
                    {'streams':[{'type':kind,'streamConnectionID':self.stream_id}]},fmt=plistlib.FMT_BINARY),headers)
                print('Audio reopen TEARDOWN status={}'.format(status),flush=True)
                # From here the receiver has no stream for our packets.
                self.torn_down=status==200
            stream_id=int.from_bytes(os.urandom(7),'big') or 1
            description=dict(self.description(),streamConnectionID=stream_id)
            status,_,body=client.request('SETUP','/setup',plistlib.dumps({'streams':[description]},fmt=plistlib.FMT_BINARY),headers)
            print('Audio reopen SETUP status={}'.format(status),flush=True)
            if status!=200:return False
            response=next(s for s in plistlib.loads(body)['streams'] if s['type']==kind)
            old=self.sock
            sock=socket.socket(old.family,socket.SOCK_DGRAM)
            try:
                apply_dscp(sock, DSCP_CS4_TOS)
                local=list(old.getsockname());local[1]=0;sock.bind(tuple(local));sock.settimeout(.5)
                dest=list(peer);dest[1]=int(response['dataPort']);sock.connect(tuple(dest))
            except Exception:
                sock.close()
                raise
            new_ctrl_port = response.get('controlPort')
            if new_ctrl_port and self.sync_sock is not None:
                try:
                    sync_dest = list(peer); sync_dest[1] = int(new_ctrl_port)
                    self.sync_sock.connect(tuple(sync_dest))
                    self._sync_control_port = int(new_ctrl_port)
                except OSError:
                    pass
            self._sync_first = True
            self.stream_id=stream_id;self.encoder=AudioEncoder(self.shared,stream_id);self.sock=sock
            self.resend_cache.clear()
            self.torn_down=False
            old.close()
            print('Audio reopen complete dataPort={} streamConnectionID={}'.format(response['dataPort'],stream_id),flush=True)
            return True
    def prepare(self,timeout=10,warmup=1.0):
        """Wait for actual PCM before the receiver starts its audio resource."""
        if self.process is not None:return
        started=time.monotonic()
        print('Audio preparation started codec={} warmupSeconds={} timeoutSeconds={}'.format(
            'AAC-LC' if self.aac else 'PCM',warmup,timeout),flush=True)
        avoid_diplay_audio_loop(self.receiver_info)
        if self.stop.is_set():return
        from .runtime_logging import ProcessOutput
        self.process=subprocess.Popen(['su','defaultuser','-s','/bin/sh','-c',
          'exec env XDG_RUNTIME_DIR=/run/user/100000 python3 /opt/sailplay/scripts/pulse-capture.py'],
          stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
        self.log=ProcessOutput('audio-capture',self.process.stderr,self.process.pid)
        print('Audio capture process started pid={} elapsedMs={:.1f}'.format(
            self.process.pid,(time.monotonic()-started)*1000),flush=True)
        if self.aac:
            from .aac import AacCapture
            self.aac_capture=AacCapture(self.process.stdout,self.stop,lambda:self.gain,sample_rate=self.sample_rate)
            while not self.stop.is_set():
                self.initial_aac=self.aac_capture.reader.frame(max(.1,timeout-(time.monotonic()-started)))
                if time.monotonic()-started>=warmup:break
            if self.stop.is_set():return
            print('AAC capture/encoder ready elapsedMs={:.1f} bytes={}'.format((time.monotonic()-started)*1000,len(self.initial_aac)),flush=True)
            return
        self.initial_pcm=b''
        while not self.stop.is_set():
            now=time.monotonic()
            remaining=timeout-(now-started)
            if remaining<=0:raise TimeoutError('audio capture did not become ready')
            ready,_,_=select.select([self.process.stdout],[],[],min(.2,remaining))
            if not ready:continue
            data=os.read(self.process.stdout.fileno(),16384)
            if not data:raise EOFError('audio capture ended before ready')
            now=time.monotonic()
            # Discard warm-up PCM; retain only one fresh packet, never seconds
            # of old playback while Bluetooth profiles and PA routes settle.
            self.initial_pcm=(self.initial_pcm+data)[-1408:]
            if now-started>=warmup and len(self.initial_pcm)==1408:break
        print('Audio capture ready elapsedMs={:.1f} bufferedFrames={}'.format(
            (time.monotonic()-started)*1000,len(self.initial_pcm)//4),flush=True)

    def _send_packet(self,build_packet):
        with self.send_lock:
            if self.torn_down:return 'skipped'
            seq = self.encoder.sequence
            packet=build_packet()
            self.resend_cache.put(seq, packet)
            try:
                self.sock.send(packet)
            except (TimeoutError,BlockingIOError):
                return 'timeout'
            return 'sent'

    def run(self):
        buf=getattr(self,'initial_pcm',b'');count=0;deadline=time.monotonic();last=time.monotonic();peak=0;capture_peak=0
        last_read=last;last_send=None;read_gap=send_gap=0;resets=0;send_timeouts=0;consecutive_timeouts=0
        ratecv_state=None
        raw_tail=b''
        if self.sample_rate != 48000 and buf:
            import audioop
            aligned = len(buf) - (len(buf) % 4)
            raw_tail = buf[aligned:]
            buf, ratecv_state = (audioop.ratecv(buf[:aligned], 2, 2, 48000, self.sample_rate, None)
                                 if aligned else (b'', None))
        try:
            while not self.stop.is_set():
                if len(buf)<1408:
                    ready,_,_=select.select([self.process.stdout],[],[],.2)
                    if not ready:continue
                    data=os.read(self.process.stdout.fileno(),16384)
                    if not data:raise EOFError('playback capture ended')
                    now=time.monotonic();read_gap=max(read_gap,now-last_read);last_read=now
                    if self.sample_rate != 48000:
                        import audioop
                        combined = raw_tail + data
                        aligned = len(combined) - (len(combined) % 4)
                        raw_tail = combined[aligned:]
                        if not aligned:
                            continue
                        data, ratecv_state = audioop.ratecv(combined[:aligned], 2, 2, 48000, self.sample_rate, ratecv_state)
                    buf+=data
                while len(buf)>=1408 and not self.stop.is_set():
                    chunk,buf=buf[:1408],buf[1408:]
                    samples=array.array('h');samples.frombytes(chunk)
                    capture_peak=max(capture_peak,max(map(abs,samples),default=0))
                    gain=self.gain
                    if gain!=1:
                        samples=array.array('h',(max(-32768,min(32767,int(sample*gain))) for sample in samples))
                        chunk=samples.tobytes()
                    peak=max(peak,max(map(abs,samples),default=0))
                    now=time.monotonic()
                    if deadline<now-.1:deadline=now;resets+=1
                    if self.stop.wait(max(0,deadline-now)):break
                    outcome=self._send_packet(lambda:self.encoder.packet(chunk))
                    if outcome=='timeout':
                        send_timeouts+=1;consecutive_timeouts+=1
                        if consecutive_timeouts==1:print('Audio UDP send timed out; dropping packet and continuing',flush=True)
                        if consecutive_timeouts>=20:raise TimeoutError('audio UDP send stalled')
                    else:
                        consecutive_timeouts=0
                    sent=time.monotonic()
                    if last_send is not None:send_gap=max(send_gap,sent-last_send)
                    last_send=sent;deadline+=352/self.sample_rate;count+=1
                    if time.monotonic()-last>=10:
                        print('Audio RTP packets={} peak={} capturePeak={} senderGain={} captureGapMs={:.1f} sendGapMs={:.1f} pacingResets={} bufferedFrames={} sendTimeouts={}'.format(
                            count,peak,capture_peak,gain,read_gap*1000,send_gap*1000,resets,len(buf)//4,send_timeouts),flush=True)
                        last=time.monotonic();peak=capture_peak=0;read_gap=send_gap=0;resets=0;send_timeouts=0
        except Exception as error:
            if not self.stop.is_set():print('Audio sender failed: '+type(error).__name__,flush=True)
            self.stop.set()
    def run_aac(self):
        count=0;last=time.monotonic();deadline=last;previous=None;gap=0;send_timeouts=0;consecutive_timeouts=0
        try:
            frame=self.initial_aac
            while not self.stop.is_set():
                if self.aac_capture.error:raise self.aac_capture.error
                now=time.monotonic()
                if deadline<now-.1:deadline=now
                if self.stop.wait(max(0,deadline-now)):break
                outcome=self._send_packet(lambda:self.encoder.encoded_packet(frame))
                if outcome=='timeout':
                    send_timeouts+=1;consecutive_timeouts+=1
                    if consecutive_timeouts==1:print('AAC UDP send timed out; dropping packet and continuing',flush=True)
                    if consecutive_timeouts>=20:raise TimeoutError('AAC UDP send stalled')
                else:
                    consecutive_timeouts=0
                sent=time.monotonic()
                if previous is not None:gap=max(gap,sent-previous)
                previous=sent;deadline+=1024/self.sample_rate;count+=1
                if sent-last>=10:
                    print('Audio AAC RTP packets={} capturePeak={} senderGain={} sendGapMs={:.1f} framesPerPacket=1024 RTPtype=102 silenceFrames={} droppedFrames={} sendTimeouts={}'.format(count,self.aac_capture.peak,self.gain,gap*1000,self.aac_capture.underrun_frames,self.aac_capture.dropped_frames,send_timeouts),flush=True)
                    last=sent;gap=0;self.aac_capture.peak=0;send_timeouts=0
                frame=self.aac_capture.reader.frame()
        except Exception as error:
            if not self.stop.is_set():print('AAC sender failed: {} {}'.format(type(error).__name__,error),flush=True)
            self.stop.set()

    def close(self):
        self.stop.set()
        if self.aac_capture:self.aac_capture.close()
        if self.process:
            try:os.killpg(self.process.pid,signal.SIGTERM)
            except ProcessLookupError:pass
            # Closing the reader also releases a helper blocked writing PCM.
            if self.thread:self.thread.join(1)
            self.process.stdout.close()
            try:self.process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid,signal.SIGKILL);self.process.wait()
            if self.log is None:self.process.stderr.close()
        with self.send_lock:
            self.torn_down=True
            self.sock.close()
        if self.sync_thread:self.sync_thread.join(1)
        if self.sync_sock:self.sync_sock.close()
        if self.control_thread:self.control_thread.join(1)
        self.control.close()
        if self.log:self.log.close()


def avoid_diplay_audio_loop(info):
    """Android receivers can route decoded media back to Sailfish's A2DP sink."""
    if str(info.get('model','')).lower() != 'diplay':
        return
    from .bluezadapter import previous_head_unit, authenticated_head_unit
    device=previous_head_unit()
    if not authenticated_head_unit(device):
        print('DiPlay audio loop guard skipped: no authenticated Bluetooth target',flush=True)
        return
    try:
        import dbus
        bus=dbus.SystemBus()
        obj=bus.get_object('org.bluez',device)
        props=dbus.Interface(obj,'org.freedesktop.DBus.Properties').GetAll('org.bluez.Device1')
        source='0000110a-0000-1000-8000-00805f9b34fb'
        if props.get('Connected') and source in list(map(str,props.get('UUIDs',[]))):
            dbus.Interface(obj,'org.bluez.Device1').DisconnectProfile(source,timeout=10)
            print('DiPlay A2DP audio return disconnected; CarPlay transport retained',flush=True)
    except Exception as error:
        print('DiPlay audio loop guard failed: {}'.format(type(error).__name__),flush=True)
