import threading
import time
import unittest

from core.feed import FrameFeed


class FakeVideo:
    def __init__(self, frames, error_at=None):
        self.left = list(range(frames))
        self.error_at = error_at
        self.reads = 0

    def read(self):
        if self.reads == self.error_at:
            raise OSError("the disk is gone")
        self.reads += 1
        return (True, self.left.pop(0)) if self.left else (False, None)


class FrameFeedTest(unittest.TestCase):
    def feed(self, video, detect=lambda frame: [frame], **options):
        before = threading.active_count()
        feed = FrameFeed(video, detect, **options)

        def close():
            feed.close()
            self.assertEqual(threading.active_count(), before, "a thread was left behind")
        self.addCleanup(close)
        return feed

    def test_every_frame_in_order_with_its_own_detections(self):
        feed = self.feed(FakeVideo(50), lambda frame: [frame * 10])
        self.assertEqual(list(feed), [(n, [n * 10]) for n in range(50)])
        self.assertIsNone(next(feed, None))  # and it stays finished

    def test_an_empty_video(self):
        self.assertEqual(list(self.feed(FakeVideo(0))), [])

    def test_an_error_while_reading_comes_after_the_good_frames(self):
        feed, seen = self.feed(FakeVideo(50, error_at=3)), []
        with self.assertRaisesRegex(OSError, "the disk is gone"):
            for frame, _ in feed:
                seen.append(frame)
        self.assertEqual(seen, [0, 1, 2])

    def test_an_error_while_detecting(self):
        def detect(frame):
            if frame == 5:
                raise RuntimeError("out of memory")
            return []
        feed, seen = self.feed(FakeVideo(50), detect), []
        with self.assertRaisesRegex(RuntimeError, "out of memory"):
            for frame, _ in feed:
                seen.append(frame)
        self.assertEqual(seen, [0, 1, 2, 3, 4])

    def test_it_reads_only_a_little_ahead(self):
        video = FakeVideo(500)
        feed = self.feed(video, ahead=2)
        next(feed)
        time.sleep(0.2)
        # Two waiting at each step, one in hand at each step, one handed out.
        self.assertLessEqual(video.reads, 7)

    def test_closing_part_way(self):
        feed = self.feed(FakeVideo(500))
        next(feed)
        started = time.monotonic()
        feed.close()
        self.assertLess(time.monotonic() - started, 1)


class FakeHelper:
    """Takes a while to find what the app's own detector finds."""

    def __init__(self, stops_at=None, loads=True):
        self.stops_at, self.loads = stops_at, loads
        self.stopped = self.closed = False

    def wait(self, seconds):
        if not self.loads:
            time.sleep(seconds)
        return self.loads

    def detect(self, frame):
        if self.stopped or (self.stops_at is not None and frame >= self.stops_at):
            raise RuntimeError("it stopped")
        time.sleep(0.003)
        return [frame * 10]

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class HelpedFeedTest(unittest.TestCase):
    def feed(self, video, helper):
        self.at_once = 0

        def detect(frame):
            self.at_once += 1
            self.assertEqual(self.at_once, 1, "two frames at once in the app's own detector")
            time.sleep(0.002)
            self.at_once -= 1
            return [frame * 10]
        feed = FrameFeed(video, detect, helper=helper)
        self.addCleanup(feed.close)
        return feed

    def test_the_order_is_kept_and_both_do_their_part(self):
        feed = self.feed(FakeVideo(200), FakeHelper())
        self.assertEqual(list(feed), [(n, [n * 10]) for n in range(200)])
        self.assertIsNone(next(feed, None))
        self.assertGreater(feed.helped, 40)
        self.assertLess(feed.helped, 160)

    def test_nothing_is_lost_when_the_helper_stops(self):
        feed = self.feed(FakeVideo(100), FakeHelper(stops_at=20))
        self.assertEqual(list(feed), [(n, [n * 10]) for n in range(100)])
        self.assertLess(feed.helped, 21)

    def test_a_helper_that_never_loads(self):
        feed = self.feed(FakeVideo(50), FakeHelper(loads=False))
        self.assertEqual(len(list(feed)), 50)
        self.assertEqual(feed.helped, 0)

    def test_closing_part_way_ends_the_helper(self):
        helper, before = FakeHelper(), threading.active_count()
        feed = self.feed(FakeVideo(500), helper)
        next(feed)
        feed.close()
        self.assertTrue(helper.stopped and helper.closed)
        self.assertEqual(threading.active_count(), before)


if __name__ == "__main__":
    unittest.main()
