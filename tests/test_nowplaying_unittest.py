import importlib.util
from pathlib import Path
import struct
import unittest
from concurrent.futures import Future
from unittest.mock import Mock

from carplay_proto.nowplaying import (NowPlayingFeed, NowPlayingSender, NowPlayingSubscription,
                                      UPDATE, _cstr, encode_now_playing)
from carplay_proto.wire import parse_params


class NowPlayingTests(unittest.TestCase):
    def test_utf8_boundaries(self):
        self.assertEqual(_cstr('歌' * 84), ('歌' * 83).encode() + b'\0')
        self.assertEqual(_cstr('a\0' + '歌' * 83), ('a' + '歌' * 83).encode() + b'\0')
        self.assertEqual(_cstr('x' * 251), b'x' * 250 + b'\0')

    def test_untagged_track_explicitly_clears_artist_and_album_with_persistent_id(self):
        frame = encode_now_playing({
            'status': 'Playing',
            'title': '陈奕迅 - 不要说话 [low]',
            'artist': '',
            'album': '',
            'durationMs': 285000,
            'positionMs': 90,
            'app': '媒体',
        })
        top = {p.id: p.payload for p in parse_params(frame.body)}
        self.assertIn(0, top)
        item = {p.id: p.payload for p in parse_params(top[0])}
        self.assertEqual(len(item[0]), 8)
        self.assertEqual(item[1], '陈奕迅 - 不要说话 [low]'.encode('utf-8') + b'\x00')
        self.assertEqual(struct.unpack('>I', item[4])[0], 285000)
        self.assertEqual(item[6], b'\x00')
        self.assertEqual(item[12], b'\x00')

        other = encode_now_playing({
            'status': 'Playing',
            'title': '爱与诚',
            'artist': '古巨基',
            'album': '',
            'durationMs': 223947,
            'positionMs': 0,
            'app': 'Mconnect',
        })
        other_item = {p.id: p.payload for p in parse_params({p.id: p.payload for p in parse_params(other.body)}[0])}
        self.assertNotEqual(item[0], other_item[0])

    def test_normalize_duration_ms_handles_us_and_jolla_ms(self):
        spec = importlib.util.spec_from_file_location(
            'media_control_mod', Path(__file__).resolve().parents[1] / 'scripts' / 'media-control.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # Standard MPRIS microseconds (Mconnect)
        self.assertEqual(mod.normalize_duration_ms(223947000, 1296), 223947)
        # jolla-mediaplayer milliseconds (285s reported as 285000 instead of 285000000)
        self.assertEqual(mod.normalize_duration_ms(285000, 90), 285000)
        self.assertEqual(mod.normalize_duration_ms(0, 0), 0)

    def test_paused_seek_and_playing_throttle(self):
        sender = NowPlayingSender()
        subscription = NowPlayingSubscription()
        subscription.subscribed = True
        for status, position, count in [('Paused', 1000, 1), ('Paused', 60000, 1), ('Paused', 60000, 0),
                                        ('Playing', 60000, 1), ('Playing', 64999, 0), ('Playing', 65000, 1)]:
            frames = sender.frames(dict(status=status, positionMs=position), subscription, {UPDATE})
            self.assertEqual(len(frames), count)

    def test_slow_poll_does_not_queue_or_leak_into_new_subscription(self):
        feed = NowPlayingFeed()
        self.addCleanup(feed.close)
        old, new = Future(), Future()
        feed.worker.submit = Mock(side_effect=[old, new])
        self.assertIsNone(feed.update(0))
        self.assertIsNone(feed.update(3))
        feed.worker.submit.assert_called_once_with(feed.poll)
        feed.reset()
        old.set_result({'title': 'old'})
        self.assertIsNone(feed.update(4))
        new.set_result({'title': 'new'})
        self.assertEqual(feed.update(5), {'title': 'new'})
        self.assertEqual(feed.worker.submit.call_count, 2)
