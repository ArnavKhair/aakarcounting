#!/usr/bin/env python3
"""How fast does this computer process a video?

Runs the app's own processing on part of a video for about a minute, and says
how long a 15-minute video would take and which step holds it up. Close other
programs first, and plug a laptop in.

    python tools/speed_test.py video.mp4
"""
import argparse
import os
import platform
import re
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from unittest import mock

import cv2

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import config  # noqa: E402

WARM_UP_FRAMES = 30  # the first frames also set the graphics chip up


class _TimedVideo:
    """The video, with the time each read takes noted down."""

    def __init__(self, cap, timed):
        self._cap = cap
        self.read = timed("reading the video", cap.read)
        # Passing over a frame is part of reading the next one that is counted.
        self.grab = timed("reading the video", cap.grab, counts=False)

    def __getattr__(self, name):
        return getattr(self._cap, name)


def measure(model, video, seconds: float) -> tuple:
    """(frames, seconds, {step: milliseconds a frame}) once it is up to speed.

    The steps run at the same time (core/feed.py), so together they take longer
    than a frame does, and the slowest one sets the pace.
    """
    from core import processor

    stop, times = threading.Event(), []
    spent, calls = Counter(), Counter()
    at_start = {}

    def timed(step, function, counts=True):
        def run(*args, **kwargs):
            started = time.perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                spent[step] += time.perf_counter() - started
                calls[step] += counts
        return run

    def on_progress(frame, total):
        times.append(time.perf_counter())
        if len(times) == WARM_UP_FRAMES + 1:
            at_start.update(spent=spent.copy(), calls=calls.copy())
        elif len(times) > WARM_UP_FRAMES and times[-1] - times[WARM_UP_FRAMES] >= seconds:
            stop.set()

    class TimedFeed(processor.FrameFeed):
        __next__ = timed("waiting", processor.FrameFeed.__next__)

    start_helper = model.start_helper

    def ready_helper():
        """In the app it joins after a few seconds. Here it is there from the start."""
        helper = start_helper()
        if helper is not None:
            helper.wait(60)
        return helper

    open_video = processor.open_video
    with tempfile.TemporaryDirectory() as folder, \
            mock.patch.object(processor, "FrameFeed", TimedFeed), \
            mock.patch.object(processor, "open_video",
                              lambda path: _TimedVideo(open_video(path), timed)), \
            mock.patch.object(model, "start_helper", ready_helper), \
            mock.patch.object(model, "detect", timed("finding vehicles", model.detect)):
        # The preview is drawn as well, as it is in the app.
        result = processor.run_single_model(
            model, str(video), folder, progress_callback=on_progress,
            frame_callback=lambda *frame: None, stop_event=stop)
    if len(times) <= WARM_UP_FRAMES + 1:
        raise SystemExit("The video is too short to measure anything.")

    frames, total = len(times) - 1 - WARM_UP_FRAMES, times[-1] - times[WARM_UP_FRAMES]
    average = {step: (spent[step] - at_start["spent"][step]) * 1000
               / max(calls[step] - at_start["calls"][step], 1) for step in spent}
    # Counting is what the main loop does when it is not waiting for a frame.
    # Two detectors take turns, so together they need half the time for a frame.
    average["finding vehicles"] /= result["detectors"]
    average["counting"] = max(0.0, total * 1000 / frames - average.pop("waiting"))
    return frames, total, average


def describe_steps(average: dict) -> str:
    slowest = max(average, key=average.get)
    each = ", ".join(f"{step} {ms:.1f} ms" for step, ms in average.items())
    return f"{each}. Slowest: {slowest}"


def app_version() -> str:
    """The highest version in a changelog heading, as the app shows it."""
    versions = [tuple(map(int, found)) for path in (ROOT / "changelog").glob("*.md")
                for found in re.findall(r"^#+ .*?\bv(\d+)\.(\d+)\.(\d+)\b",
                                        path.read_text(encoding="utf-8"), re.MULTILINE)]
    return "v" + ".".join(map(str, max(versions))) if versions else "unknown"


def describe_hardware() -> list[str]:
    """What there is to work with. OpenVINO knows the proper names, where it is
    installed. Anything that cannot be found out is left out."""
    import torch
    names = []
    try:
        import openvino
        core = openvino.Core()
        names = [f"{device}: {core.get_property(device, 'FULL_DEVICE_NAME')}"
                 for device in core.available_devices]
    except Exception:  # not installed, or a driver it cannot talk to
        names = [platform.processor()]
    if torch.cuda.is_available():
        names.append(f"NVIDIA: {torch.cuda.get_device_name()}")
    return names


def describe_power() -> str:
    try:
        import psutil
        battery = psutil.sensors_battery()
    except Exception:  # not every system can say
        return "unknown"
    if battery is None:
        return "no battery"
    return "plugged in" if battery.power_plugged else "on battery, which is slower"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("video")
    parser.add_argument("--seconds", type=float, default=60)
    args = parser.parse_args()

    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        raise SystemExit(f"Cannot open {args.video}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    size = f"{cap.get(cv2.CAP_PROP_FRAME_WIDTH):.0f}x{cap.get(cv2.CAP_PROP_FRAME_HEIGHT):.0f}"
    cap.release()

    from models import create
    model = create("yolov11s_uvh26")
    model.load()
    print(f"Measuring for {args.seconds:.0f} seconds...")
    frames, seconds, steps = measure(model, args.video, args.seconds)
    speed = frames / seconds
    counted_fps = fps / config.frame_step(fps)

    import torch
    print(f"Version:    {app_version()}, PyTorch {torch.__version__}")
    print(f"Computer:   {platform.system()} {platform.release()} {platform.machine()}, "
          f"{os.cpu_count()} processor threads, {describe_power()}")
    print(f"Hardware:   {'; '.join(describe_hardware())}")
    print(f"Runs on:    {model.device}")
    print(f"Video:      {size}, {fps:.1f} frames a second, counted on {counted_fps:.1f}, "
          f"checked at {config.INFERENCE_SIZE}")
    print(f"Speed:      {speed:.1f} frames a second, {speed / counted_fps:.2f} times as fast as a person")
    print(f"Each frame: {describe_steps(steps)}")
    print(f"15 minutes of this video take {15 * counted_fps / speed:.1f} minutes.")


if __name__ == "__main__":
    main()
