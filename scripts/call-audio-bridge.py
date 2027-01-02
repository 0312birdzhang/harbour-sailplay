#!/usr/bin/env python3
"""PulseAudio fallback call audio bridge for Sailplay Wi-Fi AirPlay telephony.

Used on SailfishOS devices without the Android Audio HAL bridge
(`/usr/bin/sailplay-hal-call-audio` + `/usr/lib64/libhardware.so.2`).
"""
import argparse
import os
import signal
import subprocess
import sys
import threading

SOURCE_NAME = 'source.primary_input'
CARD_NAME = 'droid_card.primary'
VOICE_CALL_PORT = 'input-voice_call'
MIC_SINK_NAME = 'sailplay_call_mic'
PA_APP_NAME = 'Sailplay monitor'


def run_pactl(*args):
    try:
        env = dict(os.environ, LC_ALL='C', LANG='C')
        result = subprocess.run(
            ['pactl'] + list(args),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=3, env=env)
        return result.returncode == 0, result.stdout.strip()
    except Exception:
        return False, ''


def active_card_profile(card_name):
    ok, out = run_pactl('list', 'cards')
    if not ok:
        return None
    in_card = False
    for line in out.splitlines():
        stripped = line.strip()
        if stripped.startswith('Name:'):
            in_card = stripped.split(':', 1)[1].strip() == card_name
        elif in_card and stripped.startswith('Active Profile:'):
            return stripped.split(':', 1)[1].strip()
    return None


def active_source_port(source_name):
    ok, out = run_pactl('list', 'sources')
    if not ok:
        return None
    in_source = False
    for line in out.splitlines():
        stripped = line.strip()
        if stripped.startswith('Name:'):
            in_source = stripped.split(':', 1)[1].strip() == source_name
        elif in_source and stripped.startswith('Active Port:'):
            return stripped.split(':', 1)[1].strip()
    return None


def find_voice_call_source():
    """Return (source_name, active_port, has_voice_port, all_sources_summary)."""
    ok, out = run_pactl('list', 'sources')
    if not ok:
        return None, None, False, []
    sources = []
    cur = None
    in_ports = False
    for line in out.splitlines():
        stripped = line.strip()
        if stripped.startswith('Name:'):
            cur = {'name': stripped.split(':', 1)[1].strip(), 'port': None, 'ports': []}
            sources.append(cur)
            in_ports = False
        elif cur is not None:
            if stripped.startswith('Active Port:'):
                cur['port'] = stripped.split(':', 1)[1].strip()
                in_ports = False
            elif stripped.startswith('Ports:'):
                in_ports = True
            elif in_ports and ':' in stripped and not stripped.startswith('Formats:'):
                port_name = stripped.split(':', 1)[0].strip()
                cur['ports'].append(port_name)
            elif not line.startswith('\t\t') and not line.startswith('        '):
                in_ports = False
    summary = ['{}(port={},ports={})'.format(s['name'], s['port'], ','.join(s['ports'])) for s in sources]
    for s in sources:
        if VOICE_CALL_PORT in s['ports']:
            return s['name'], s['port'], True, summary
    for s in sources:
        if 'voice' in s['name'].lower():
            return s['name'], s['port'], False, summary
    return SOURCE_NAME, active_source_port(SOURCE_NAME), False, summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--rate', type=int, default=16000)
    parser.add_argument('--channels', type=int, default=1)
    parser.add_argument('--backend', choices=('pulse',), default='pulse')
    args = parser.parse_args()

    stop = threading.Event()

    def on_signal(signum, frame):
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    prev_profile = active_card_profile(CARD_NAME)
    prev_port = active_source_port(SOURCE_NAME)
    switched_profile = False
    capture_source = SOURCE_NAME
    mic_module = None
    rec_proc = None
    play_proc = None

    try:
        stop.wait(0.25)
        cur_profile = active_card_profile(CARD_NAME)
        capture_source, capture_prev_port, has_voice_port, summary = find_voice_call_source()
        switched_source = None
        switched_prev_port = None
        print('Telephony bridge card_profile={} source={} port={}'.format(
            cur_profile, capture_source, capture_prev_port), file=sys.stderr, flush=True)
        print('Telephony bridge sources: {}'.format(' | '.join(summary)), file=sys.stderr, flush=True)
        if not capture_source:
            capture_source = SOURCE_NAME
            print('Telephony bridge falling back to default source={}'.format(capture_source), file=sys.stderr, flush=True)
        if has_voice_port and capture_prev_port != VOICE_CALL_PORT:
            if run_pactl('set-source-port', capture_source, VOICE_CALL_PORT)[0]:
                switched_source = capture_source
                switched_prev_port = capture_prev_port
                print('Telephony bridge switched {} port {} -> {}'.format(
                    capture_source, capture_prev_port, VOICE_CALL_PORT), file=sys.stderr, flush=True)
        run_pactl('set-source-volume', capture_source, '100%')
        run_pactl('set-source-mute', capture_source, '0')
        print('Telephony bridge capturing source={}'.format(capture_source), file=sys.stderr, flush=True)

        ok, mod_id = run_pactl(
            'load-module', 'module-null-sink',
            'sink_name=' + MIC_SINK_NAME,
            'rate={}'.format(args.rate),
            'channels={}'.format(args.channels),
            'sink_properties=device.description=SailplayCallMic')
        if ok and mod_id.isdigit():
            mic_module = mod_id
            print('Telephony bridge loaded uplink sink {} module={}'.format(
                MIC_SINK_NAME, mic_module), file=sys.stderr, flush=True)

        rec_proc = subprocess.Popen(
            ['pacat', '--record', '--device=' + capture_source,
             '--client-name=' + PA_APP_NAME,
             '--rate={}'.format(args.rate), '--channels={}'.format(args.channels),
             '--format=s16le', '--latency-msec=40'],
            stdin=subprocess.DEVNULL, stdout=sys.stdout.buffer, stderr=subprocess.DEVNULL)

        if mic_module is not None:
            play_proc = subprocess.Popen(
                ['pacat', '--playback', '--device=' + MIC_SINK_NAME,
                 '--client-name=' + PA_APP_NAME,
                 '--rate={}'.format(args.rate), '--channels={}'.format(args.channels),
                 '--format=s16le', '--latency-msec=40'],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            def pump_uplink():
                stdin_fd = sys.stdin.fileno()
                while not stop.is_set() and play_proc.poll() is None:
                    try:
                        data = os.read(stdin_fd, 4096)
                        if not data:
                            break
                        play_proc.stdin.write(data)
                        play_proc.stdin.flush()
                    except OSError:
                        break
                stop.set()

            uplink_thread = threading.Thread(target=pump_uplink, daemon=True)
            uplink_thread.start()

        while not stop.is_set():
            if rec_proc.poll() is not None:
                break
            stop.wait(0.2)
    finally:
        for proc in (rec_proc, play_proc):
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        if switched_source and switched_prev_port and switched_prev_port != VOICE_CALL_PORT:
            run_pactl('set-source-port', switched_source, switched_prev_port)
        elif prev_port and prev_port != VOICE_CALL_PORT:
            run_pactl('set-source-port', SOURCE_NAME, prev_port)
        if switched_profile and prev_profile:
            run_pactl('set-card-profile', CARD_NAME, prev_profile)
        if mic_module is not None:
            run_pactl('unload-module', mic_module)


if __name__ == '__main__':
    main()
