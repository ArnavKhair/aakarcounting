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
"""
import json
import statistics
from pathlib import Path
from typing import Optional

from accurate.core import config as accurate_config
from core import config

# Enough runs to even out one odd one, recent enough to follow a change of
# computer, model or settings.
RECENT_RUNS = 10
# A shorter run says more about starting up than about speed.
MIN_RUN_SECONDS = 5


def _settings(high_accuracy: bool):
    return accurate_config if high_accuracy else config


def _megapixels(width: int, height: int, high_accuracy: bool = False) -> float:
    """Of the picture the detector looks at, for one frame."""
    width, height = _settings(high_accuracy).detection_size(width, height)
    return width * height / 1e6


class ProcessingSpeed:
    def __init__(self):
        # (model, device, largest picture) -> oldest first, for each run
        # ((width, height) of the video, seconds per megapixel, detectors)
        self._all_runs: dict[tuple, list[tuple]] = {}
        self._measured: dict[tuple, float] = {}  # from a speed test
        self._detectors = 1                      # in the latest run
        self._runs_on: tuple = (None, None)      # model and device of the app now

    def use(self, model_name: str, device: str):
        """Say what the app runs on, which is known once the model is loaded."""
        self._runs_on = (model_name, device)

    def _setup(self, high_accuracy: bool = False) -> tuple:
        return (*self._runs_on, _settings(high_accuracy).INFERENCE_SIZE)

    @property
    def known(self) -> bool:
        return self._setup() in self._all_runs or self._setup() in self._measured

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
            width, height = map(int, summary["resolution"].split("x"))
            name, run = next(iter(summary["models"].items()))
            seconds = run["elapsed_seconds"]
            megapixels = run["total_frames"] * _megapixels(
                width, height, bool(summary.get("high_accuracy")))
            if seconds >= MIN_RUN_SECONDS and megapixels > 0:
                # Runs from before the device was recorded were on the processor.
                setup = (name, run.get("device", "cpu"), run.get("largest_picture"))
                detectors = run.get("detectors", 1)
                if not summary.get("high_accuracy"):
                    self._detectors = detectors
                runs = self._all_runs.get(setup, [])
                self._all_runs[setup] = [
                    *runs, ((width, height), seconds / megapixels, detectors)][-RECENT_RUNS:]
        except (KeyError, ValueError, TypeError, AttributeError, StopIteration):
            pass

    def set_measured(self, seconds: float, width: int, height: int):
        """The result of a speed test, used until a real run has finished."""
        self._measured[self._setup()] = seconds / _megapixels(width, height)

    def seconds_for(self, meta: dict, high_accuracy: bool = False) -> Optional[float]:
        """The estimate for one video, or None if there is nothing to go by."""
        frames = meta.get("frames") or 0
        if not high_accuracy:
            # Of a video with many frames a second, only some are counted.
            frames /= config.frame_step(meta.get("fps") or 0)
        megapixels = frames * _megapixels(meta.get("width") or 0, meta.get("height") or 0, high_accuracy)
        setup = self._setup(high_accuracy)
        runs = self._all_runs.get(setup, [])
        if megapixels <= 0 or not (runs or setup in self._measured):
            return None
        detectors = 1 if high_accuracy else self._detectors
        runs = [run for run in runs if run[2] == detectors] or runs
        # The median: one run made while the computer was busy, or paused
        # overnight, should not move the estimate.
        size = (meta.get("width"), meta.get("height"))
        rates = ([rate for run_size, rate, _ in runs if run_size == size]
                 or [rate for _, rate, _ in runs]
                 or [self._measured[setup]])
        rate = statistics.median(rates)
        return round(megapixels * rate, 1)
