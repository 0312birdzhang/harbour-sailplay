"""Independent navigation audio (type=101) and buffered TCP media audio (type=103).

Aligned with HyperCar docs/AUDIO.md & aux_audio.rs:
- Navigation (type=101, audioType='default'): priority AAC-ELD (bit 32) ->
  Opus (bit 30) -> PCM 48k mono (bit 14) -> PCM 44.1k mono (bit 10), plus
  duckAudio / unduckAudio control command builders.
- Buffered media (type=103, audioType='media'): TCP AAC-LC 48k stereo (bit 23).
"""
import os
import plistlib
from .audio import audio_latency_ms

# (bitmask, codec_name, ct, sr, ch, spf)
NAV_AUDIO_CANDIDATES = (
    (1 << 32, 'aac-eld', 5, 48000, 1, 480),
    (1 << 30, 'opus', 6, 48000, 1, 960),
    (1 << 14, 'pcm', 1, 48000, 1, 352),
    (1 << 10, 'pcm', 1, 44100, 1, 352),
)

BUFFERED_AAC_48K_BIT = 1 << 23  # 8388608


def select_navigation_audio_format(info):
    """Select best type=101 navigation output format (default -> compatibility)."""
    buckets = {0: [], 1: []}
    for entry in info.get('audioFormats', []):
        if not isinstance(entry, dict) or int(entry.get('type', 0)) != 101:
            continue
        role = entry.get('audioType')
        if role is None:
            buckets[1].append(entry)
        elif isinstance(role, str) and role.lower() == 'default':
            buckets[0].append(entry)
    for b in (0, 1):
        for entry in buckets[b]:
            out_mask = int(entry.get('audioOutputFormats', 0) or 0)
            for bit, codec, ct, sr, ch, spf in NAV_AUDIO_CANDIDATES:
                if out_mask & bit:
                    return {
                        'audioFormat': bit,
                        'codec': codec,
                        'ct': ct,
                        'sr': sr,
                        'ch': ch,
                        'spf': spf,
                    }
    return None


def build_navigation_setup(info, fmt, stream_id=None):
    """Build RTSP SETUP stream dict for independent type=101 navigation audio."""
    sid = stream_id or (int.from_bytes(os.urandom(7), 'big') or 1)
    latency = audio_latency_ms(info, 101, 'default', default_ms=80)
    return {
        'type': 101,
        'streamConnectionID': sid,
        'audioFormat': fmt['audioFormat'],
        'audioType': 'default',
        'audioLatencyMs': latency,
        'ct': fmt['ct'],
        'sr': fmt['sr'],
        'ch': fmt['ch'],
        'spf': fmt['spf'],
        'input': False,
    }


def build_duck_command(duck=True, duration_ms=500):
    """Build AirPlay /command plist body for duckAudio / unduckAudio."""
    cmd_type = 'duckAudio' if duck else 'unduckAudio'
    params = {'durationMs': int(duration_ms)} if duck else {}
    return plistlib.dumps({'type': cmd_type, 'params': params}, fmt=plistlib.FMT_BINARY)


def supports_buffered_media_audio(info):
    """Return whether /info advertises type=103 TCP buffered AAC-LC 48k stereo."""
    for entry in info.get('audioFormats', []):
        if not isinstance(entry, dict) or int(entry.get('type', 0)) != 103:
            continue
        role = entry.get('audioType')
        if role is not None and (not isinstance(role, str) or role.lower() not in ('media', 'default')):
            continue
        out_mask = int(entry.get('audioOutputFormats', 0) or 0)
        if out_mask & BUFFERED_AAC_48K_BIT:
            return True
    return False


def build_buffered_media_setup(info, stream_id=None):
    """Build RTSP SETUP stream dict for type=103 TCP buffered AAC-LC 48k media."""
    sid = stream_id or (int.from_bytes(os.urandom(7), 'big') or 1)
    latency = audio_latency_ms(info, 103, 'media', default_ms=200)
    return {
        'type': 103,
        'streamConnectionID': sid,
        'audioFormat': BUFFERED_AAC_48K_BIT,
        'audioType': 'media',
        'audioLatencyMs': latency,
        'ct': 4,
        'sr': 48000,
        'ch': 2,
        'spf': 1024,
        'input': False,
    }
