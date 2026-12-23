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
"""
import json
import statistics
from pathlib import Path
from typing import Optional

from core import config

# Enough runs to even out one odd one, recent enough to follow a change of
# computer, model or settings.
RECENT_RUNS = 10
# A shorter run says more about starting up than about speed.
MIN_RUN_SECONDS = 5


def _megapixels(width: int, height: int) -> float:
    """Of the picture the detector looks at, for one frame."""
    width, height = config.detection_size(width, height)
    return width * height / 1e6


class ProcessingSpeed:
    def __init__(self):
        # (model, device, largest picture) -> oldest first, for each run
        # ((width, height) of the video, seconds per megapixel)
        self._all_runs: dict[tuple, list[tuple]] = {}
        self._measured: dict[tuple, float] = {}  # from a speed test
        self._setup: Optional[tuple] = None      # what the app runs on now

    def use(self, model_name: str, device: str):
        """Say what the app runs on, which is known once the model is loaded."""
        self._setup = (model_name, device, config.INFERENCE_SIZE)

    @property
    def _runs(self) -> list[tuple]:
        return self._all_runs.get(self._setup, [])

    @property
    def known(self) -> bool:
        return bool(self._runs) or self._setup in self._measured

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
            megapixels = run["total_frames"] * _megapixels(width, height)
            if seconds >= MIN_RUN_SECONDS and megapixels > 0:
                # Runs from before the device was recorded were on the processor.
                setup = (name, run.get("device", "cpu"), run.get("largest_picture"))
                runs = self._all_runs.get(setup, [])
                self._all_runs[setup] = [*runs, ((width, height), seconds / megapixels)][-RECENT_RUNS:]
        except (KeyError, ValueError, TypeError, AttributeError, StopIteration):
            pass

    def set_measured(self, seconds: float, width: int, height: int):
        """The result of a speed test, used until a real run has finished."""
        self._measured[self._setup] = seconds / _megapixels(width, height)

    def seconds_for(self, meta: dict) -> Optional[float]:
        """The estimate for one video, or None if there is nothing to go by."""
        frames = meta.get("frames") or 0
        megapixels = frames * _megapixels(meta.get("width") or 0, meta.get("height") or 0)
        if not self.known or megapixels <= 0:
            return None
        # The median: one run made while the computer was busy, or paused
        # overnight, should not move the estimate.
        size = (meta.get("width"), meta.get("height"))
        rates = ([rate for run_size, rate in self._runs if run_size == size]
                 or [rate for _, rate in self._runs]
                 or [self._measured[self._setup]])
        rate = statistics.median(rates)
        return round(megapixels * rate, 1)
