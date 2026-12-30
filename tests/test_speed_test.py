import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from core.base import BaseModel
from tools import speed_test


class SeesNothing(BaseModel):
    name, native_classes = "fake", ["Sedan"]
    takes = 0

    def load(self):
        pass

    def detect(self, frame):
        time.sleep(self.takes)
        return []


class SpeedTestTest(unittest.TestCase):
    def measure(self, frames, seconds, takes=0):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "video.avi")
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 25, (64, 48))
            for _ in range(frames):
                writer.write(np.zeros((48, 64, 3), np.uint8))
            writer.release()
            model = SeesNothing()
            model.takes = takes
            result = speed_test.measure(model, path, seconds)
            self.assertNotIn("detect", vars(model))  # as it was before
            return result

    def test_the_first_frames_are_left_out(self):
        frames, seconds, _ = self.measure(100, 60)
        self.assertEqual(frames, 100 - 1 - speed_test.WARM_UP_FRAMES)
        self.assertGreater(seconds, 0)

    def test_it_stops_in_time(self):
        self.assertLess(self.measure(3000, 0.05)[0], 2900)

    def test_it_says_which_step_is_slow(self):
        frames, seconds, steps = self.measure(80, 60, takes=0.01)
        self.assertEqual(set(steps), {"reading the video", "finding vehicles", "counting"})
        self.assertGreaterEqual(steps["finding vehicles"], 10)
        self.assertLess(steps["finding vehicles"], 1.5 * 1000 * seconds / frames)
        self.assertIn("Slowest: finding vehicles", speed_test.describe_steps(steps))

    def test_the_version_is_the_one_the_app_shows(self):
        import server
        self.assertEqual(speed_test.app_version(), server.get_latest_version())

    def test_what_cannot_be_found_out_does_not_stop_it(self):
        import psutil
        with mock.patch.dict("sys.modules", openvino=None), \
                mock.patch.object(psutil, "sensors_battery", side_effect=OSError):
            self.assertTrue(speed_test.describe_hardware())
            self.assertEqual(speed_test.describe_power(), "unknown")

    def test_a_video_that_is_too_short(self):
        with self.assertRaises(SystemExit):
            self.measure(10, 60)


if __name__ == "__main__":
    unittest.main()
