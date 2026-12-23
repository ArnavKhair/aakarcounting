import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from core.base import BaseModel
from tools import speed_test


class SeesNothing(BaseModel):
    name, native_classes = "fake", ["Sedan"]

    def load(self):
        pass

    def detect(self, frame):
        return []


class SpeedTestTest(unittest.TestCase):
    def measure(self, frames, seconds):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "video.avi")
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 25, (64, 48))
            for _ in range(frames):
                writer.write(np.zeros((48, 64, 3), np.uint8))
            writer.release()
            return speed_test.measure(SeesNothing(), path, seconds)

    def test_the_first_frames_are_left_out(self):
        frames, seconds = self.measure(100, 60)
        self.assertEqual(frames, 100 - 1 - speed_test.WARM_UP_FRAMES)
        self.assertGreater(seconds, 0)

    def test_it_stops_in_time(self):
        self.assertLess(self.measure(3000, 0.05)[0], 2900)

    def test_a_video_that_is_too_short(self):
        with self.assertRaises(SystemExit):
            self.measure(10, 60)


if __name__ == "__main__":
    unittest.main()
