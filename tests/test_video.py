import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from core import config, video

FRAMES = 20


class FakeReader:
    """Gives numbered pictures, and gives up after "length" of them."""

    def __init__(self, length, frames=FRAMES, add=0):
        self.n, self.length, self.frames, self.add = 0, length, frames, add

    def isOpened(self):
        return True

    def get(self, prop):
        return self.frames

    def grab(self):
        self.n += self.n < self.length + 1
        return self.n <= self.length

    def retrieve(self):
        return True, self.n - 1 + self.add

    def read(self):
        return self.retrieve() if self.grab() else (False, None)

    def release(self):
        pass


def read_all(reader):
    seen = []
    while True:
        ok, picture = reader.read()
        if not ok:
            return seen
        seen.append(picture)


class MacVideoTest(unittest.TestCase):
    def test_every_frame_once(self):
        self.assertEqual(read_all(video.MacVideo(FakeReader(FRAMES), FakeReader(FRAMES))),
                         list(range(FRAMES)))

    def test_the_normal_reader_takes_over_at_the_same_frame(self):
        reader = video.MacVideo(FakeReader(7), FakeReader(FRAMES, add=100))
        self.assertEqual(read_all(reader), [*range(7), *range(107, 100 + FRAMES)])

    def test_grabbed_frames_count(self):
        reader = video.MacVideo(FakeReader(7), FakeReader(FRAMES))
        for _ in range(5):
            self.assertTrue(reader.grab())
        self.assertEqual(read_all(reader), list(range(5, FRAMES)))

    def test_a_length_that_was_too_high_ends_the_video(self):
        reader = video.MacVideo(FakeReader(7, frames=9), FakeReader(7, frames=9))
        self.assertEqual(read_all(reader), list(range(7)))


class EveryNthTest(unittest.TestCase):
    def test_step(self):
        for fps, step in ((0, 1), (10, 1), (15, 1), (24, 1), (25, 1), (29.97, 2), (30, 2),
                          (50, 3), (59.94, 4), (60, 4)):
            self.assertEqual(config.frame_step(fps), step, fps)
        with mock.patch.object(config, "COUNTING_FPS", None):
            self.assertEqual(config.frame_step(60), 1)

    def test_every_second_frame_and_its_length(self):
        for frames in (8, 9):
            reader = video.EveryNth(FakeReader(frames, frames), 2)
            self.assertEqual(reader.get(cv2.CAP_PROP_FRAME_COUNT), len(range(0, frames, 2)))
            self.assertEqual(read_all(reader), list(range(0, frames, 2)))

    def test_grab_goes_to_the_same_frame(self):
        reader = video.EveryNth(FakeReader(9), 3)
        self.assertTrue(reader.grab())
        self.assertEqual(read_all(reader), [3, 6])

    def test_it_says_it_has_fewer_frames_a_second(self):
        cap = mock.Mock()
        cap.get.return_value = 30.0
        self.assertEqual(video.EveryNth(cap, 2).get(cv2.CAP_PROP_FPS), 15)
        self.assertEqual(video.EveryNth(cap, 2).get(cv2.CAP_PROP_FRAME_WIDTH), 30)


class OpenVideoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "video.mp4")
        writer = cv2.VideoWriter(self.path, cv2.VideoWriter_fourcc(*"mp4v"), 25, (320, 240))
        for n in range(FRAMES):
            picture = np.zeros((240, 320, 3), np.uint8)
            picture[:, :100 + n * 5] = 200  # brighter on the left
            writer.write(picture)
        writer.release()

    @unittest.skipUnless(sys.platform == "darwin", "only on a Mac")
    def test_same_frames_on_a_mac(self):
        reader = video.open_video(self.path)
        self.assertIsInstance(reader, video.MacVideo)
        self.assertEqual([int((p[120, :, 0] > 100).sum() - 100 + 2) // 5 for p in read_all(reader)],
                         list(range(FRAMES)))

    def test_the_normal_reader_elsewhere_and_when_the_picture_differs(self):
        with mock.patch.object(video.sys, "platform", "win32"):
            self.assertNotIsInstance(video.open_video(self.path), video.MacVideo)
        with mock.patch.object(video, "_same_first_picture", return_value=False):
            self.assertNotIsInstance(video.open_video(self.path), video.MacVideo)

    def test_a_turned_picture_is_noticed(self):
        turned = mock.Mock()
        normal = cv2.VideoCapture(self.path)
        turned.read.return_value = (True, cv2.rotate(normal.read()[1], cv2.ROTATE_180))
        self.assertFalse(video._same_first_picture(self.path, turned))

    def test_a_missing_file(self):
        self.assertFalse(video.open_video(self.path + "x").isOpened())


if __name__ == "__main__":
    unittest.main()
