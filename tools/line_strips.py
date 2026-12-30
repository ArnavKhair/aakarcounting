#!/usr/bin/env python3
"""Pictures for counting a clip by eye, made without any detector.

For every counting line, the pixels along the line are taken from each frame
and stacked, one row per frame. Anything that crosses the line leaves a shape
in the strip, so a clip can be counted from a handful of pictures, including
the vehicles a detector misses.

"strips" makes those pictures. "frames" shows what was at a line at given
moments, to tell what kind of vehicle a shape was.

Examples
--------
    python tools/line_strips.py strips clip.mp4 --lines debug/<...>/report.json
    python tools/line_strips.py frames clip.mp4 --lines ... --road left --at 12.4 63.0
"""
import argparse
import json
import re
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "outputs" / "comparison"

SECONDS_PER_PICTURE = 60
STRIP_WIDTH = 900      # pixels across, whatever the length of the line
ROW_HEIGHT = 2         # pixels down for each frame
MARGIN = 60            # room for the times
BAND = 5               # rows of pixels around the line that are averaged


def read_lines(report) -> list:
    render = json.loads(Path(report).read_text(encoding="utf-8"))["server_render"]
    return list(zip(render["labels"], render["lines_px"]))


def folder_for(clip) -> Path:
    return OUT / re.sub(r"[^\w-]+", "_", Path(clip).stem).strip("_") / "strips"


def line_map(start, end, width: int = STRIP_WIDTH, band: int = BAND):
    """Where to read the picture: "width" points along the line, "band" deep."""
    start, end = np.array(start, np.float32), np.array(end, np.float32)
    along = end - start
    across = np.array([-along[1], along[0]]) / max(np.linalg.norm(along), 1e-6)
    t = np.linspace(0, 1, width, dtype=np.float32)
    offsets = np.arange(band, dtype=np.float32) - band // 2
    points = start + t[None, :, None] * along + offsets[:, None, None] * across
    return points[..., 0].astype(np.float32), points[..., 1].astype(np.float32)


def read_line(frame, where) -> np.ndarray:
    """One row of pixels: the picture along the line."""
    return cv2.remap(frame, *where, cv2.INTER_LINEAR).mean(0).astype(np.uint8)


def draw_picture(rows: np.ndarray, first_frame: int, fps: float) -> np.ndarray:
    """A strip with the time down the side, a mark every 5 seconds."""
    strip = np.repeat(rows, ROW_HEIGHT, axis=0)
    picture = cv2.copyMakeBorder(strip, 0, 0, MARGIN, 0, cv2.BORDER_CONSTANT)
    for second in range(int(first_frame / fps), int((first_frame + len(rows)) / fps) + 1):
        y = int(round((second * fps - first_frame) * ROW_HEIGHT))
        if second % 5 or not 0 <= y < len(picture):
            continue
        cv2.line(picture, (MARGIN - 8, y), (MARGIN, y), (255, 255, 255), 1)
        cv2.putText(picture, str(second), (4, y + 12), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                    (255, 255, 255), 1)
    return picture


def strips(clip, roads: list, seconds: int = SECONDS_PER_PICTURE) -> list:
    cap = cv2.VideoCapture(str(clip))
    if not cap.isOpened():
        raise SystemExit(f"Cannot open {clip}")
    fps = cap.get(cv2.CAP_PROP_FPS)
    where = [line_map(*line) for _, line in roads]
    rows = [[] for _ in roads]
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        for i, points in enumerate(where):
            rows[i].append(read_line(frame, points))
    folder = folder_for(clip)
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    step = int(round(seconds * fps))
    for (label, _), road_rows in zip(roads, rows):
        for first in range(0, len(road_rows), step):
            path = folder / f"{label}_{int(round(first / fps)):04d}.jpg"
            picture = draw_picture(np.array(road_rows[first:first + step]), first, fps)
            cv2.imwrite(str(path), picture, [cv2.IMWRITE_JPEG_QUALITY, 90])
            written.append(path)
    return written


def frames(clip, line, moments: list, size: int = 420, columns: int = 4) -> np.ndarray:
    """The picture around the line at each moment, side by side."""
    cap = cv2.VideoCapture(str(clip))
    fps = cap.get(cv2.CAP_PROP_FPS)
    (x1, y1), (x2, y2) = line
    half = max(abs(x2 - x1), abs(y2 - y1)) / 2 + 120
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    tiles = []
    for moment in moments:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(moment * fps)))
        ok, frame = cap.read()
        if not ok:
            continue
        cv2.line(frame, (int(x1), int(y1)), (int(x2), int(y2)), (0, 255, 255), 1)
        height, width = frame.shape[:2]
        left, right = int(max(0, cx - half)), int(min(width, cx + half))
        top, bottom = int(max(0, cy - half * 0.6)), int(min(height, cy + half * 0.6))
        tile = frame[top:bottom, left:right]
        tile = cv2.resize(tile, (size, int(size * tile.shape[0] / tile.shape[1])))
        cv2.putText(tile, f"{moment:.1f}", (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
        tiles.append(tile)
    if not tiles:
        raise SystemExit("No frames at those moments")
    while len(tiles) % columns:
        tiles.append(np.zeros_like(tiles[0]))
    return np.vstack([np.hstack(tiles[i:i + columns]) for i in range(0, len(tiles), columns)])


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    steps = parser.add_subparsers(dest="step", required=True)
    for step in ("strips", "frames"):
        sub = steps.add_parser(step)
        sub.add_argument("clip")
        sub.add_argument("--lines", required=True, help="a debug report.json")
    steps.choices["frames"].add_argument("--road", required=True)
    steps.choices["frames"].add_argument("--at", nargs="+", type=float, required=True,
                                         help="seconds from the start")
    steps.choices["frames"].add_argument("--size", type=int, default=420)
    args = parser.parse_args()

    roads = read_lines(args.lines)
    if args.step == "strips":
        written = strips(args.clip, roads)
        print(f"{len(written)} pictures in {written[0].parent}")
        return
    line = dict(roads).get(args.road)
    if line is None:
        sys.exit(f"No road named {args.road!r}: {', '.join(label for label, _ in roads)}")
    path = folder_for(args.clip) / f"frames_{args.road}_{args.at[0]:.1f}.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), frames(args.clip, line, args.at, args.size))
    print(path)


if __name__ == "__main__":
    main()
