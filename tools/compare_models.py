#!/usr/bin/env python3
"""Which model, and which counting rules, come closest to a manual count?

Detection is slow and counting is quick, so they are separate steps. "detect"
runs the models over a clip once and saves every box. "count" replays those
boxes through the app's own tracking and counting (core.processor), so a rule
can be tried in seconds instead of an hour.

The roads and lines are the ones drawn in the app: every time the preview is
opened, the app saves them in debug/<date>_<id>/report.json.

Examples
--------
    python tools/compare_models.py detect clip.mp4
    python tools/compare_models.py count clip.mp4 --lines debug/<...>/report.json
    python tools/compare_models.py count clip.mp4 --lines ... --manual manual.csv

manual.csv has one row per road and category: road,category,count. A road
named "all" stands for the whole clip.
"""
import argparse
import csv
import json
import queue
import re
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import aakar_categories, config, processor  # noqa: E402
from core.base import BaseModel  # noqa: E402
from models._boxes import drop_double_boxes, drop_repeated_heavy  # noqa: E402

OUT = ROOT / "outputs" / "comparison"
SAVED_CONFIDENCE = 0.2  # lower than any rule worth trying


def _yolo11(**options):
    from models import yolov11s_uvh26
    return yolov11s_uvh26.create(conf=SAVED_CONFIDENCE, one_box_per_vehicle=False, **options)


def _yolo12(**options):
    from models._ultralytics import UltralyticsModel
    return UltralyticsModel(
        repo_id="iisc-aim/BMD-45", filename="weights/YOLOv12-S/best.pt",
        model_name="YOLOv12-S (BMD-45)", local_name="yolov12s_bmd45.pt",
        conf=SAVED_CONFIDENCE, one_box_per_vehicle=False, **options)


def _rtdetr(**options):
    from models import rtdetrv2s_uvh26
    return rtdetrv2s_uvh26.create(conf=SAVED_CONFIDENCE, max_overlap=1.0, **options)


# Double boxes are kept here and dropped at replay, to see what that changes.
MODELS = {
    "yolo11s": lambda: _yolo11(),
    "yolo11s-1920": lambda: _yolo11(input_size=1920),
    "yolo11s-1280": lambda: _yolo11(input_size=1280),
    "yolo11s-960": lambda: _yolo11(input_size=960),
    "yolo12s-1280": lambda: _yolo12(input_size=1280),
    "rtdetr-s": lambda: _rtdetr(),
}


def saved_path(clip, model_key: str) -> Path:
    stem = re.sub(r"[^\w-]+", "_", Path(clip).stem).strip("_")
    return OUT / stem / f"{model_key}.npz"


# ── Detect ─────────────────────────────────────────────────────────────────

def _frames(cap, limit: int):
    """Frames, read ahead on another thread so reading and detecting overlap."""
    ahead = queue.Queue(maxsize=8)

    def read():
        n = 0
        while not limit or n < limit:
            ok, frame = cap.read()
            if not ok:
                break
            ahead.put(frame)
            n += 1
        ahead.put(None)

    threading.Thread(target=read, daemon=True).start()
    while (frame := ahead.get()) is not None:
        yield frame


def detect(clip, keys: list, limit: int = 0):
    cap = processor.open_video(str(clip))
    if not cap.isOpened():
        raise SystemExit(f"Cannot open {clip}")
    fps = cap.get(cv2.CAP_PROP_FPS)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    size = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    models = {key: MODELS[key]() for key in keys}
    for model in models.values():
        model.load()
    rows = {key: [] for key in keys}
    seconds = Counter()
    n = 0
    for n, frame in enumerate(_frames(cap, limit), start=1):
        for key, model in models.items():
            started = time.perf_counter()
            found = model.detect(frame)
            seconds[key] += time.perf_counter() - started
            classes = model.native_classes
            rows[key] += [(n - 1, *d.bbox, d.confidence, classes.index(d.native_class))
                          for d in found]
        if n % 500 == 0:
            print(f"{Path(clip).stem[:30]}: {n}/{total}", flush=True)
    for key, model in models.items():
        path = saved_path(clip, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            path, rows=np.array(rows[key], dtype=np.float64).reshape(-1, 7),
            classes=np.array(model.native_classes), name=model.name, frames=n, fps=fps,
            total=total, size=size, seconds=seconds[key])
        print(f"{key}: {seconds[key] / max(n, 1) * 1000:.0f} ms a frame, {len(rows[key])} boxes")


# ── Count ──────────────────────────────────────────────────────────────────

class SavedDetections(BaseModel):
    """A "model" that reads its answers from a file made by detect()."""

    def __init__(self, path, conf: float = config.DEFAULT_CONFIDENCE,
                 one_box_per_vehicle: bool = True):
        saved = np.load(path)
        self.fps, self.frames = float(saved["fps"]), int(saved["frames"])
        self.total = int(saved["total"])
        self.size = tuple(int(v) for v in saved["size"])
        self.ms_per_frame = float(saved["seconds"]) / max(self.frames, 1) * 1000
        self._name = str(saved["name"])
        self._classes = [str(c) for c in saved["classes"]]
        rows = saved["rows"]
        rows = rows[rows[:, 5] >= conf]
        starts = np.searchsorted(rows[:, 0], np.arange(self.frames + 1))
        self._rows = [rows[a:b] for a, b in zip(starts, starts[1:])]
        self._one_box = one_box_per_vehicle

    @property
    def name(self):
        return self._name

    @property
    def native_classes(self):
        return self._classes

    def load(self):
        pass

    def detect(self, frame):
        rows = self._rows[frame.number]
        order = range(len(rows))
        if self._one_box and len(rows):
            order = drop_double_boxes(rows[:, 1:5], rows[:, 5], config.MAX_BOX_OVERLAP)
        found = [self.make_detection(tuple(int(v) for v in rows[i, 1:5]), rows[i, 5],
                                     self._classes[int(rows[i, 6])]) for i in order]
        return drop_repeated_heavy(found) if self._one_box else found


class _BlankFrame(np.ndarray):
    number = 0  # which frame of the clip it stands for


class _BlankVideo:
    """Stands in for the clip: counting needs its size and length, not its
    pictures, and decoding them would take most of the time."""

    def __init__(self, saved: SavedDetections):
        self._position, self._frames = 0, saved.frames
        self._frame = np.broadcast_to(np.uint8(0), (saved.size[1], saved.size[0], 3))
        self._values = {cv2.CAP_PROP_FPS: saved.fps, cv2.CAP_PROP_FRAME_COUNT: saved.total}

    def isOpened(self):
        return True

    def get(self, what):
        return self._values[what]

    def read(self):
        frame = self._frame.view(_BlankFrame)
        frame.number = self._position
        return (True, frame) if self.grab() else (False, None)

    def grab(self):
        self._position += 1
        return self._position <= self._frames

    def release(self):
        pass


def read_lines(report) -> tuple:
    render = json.loads(Path(report).read_text(encoding="utf-8"))["server_render"]
    return [tuple(map(tuple, line)) for line in render["lines_px"]], render["labels"]


def count(saved: SavedDetections, lines, labels) -> dict:
    """One run of the app's own counting. Returns its result."""
    with tempfile.TemporaryDirectory() as folder, \
            mock.patch.object(processor, "open_video", lambda path: _BlankVideo(saved)):
        return processor.run_single_model(saved, "clip", folder, counting_lines=lines,
                                          road_labels=labels)


def by_category(result: dict) -> dict:
    """{road: {category: count}}, with the whole clip under "all"."""
    roads = {road: aakar_categories.count_by_category(data["by_type"])
             for road, data in result["road_counts"].items()}
    roads["all"] = aakar_categories.count_by_category(result["vehicle_counts"])
    return roads


def read_manual(path) -> dict:
    """The manual count, with the categories the app cannot separate added to
    the category it counts them in."""
    roads = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            category = row["category"].strip()
            if category not in aakar_categories.CATEGORIES:
                raise SystemExit(f"{path}: unknown category {category!r}")
            category = aakar_categories.COUNTED_IN.get(category, category)
            roads.setdefault(row["road"].strip(), Counter())[category] += int(row["count"])
    if "all" not in roads:
        roads["all"] = sum(roads.values(), Counter())
    return roads


def error(counts: dict, manual: dict) -> int:
    """Vehicles in the wrong place: the differences, added up over the roads
    and categories, so that a miss here cannot hide an extra there."""
    roads = [r for r in manual if r != "all"] or ["all"]
    return sum(abs((counts[r].get(c) or 0) - manual[r].get(c, 0))
               for r in roads for c in aakar_categories.CATEGORIES)


def print_table(columns: dict):
    """columns: {heading: {category: count}}"""
    width = max(12, *(len(h) + 2 for h in columns))
    print(" " * 18 + "".join(h.rjust(width) for h in columns))
    for category in aakar_categories.CATEGORIES:
        if category not in aakar_categories.COUNTED_IN:
            print(category.ljust(18) + "".join(
                str(c.get(category) or 0).rjust(width) for c in columns.values()))
    print("Total".ljust(18) + "".join(
        str(sum(v or 0 for v in c.values())).rjust(width) for c in columns.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    steps = parser.add_subparsers(dest="step", required=True)
    for step in ("detect", "count"):
        sub = steps.add_parser(step)
        sub.add_argument("clip")
        sub.add_argument("--models", nargs="+", choices=MODELS, default=list(MODELS))
    steps.choices["detect"].add_argument("--limit", type=int, default=0, help="frames; 0 is all")
    steps.choices["count"].add_argument("--lines", required=True, help="a debug report.json")
    steps.choices["count"].add_argument("--manual", help="road,category,count")
    args = parser.parse_args()

    if args.step == "detect":
        detect(args.clip, args.models, args.limit)
        return

    lines, labels = read_lines(args.lines)
    manual = read_manual(args.manual) if args.manual else None
    results = {}
    for key in args.models:
        saved = SavedDetections(saved_path(args.clip, key))
        result = count(saved, lines, labels)
        results[key] = by_category(result)
        note = f", error {error(results[key], manual)}" if manual else ""
        print(f"{key}: {result['total_crossings']} counted, {result['crossings_rejected']} "
              f"thrown out, {saved.ms_per_frame:.0f} ms a frame{note}")
    for road in [*labels, "all"]:
        print(f"\n{road}")
        columns = {key: roads[road] for key, roads in results.items()}
        if manual and road in manual:
            columns = {"manual": manual[road], **columns}
        print_table(columns)


if __name__ == "__main__":
    main()
