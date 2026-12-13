import unittest
from concurrent.futures import Future
from unittest.mock import Mock

from carplay_proto.nowplaying import NowPlayingFeed, NowPlayingSender, NowPlayingSubscription, UPDATE, _cstr


class NowPlayingTests(unittest.TestCase):
    def test_utf8_boundaries(self):
        self.assertEqual(_cstr('歌' * 84), ('歌' * 83).encode() + b'\0')
        self.assertEqual(_cstr('a\0' + '歌' * 83), ('a' + '歌' * 83).encode() + b'\0')
        self.assertEqual(_cstr('x' * 251), b'x' * 250 + b'\0')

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
