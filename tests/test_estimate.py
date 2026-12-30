import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import config
from core.estimate import ProcessingSpeed


def run(resolution="1000x1000", frames=1000, seconds=200.0, **extra):
    return {"resolution": resolution,
            "models": {"m": {"total_frames": frames, "elapsed_seconds": seconds,
                             "largest_picture": 1280, **extra}}}


VIDEO = {"frames": 500, "width": 1000, "height": 1000}


class ProcessingSpeedTest(unittest.TestCase):
    def setUp(self):
        size = mock.patch.object(config, "INFERENCE_SIZE", 1280)
        size.start()
        self.addCleanup(size.stop)
        self.speed = ProcessingSpeed()
        self.speed.use("m", "cpu")

    def test_nothing_to_go_by(self):
        self.assertFalse(self.speed.known)
        self.assertIsNone(self.speed.seconds_for(VIDEO))

    def test_time_grows_with_length_and_picture_size(self):
        self.speed.add_run(run())
        self.assertEqual(self.speed.seconds_for(VIDEO), 100)
        self.assertEqual(self.speed.seconds_for({**VIDEO, "frames": 1000}), 200)
        self.assertEqual(self.speed.seconds_for({**VIDEO, "width": 1200}), 120)

    def test_large_videos_are_scaled_down_first(self):
        self.speed.add_run(run("1920x1080", seconds=60))
        for width, height in ((1920, 1080), (2880, 1620), (1280, 720)):
            self.assertEqual(self.speed.seconds_for({"frames": 500, "width": width, "height": height}), 30)

    def test_only_the_frames_that_are_counted_take_time(self):
        self.speed.add_run(run())
        self.assertEqual(self.speed.seconds_for({**VIDEO, "fps": 15}), 100)
        self.assertEqual(self.speed.seconds_for({**VIDEO, "fps": 29.97}), 50)

    def test_higher_accuracy_takes_time_for_every_frame(self):
        self.speed.add_run(run())
        self.assertEqual(self.speed.seconds_for({**VIDEO, "fps": 30}, True), 100)
        self.assertEqual(self.speed.seconds_for({**VIDEO, "fps": 30}, False), 50)

    def test_higher_accuracy_has_a_speed_of_its_own_once_the_settings_differ(self):
        self.speed.add_run({**run(seconds=300), "high_accuracy": True})
        with mock.patch.object(config, "INFERENCE_SIZE", 640):
            self.assertIsNone(self.speed.seconds_for(VIDEO, False))
            self.assertEqual(self.speed.seconds_for(VIDEO, True), 150)

    def test_runs_of_the_same_video_size_come_first(self):
        self.speed.add_run(run("1920x1080", seconds=60))
        self.speed.add_run(run("2880x1620", seconds=80))
        for width, height, seconds in ((1920, 1080, 30), (2880, 1620, 40), (3840, 2160, 35)):
            self.assertEqual(self.speed.seconds_for(
                {"frames": 500, "width": width, "height": height}), seconds)

    def test_runs_from_before_pictures_were_scaled_down_do_not_count(self):
        old = run()
        del old["models"]["m"]["largest_picture"]
        self.speed.add_run(old)
        self.assertFalse(self.speed.known)

    def test_one_odd_run_does_not_move_the_estimate(self):
        for seconds in (200, 210, 190, 90000):
            self.speed.add_run(run(seconds=seconds))
        self.assertAlmostEqual(self.speed.seconds_for(VIDEO), 102.5)

    def test_a_real_run_replaces_the_speed_test(self):
        self.speed.check(0.5, 1000, 1000)
        self.assertEqual(self.speed.seconds_for(VIDEO), 275)
        self.speed.add_run(run())
        self.assertEqual(self.speed.seconds_for(VIDEO), 100)

    def test_every_model_and_device_has_its_own_speed(self):
        self.speed.add_run(run())
        self.speed.add_run(run(seconds=20, device="mps"))
        self.assertEqual(self.speed.seconds_for(VIDEO), 100)
        self.speed.use("m", "mps")
        self.assertEqual(self.speed.seconds_for(VIDEO), 10)
        self.speed.use("another model", "mps")
        self.assertFalse(self.speed.known)
        self.assertIsNone(self.speed.seconds_for(VIDEO))

    def test_unusable_runs_and_videos_are_ignored(self):
        for summary in ({}, run(resolution="?"), run(seconds=1), run(frames=0),
                        {"resolution": "10x10", "models": {}}):
            self.speed.add_run(summary)
        self.assertFalse(self.speed.known)
        self.speed.add_run(run())
        self.assertIsNone(self.speed.seconds_for({**VIDEO, "frames": 0}))

    def test_runs_with_and_without_a_second_detector_are_kept_apart(self):
        for _ in range(3):
            self.speed.add_run(run())
        self.speed.add_run(run(seconds=140, detectors=2))
        self.assertEqual(self.speed.seconds_for(VIDEO), 70)
        self.assertEqual(self.speed.seconds_for(VIDEO, True), 100)
        # Without the memory for a second one, it is slower again.
        self.speed.add_run(run())
        self.assertEqual(self.speed.seconds_for(VIDEO), 100)

    def test_a_busy_computer_is_slower(self):
        speed = {"seconds": 200, "frames": 1000, "check": 0.18, "worked_before": 0}
        for _ in range(3):
            self.speed.add_run(run(speed=speed))
        self.assertAlmostEqual(self.speed.seconds_for(VIDEO), 100, places=0)
        self.speed.check(0.36, 1000, 1000)
        self.assertAlmostEqual(self.speed.seconds_for(VIDEO), 200, places=0)
        # Half of it for a later video: by then it may be over.
        self.assertAlmostEqual(self.speed.seconds_for(VIDEO, ahead=600), 141.4, places=0)

    def test_time_asleep_is_not_learned(self):
        self.speed.add_run(run(seconds=36000, speed={"seconds": 200, "frames": 1000}))
        self.assertEqual(self.speed.seconds_for(VIDEO), 100)

    def test_heat_is_learned_from_two_runs_and_allowed_for(self):
        def add(slowdown):
            self.speed.add_run(run(speed={"seconds": 200, "frames": 1000, "check": 0.2,
                                          "worked_before": 0, "slowdown": slowdown}))
        self.speed.check(0.2, 1000, 1000)
        add(1.5)
        self.assertEqual(self.speed.slowdown(), 1)
        add(1.3)
        self.assertEqual(self.speed.slowdown(), 1.3)
        cold, hot = (self.speed.seconds_for(VIDEO, ahead=ahead) for ahead in (0, 3600))
        self.assertGreater(hot, cold * 1.15)

    def test_a_range_until_the_first_finished_run(self):
        self.assertIsNone(self.speed.estimate(VIDEO))
        self.speed.check(0.2, 1000, 1000)
        rough = self.speed.estimate(VIDEO)
        self.assertAlmostEqual(rough["low"], 95)
        self.assertAlmostEqual(rough["high"], 125)
        self.speed.add_run(run())
        self.assertEqual(self.speed.estimate(VIDEO), {"seconds": 100, "low": 100, "high": 100})

    def test_learns_from_saved_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in (("a", json.dumps(run())), ("b", "not json"), ("c", "[]")):
                (Path(tmp) / name).mkdir()
                (Path(tmp) / name / "summary.json").write_text(text)
            self.speed.load(tmp)
        self.assertEqual(self.speed.seconds_for(VIDEO), 100)


if __name__ == "__main__":
    unittest.main()
