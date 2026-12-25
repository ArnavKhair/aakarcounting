import csv
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from core import config, processor
from core.base import BaseModel

FRAMES = 60
LINE = [((160, 0), (160, 240))]
REAL_CAPTURE = cv2.VideoCapture


class OneCar(BaseModel):
    """A car driving left to right. The detector is sure of it at first and
    less so later on, when it crosses the line: its average over the whole
    drive is good enough to count, the average of the second half is not."""

    name = "fake"
    native_classes = ["Sedan"]

    def __init__(self):
        self.frame = 0

    def load(self):
        pass

    def detect(self, frame):
        # The frame number is painted into the picture, so a resumed run gets
        # the detection that belongs to the frame it is on.
        n = int(round(frame[:, :, 0].mean() / 4))
        x = 20 + n * 4
        return [self.make_detection((x, 100, x + 60, 140), 0.9 if n < 25 else 0.45, "Sedan")]


class JumpsToTheWrongFrame:
    """OpenCV on a recording with uneven frame times: a jump lands a few frames
    off, and it still reports the frame that was asked for."""

    def __init__(self, path):
        self._cap = REAL_CAPTURE(path)
        self._asked = None

    def set(self, prop, value):
        if prop == cv2.CAP_PROP_POS_FRAMES:
            self._asked = value
            value = max(0, value - 6)
        return self._cap.set(prop, value)

    def get(self, prop):
        if prop == cv2.CAP_PROP_POS_FRAMES and self._asked is not None:
            return self._asked
        return self._cap.get(prop)

    def __getattr__(self, name):
        return getattr(self._cap, name)


class StopAndResumeTest(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.video = str(self.dir / "video.avi")
        writer = cv2.VideoWriter(self.video, cv2.VideoWriter_fourcc(*"MJPG"), 25, (320, 240))
        for n in range(FRAMES):
            writer.write(np.full((240, 320, 3), n * 4, np.uint8))
        writer.release()

    def run_video(self, name, **kwargs):
        return processor.run_single_model(
            OneCar(), self.video, str(self.dir / name),
            counting_lines=LINE, road_labels=["Road"], **kwargs)

    def test_a_stop_leaves_no_mark_on_the_counts(self):
        expected = self.run_video("whole")
        self.assertEqual(expected["total_crossings"], 1)

        for stop_at in (5, 25, 27, 28, 29, 50):
            with self.subTest(stop_at=stop_at):
                out, stop, state = f"stop{stop_at}", threading.Event(), {}
                first = self.run_video(
                    out, live_state=state, stop_event=stop,
                    progress_callback=lambda n, total: n >= stop_at and stop.set())
                self.assertTrue(first["partial"])
                resumed = self.run_video(out, live_state=state, resume_frame=stop_at)
                self.assertFalse(resumed["partial"])
                for key in ("road_counts", "total_detections", "tracks_seen_anywhere"):
                    self.assertEqual(resumed[key], expected[key], key)
                self.assertEqual(state, {})

    def test_a_stop_in_a_video_of_which_half_the_frames_are_counted(self):
        with mock.patch.object(config, "frame_step", return_value=2):
            expected, stop, state = self.run_video("whole"), threading.Event(), {}
            self.assertEqual(expected["total_crossings"], 1)
            self.assertEqual(expected["total_frames"], FRAMES / 2)
            self.run_video("stopped", live_state=state, stop_event=stop,
                           progress_callback=lambda n, total: n >= 14 and stop.set())
            resumed = self.run_video("stopped", live_state=state, resume_frame=14)
        for key in ("road_counts", "total_detections", "tracks_seen_anywhere"):
            self.assertEqual(resumed[key], expected[key], key)
        rows = {}
        for name, result in (("whole", expected), ("stopped", resumed)):
            for kind in ("csv_path", "crossings_csv_path"):
                with open(result[kind], newline="") as f:
                    rows[name, kind] = [(int(r["frame"]), float(r["timestamp"])) for r in csv.DictReader(f)]
        for kind in ("csv_path", "crossings_csv_path"):
            self.assertEqual(rows["whole", kind], rows["stopped", kind])
            for frame, seconds in rows["whole", kind]:   # both are those of the file
                self.assertEqual(frame % 2, 0)
                self.assertAlmostEqual(seconds, frame / 25, places=3)
        self.assertEqual(rows["whole", "csv_path"][-1][0], FRAMES - 2)

    def test_carries_on_from_the_very_next_frame(self):
        stop, seen = threading.Event(), []

        class Watches(OneCar):
            def detect(self, frame):
                seen.append(int(round(frame[:, :, 0].mean() / 4)))
                return super().detect(frame)

        self.run_video("stopped", stop_event=stop,
                       progress_callback=lambda n, total: n >= 30 and stop.set())
        with mock.patch.object(processor, "open_video", JumpsToTheWrongFrame):
            processor.run_single_model(Watches(), self.video, str(self.dir / "stopped"),
                                       counting_lines=LINE, road_labels=["Road"], resume_frame=30)
        self.assertEqual(seen, list(range(30, FRAMES)))

    def test_elapsed_time_counts_processing_only(self):
        stop, pause, resume, state = (threading.Event(), threading.Event(), threading.Event(), {})

        def on_progress(n, total):
            time.sleep(0.005)
            if n == 10:
                pause.set()
            elif n == 30:
                stop.set()

        first = self.run_video(
            "timed", live_state=state, stop_event=stop, pause_event=pause, resume_event=resume,
            progress_callback=on_progress,
            pause_callback=lambda n, total: threading.Timer(1.0, resume.set).start())
        self.assertGreaterEqual(first["elapsed_seconds"], 0.15)
        self.assertLess(first["elapsed_seconds"], 0.9)   # without the pause
        second = self.run_video("timed", live_state=state, resume_frame=30)
        self.assertGreater(second["elapsed_seconds"], first["elapsed_seconds"])

    def test_a_failing_detector_fails_the_run(self):
        class Breaks(OneCar):
            def detect(self, frame):
                if frame[0, 0, 0] > 40:
                    raise RuntimeError("out of memory")
                return super().detect(frame)

        with self.assertRaisesRegex(RuntimeError, "out of memory"):
            processor.run_single_model(Breaks(), self.video, str(self.dir / "broken"),
                                       counting_lines=LINE, road_labels=["Road"])


if __name__ == "__main__":
    unittest.main()
