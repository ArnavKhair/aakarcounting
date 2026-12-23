#!/usr/bin/env python3
"""How fast does this computer process a video?

Runs the app's own processing on part of a video for about a minute, and says
how long a 15-minute video would take. Close other programs first, and plug a
laptop in.

    python tools/speed_test.py video.mp4
"""
import argparse
import platform
import sys
import tempfile
import threading
import time
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import config  # noqa: E402

WARM_UP_FRAMES = 30  # the first frames also set the graphics chip up


def measure(model, video, seconds: float) -> tuple:
    """(frames, seconds) once the processing is up to speed."""
    from core.processor import run_single_model

    stop, times = threading.Event(), []

    def on_progress(frame, total):
        times.append(time.perf_counter())
        if len(times) > WARM_UP_FRAMES and times[-1] - times[WARM_UP_FRAMES] >= seconds:
            stop.set()

    with tempfile.TemporaryDirectory() as folder:
        # The preview is drawn as well, as it is in the app.
        run_single_model(model, str(video), folder, progress_callback=on_progress,
                         frame_callback=lambda *frame: None, stop_event=stop)
    if len(times) <= WARM_UP_FRAMES + 1:
        raise SystemExit("The video is too short to measure anything.")
    return len(times) - 1 - WARM_UP_FRAMES, times[-1] - times[WARM_UP_FRAMES]


def describe_graphics() -> str:
    import torch
    if torch.cuda.is_available():
        return torch.cuda.get_device_name()
    return "no NVIDIA card in use"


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
    frames, seconds = measure(model, args.video, args.seconds)
    speed = frames / seconds
    print(f"Computer:   {platform.system()} {platform.machine()}, {platform.processor()}")
    print(f"Runs on:    {model.device} ({describe_graphics()})")
    print(f"Video:      {size}, {fps:.1f} frames a second, checked at {config.INFERENCE_SIZE}")
    print(f"Speed:      {speed:.1f} frames a second, {speed / fps:.2f} times as fast as a person")
    print(f"15 minutes of this video take {15 * fps / speed:.1f} minutes.")


if __name__ == "__main__":
    main()
