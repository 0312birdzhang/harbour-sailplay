#!/usr/bin/env python3
"""PulseAudio bridge for CarPlay native telephony downlink & uplink audio."""
import os
import signal
import subprocess
import sys


def run_downlink(rate, channels):
    # Capture call audio from the primary output sink monitor.
    cmd = [
        'parec', '--raw', '--format=s16le',
        '--rate={}'.format(rate),
        '--channels={}'.format(channels),
        '--device=sink.primary_output.monitor',
        '--latency-msec=20',
    ]
    proc = subprocess.Popen(cmd, stdout=sys.stdout.buffer, stderr=subprocess.DEVNULL)
    def handle_sig(_signum, _frame):
        proc.terminate()
    signal.signal(signal.SIGTERM, handle_sig)
    signal.signal(signal.SIGINT, handle_sig)
    proc.wait()


def run_uplink(rate, channels):
    # Create a temporary virtual sink so incoming car mic PCM can be routed to call source-outputs.
    mod_id = None
    try:
        out = subprocess.check_output(
            ['pactl', 'load-module', 'module-null-sink',
             'sink_name=sailplay_car_mic',
             'sink_properties=device.description=SailplayCarMic'],
            stderr=subprocess.DEVNULL, universal_newlines=True).strip()
        mod_id = out
    except Exception:
        mod_id = None

    if mod_id:
        # Move any active voicecall source-output to sailplay_car_mic.monitor.
        try:
            listing = subprocess.check_output(
                ['pactl', 'list', 'short', 'source-outputs'],
                stderr=subprocess.DEVNULL, universal_newlines=True)
            for line in listing.splitlines():
                parts = line.split('\t')
                if parts and parts[0].isdigit():
                    subprocess.run(
                        ['pactl', 'move-source-output', parts[0], 'sailplay_car_mic.monitor'],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass

    cmd = [
        'pacat', '--playback', '--raw', '--format=s16le',
        '--rate={}'.format(rate),
        '--channels={}'.format(channels),
        '--device=sailplay_car_mic' if mod_id else 'sink.null',
        '--latency-msec=20',
    ]
    proc = subprocess.Popen(cmd, stdin=sys.stdin.buffer, stderr=subprocess.DEVNULL)
    def handle_sig(_signum, _frame):
        proc.terminate()
    signal.signal(signal.SIGTERM, handle_sig)
    signal.signal(signal.SIGINT, handle_sig)
    try:
        proc.wait()
    finally:
        if mod_id:
            subprocess.run(['pactl', 'unload-module', mod_id],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    if len(sys.argv) < 4:
        sys.exit(2)
    direction = sys.argv[1]
    rate = int(sys.argv[2])
    channels = int(sys.argv[3])
    if direction == 'downlink':
        run_downlink(rate, channels)
    elif direction == 'uplink':
        run_uplink(rate, channels)
    else:
        sys.exit(2)


if __name__ == '__main__':
    main()
