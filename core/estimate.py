"""How long a video will take to process on this computer.

The detector looks at every pixel of the picture it is given, so the time per
frame grows with the size of that picture, and seconds per megapixel is one
number that holds for videos of any resolution. Large videos are scaled down
first (config.INFERENCE_SIZE), so it is the size after that which counts. It is
taken from the runs this computer has already finished, which include everything
a run spends time on.

Reading a large video still takes longer than reading a small one, so runs of
videos of the same size are used on their own when there are any.

Another model, or the same one on the graphics chip instead of the processor,
has a speed of its own, so only runs made the way the app works now count. The
same goes for runs made with another limit on the picture size.

Runs with a second detector (models/_helper.py) are faster than runs without one,
so only those like the latest run are used. "Higher accuracy" never has one.

With "Higher accuracy" on, every frame is counted, by the settings in accurate/.

What the computer is up to at the moment matters as much. The same video took this
one 7.8 minutes once and 13.2 another time. So the detector is timed for a moment
when a video is added and when one starts (check()), and every run remembers what
that said. An estimate is then: the time measured now, times how much longer runs
turned out to take than their own measurement. In 9 short tests on an M2 Pro, a
third of them with another program on the graphics chip, that was 4% off on
average and 6% at worst. Going by earlier runs alone was 18% and 52% off.

It says nothing about an hour from now. Taking the pace of one video for the next
made estimates worse, 23% off instead of 12%. So for a video that has others
ahead of it, half of the difference from a normal day is used.

Laptops also slow down when they get hot. core/pace.py measures by how much, and the
estimates allow for it.
"""
import json
import math
import statistics
from pathlib import Path
from typing import Optional

from accurate.core import config as accurate_config
from core import config, pace

# Enough runs to even out one odd one, recent enough to follow a change of
# computer, model or settings.
RECENT_RUNS = 10
# A shorter run says more about starting up than about speed.
MIN_RUN_SECONDS = 5
# Without any finished run, the truth is somewhere between these times the
# measurement. On an M2 Pro, three queues of 4 videos took 0.93, 1.18 and 1.23
# times as long. Where one number is needed, it is the middle.
ROUGH_RANGE = (0.95, 1.25)


def _settings(high_accuracy: bool):
    return accurate_config if high_accuracy else config


def _megapixels(width: int, height: int, high_accuracy: bool = False) -> float:
    """Of the picture the detector looks at, for one frame."""
    width, height = _settings(high_accuracy).detection_size(width, height)
    return width * height / 1e6


class _Run:
    """What one finished run says about the speed of this computer."""

    def __init__(self, summary: dict):
        width, height = map(int, summary["resolution"].split("x"))
        self.model, run = next(iter(summary["models"].items()))
        self.size = (width, height)
        # Runs from before the device was recorded were on the processor.
        self.device = run.get("device", "cpu")
        self.largest_picture = run.get("largest_picture")
        self.detectors = run.get("detectors", 1)
        # Since v1.4.9. Unlike the rest, it leaves out the time a computer was asleep.
        speed = run.get("speed") or {}
        self.seconds = speed.get("seconds") or run["elapsed_seconds"]
        frames = speed.get("frames") or run["total_frames"]
        megapixels = frames * _megapixels(width, height, bool(summary.get("high_accuracy")))
        self.usable = self.seconds >= MIN_RUN_SECONDS and megapixels > 0
        self.rate = self.seconds / megapixels if self.usable else 0.0
        self.check = speed.get("check")
        self.worked_before = speed.get("worked_before") or 0.0
        self.slowdown = speed.get("slowdown")

    def against_check(self, slowdown: float) -> float:
        """How much longer it took than its own measurement, apart from the heat."""
        heat = (pace.heat_during(self.worked_before, self.seconds, slowdown)
                / pace.heat_at(self.worked_before, slowdown))
        return self.rate / self.check / heat


class ProcessingSpeed:
    def __init__(self):
        # (model, device, largest picture) -> its runs, oldest first
        self._all_runs: dict[tuple, list[_Run]] = {}
        # The same -> seconds per megapixel when last measured, and how long the
        # computer had been at work by then
        self._checks: dict[tuple, tuple] = {}
        self._detectors = 1                      # in the latest run
        self._runs_on: tuple = (None, None)      # model and device of the app now

    def use(self, model_name: str, device: str):
        """Say what the app runs on, which is known once the model is loaded."""
        self._runs_on = (model_name, device)

    def _setup(self, high_accuracy: bool = False) -> tuple:
        return (*self._runs_on, _settings(high_accuracy).INFERENCE_SIZE)

    @property
    def known(self) -> bool:
        return self._setup() in self._all_runs or self._setup() in self._checks

    def load(self, outputs_dir):
        """Learn from the summaries of earlier runs."""
        paths = sorted(Path(outputs_dir).glob("*/summary.json"),
                       key=lambda p: p.stat().st_mtime)
        for path in paths:
            try:
                self.add_run(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue

    def add_run(self, summary: dict):
        """Learn from one finished run. Anything unusable is ignored."""
        try:
            run = _Run(summary)
            if run.usable:
                if not summary.get("high_accuracy"):
                    self._detectors = run.detectors
                setup = (run.model, run.device, run.largest_picture)
                self._all_runs[setup] = [*self._all_runs.get(setup, []), run][-RECENT_RUNS:]
        except (KeyError, ValueError, TypeError, AttributeError, StopIteration):
            pass

    def check(self, seconds: float, width: int, height: int, high_accuracy: bool = False,
              worked: float = 0.0) -> float:
        """Take in how long the detector needs for a frame at this moment.
        Returns it in the form that a run should remember it in."""
        rate = seconds / _megapixels(width, height, high_accuracy)
        self._checks[self._setup(high_accuracy)] = (rate, worked)
        return rate

    def slowdown(self, high_accuracy: bool = False) -> float:
        """How much longer a frame takes once this computer is hot.

        1 until two runs have shown it, and of two the lower: a single run may
        have become slower for another reason, such as a program that was opened.
        """
        seen = [run.slowdown for run in self._all_runs.get(self._setup(high_accuracy), [])
                if run.slowdown]
        if len(seen) < 2:
            return 1.0
        return min(max(statistics.median_low(seen), 1.0), pace.MOST_SLOWDOWN)

    def estimate(self, meta: dict, high_accuracy: bool = False, ahead: float = 0.0) -> Optional[dict]:
        """seconds_for() with the range it is in: "low" and "high" only differ
        when no finished run has shown yet what this computer can keep up."""
        seconds = self.seconds_for(meta, high_accuracy, ahead)
        if seconds is None:
            return None
        low = high = seconds
        if not self._all_runs.get(self._setup(high_accuracy)):
            low, high = (seconds * end / statistics.mean(ROUGH_RANGE) for end in ROUGH_RANGE)
        return {"seconds": seconds, "low": low, "high": high}

    def seconds_for(self, meta: dict, high_accuracy: bool = False,
                    ahead: float = 0.0) -> Optional[float]:
        """The estimate for one video, or None if there is nothing to go by.

        ahead: seconds of work that come before it.
        """
        frames = meta.get("frames") or 0
        if not high_accuracy:
            # Of a video with many frames a second, only some are counted.
            frames /= config.frame_step(meta.get("fps") or 0)
        megapixels = frames * _megapixels(meta.get("width") or 0, meta.get("height") or 0, high_accuracy)
        setup = self._setup(high_accuracy)
        runs = self._all_runs.get(setup, [])
        if megapixels <= 0 or not (runs or setup in self._checks):
            return None
        if not runs:
            return round(megapixels * self._checks[setup][0] * statistics.mean(ROUGH_RANGE), 1)
        detectors = 1 if high_accuracy else self._detectors
        runs = [run for run in runs if run.detectors == detectors] or runs
        checked = [run for run in runs if run.check]
        size = (meta.get("width"), meta.get("height"))
        runs = checked or runs
        runs = [run for run in runs if run.size == size] or runs
        # The median: one run made while the computer was busy should not move
        # the estimate.
        if not checked:
            return round(megapixels * statistics.median(run.rate for run in runs), 1)

        slowdown = self.slowdown(high_accuracy)
        cold = [(run.check / pace.heat_at(run.worked_before, slowdown)) for run in checked]
        usual = statistics.median(cold)
        now, worked = usual, 0.0
        if setup in self._checks:
            now, worked = self._checks[setup]
            now /= pace.heat_at(worked, slowdown)
        if ahead > 0:
            now = math.sqrt(now * usual)
        seconds = megapixels * now * statistics.median(run.against_check(slowdown) for run in runs)
        return round(seconds * pace.heat_during(worked + ahead, seconds, slowdown), 1)
