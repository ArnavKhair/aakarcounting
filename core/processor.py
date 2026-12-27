"""Video processing pipeline: detect -> track -> count crossings -> write.

Model-agnostic. Anything implementing core.base.BaseModel runs through here.

Counting measures vehicles that CROSS THE LINE, not vehicles present in the
frame. A parked car, a vehicle that only ever appears in the background, and a
detection that flickers for two frames all contribute nothing. That matches
how a traffic survey is counted by hand, so the numbers are directly
comparable to manual counts.

Every counted vehicle is recorded twice: in its model's own vocabulary and in
the shared canonical taxonomy (core.taxonomy).
"""
import csv
import json
import math
import os
import shutil
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import cv2
import numpy as np
import supervision as sv

from supervision.detection.utils.iou_and_nms import box_iou_batch
from supervision.tracker.byte_tracker import matching

from core import config, overlay, taxonomy
from core.base import BaseModel
from core.feed import FrameFeed
from core.video import EveryNth, open_video


@dataclass
class TrackedDetection:
    """A detection after it has been through the tracker."""

    bbox: tuple[float, float, float, float]
    tracker_id: int
    native_class: str
    canonical_class: str
    confidence: float


@dataclass
class TrackRecord:
    """What we accumulate about one tracker_id over its lifetime."""

    frames_seen: int = 0
    class_votes: Counter = field(default_factory=Counter)
    confidence_sum: float = 0.0
    first_frame: int | None = None
    last_frame: int | None = None
    first_centre: tuple[float, float] | None = None
    size_sum: float = 0.0
    # The furthest it has been from where it was first seen, as a multiple of
    # its own size. Never goes down: what has moved once is not a hut.
    moved: float = 0.0

    def observe(self, frame_num: int, native_class: str, confidence: float, bbox):
        self.frames_seen += 1
        self.confidence_sum += confidence
        if self.first_frame is None:
            self.first_frame = frame_num
        self.last_frame = frame_num

        x1, y1, x2, y2 = (float(v) for v in bbox)
        centre = ((x1 + x2) / 2, (y1 + y2) / 2)
        if self.first_centre is None:
            self.first_centre = centre
        across = math.dist((x1, y1), (x2, y2))
        self.class_votes[native_class] += across
        self.size_sum += across
        # The average size, because one frame's box can shrink to a sliver
        # behind a passing truck and make a small shake look like a long way.
        size = self.size_sum / self.frames_seen
        if size > 0:
            self.moved = max(self.moved, math.dist(centre, self.first_centre) / size)

    @property
    def voted_class(self) -> str:
        """The class this track was called most across its whole life, where a
        frame counts for more the larger the vehicle is in it.

        A single frame's label is noisy -- a car briefly reads as an LCV, a
        two-wheeler as a bicycle. Voting over the trajectory is what one
        vehicle, one class actually requires.

        Far away, the front of a truck looks like a bus, and there are more far
        frames than near ones. Weighing by size changed 18 labels on three
        clips: 16 for the better and none for the worse. Weighing by area got
        8 wrong, because the very nearest boxes are cut off.
        """
        return self.class_votes.most_common(1)[0][0]

    @property
    def mean_confidence(self) -> float:
        return self.confidence_sum / self.frames_seen if self.frames_seen else 0.0

    @property
    def has_moved(self) -> bool:
        return self.moved >= config.MIN_MOVE

    def still_there(self, crossed_at: int, fps: float) -> bool:
        """Whether it stayed where it was long after it "crossed" the line."""
        return (not self.has_moved
                and (self.last_frame - crossed_at) / fps >= config.STILL_SECONDS)


class Tracker(sv.ByteTrack):
    """ByteTrack that gives every box the id of the track it was matched to.

    supervision's own matches the boxes to the tracks a second time to hand the
    ids out, and leaves a box without one if it overlaps the track's own idea of
    where the vehicle is by less than half. That idea trails behind a vehicle
    that has just come into view at speed, so it was followed for up to a second
    without the rest of the software hearing of it, often until it was past the
    line.
    """

    def update_with_detections(self, detections: sv.Detections) -> sv.Detections:
        boxes = np.hstack((detections.xyxy, detections.confidence[:, np.newaxis]))
        tracks = self.update_with_tensors(tensors=boxes)
        found = detections.select(slice(None))
        found.tracker_id = np.full(len(detections), -1, dtype=int)
        if tracks and len(detections):
            distance = 1 - box_iou_batch(boxes[:, :4], np.asarray([t.tlbr for t in tracks]))
            # Every track handed back was matched to one box of this frame, and
            # took over its score. Overlap only decides between equal scores.
            other = boxes[:, 4][:, np.newaxis] != np.asarray([t.score for t in tracks])
            distance[other] = 9
            for box, track in matching.linear_assignment(distance, 1.5)[0]:
                found.tracker_id[box] = int(tracks[track].external_track_id)
        return found.select(found.tracker_id != -1)


class CountingLine(sv.LineZone):
    """A line that remembers which side of it every vehicle was last seen on.

    supervision's own forgets a vehicle that is missing for two frames. The
    tracker often loses fast vehicles close to the camera for longer than that,
    and finds them again, with the same id, on the other side. Their crossing
    was then never counted. An id is never given to a second vehicle, so
    remembering does not mix two up.
    """

    def _evict_stale_crossing_history(self, current_keys):
        pass


def _area(box) -> float:
    return (box[2] - box[0]) * (box[3] - box[1])


def _centred(a, b) -> bool:
    """Whether the middle of each box is inside the other."""
    def inside(a, b):
        x, y = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2
        return b[0] <= x <= b[2] and b[1] <= y <= b[3]
    return inside(a, b) and inside(b, a)


class HiddenCrossings:
    """Vehicles that crossed a line while hidden behind another one.

    In a queue, a truck hides the vehicles behind it as they reach the line, and
    they are first seen just past it. The line only counts what it has seen on
    both sides. So a vehicle also counts if it is first seen just past the line,
    then drives on, away from it, on a road where nearly everyone goes that way.

    It does not count if it is a new box on a vehicle that is already followed,
    or if it may be a vehicle that crossed and was then lost from sight there.
    """

    def __init__(self, state: dict | None = None):
        state = state or {}
        # line -> crossings that ended on the one side, and on the other
        self.ways = {int(k): list(v) for k, v in state.get("ways", {}).items()}
        # line -> the tracks whose vehicle has been over it
        self.over = defaultdict(set, {int(k): set(v) for k, v in state.get("over", {}).items()})
        # track -> [last frame, box], for the tracks of the last few seconds
        self.last_seen = {int(k): v for k, v in state.get("last_seen", {}).items()}
        # (track, line) -> how it was first seen past the line
        self.waiting = {}
        # The same from before a restart, when everything on the road gets a new
        # id: [box it was last seen in, line, how it was first seen]
        self.restored = [list(r) for r in state.get("waiting", [])]
        self.began = None

    def state(self) -> dict:
        return {"ways": self.ways, "over": {k: sorted(v) for k, v in self.over.items()},
                "last_seen": self.last_seen,
                "waiting": [[self.last_seen[t][1], i, seen]
                            for (t, i), seen in self.waiting.items() if t in self.last_seen]}

    @staticmethod
    def _place(line, box) -> tuple[float, float]:
        """How far the middle of the box is from the line, with a sign for the
        side, and where along the line that is: 0 at its start, 1 at its end."""
        start, end = line.vector.start, line.vector.end
        dx, dy = end.x - start.x, end.y - start.y
        length = math.hypot(dx, dy) or 1.0
        x, y = (box[0] + box[2]) / 2 - start.x, (box[1] + box[3]) / 2 - start.y
        return (y * dx - x * dy) / length, (x * dx + y * dy) / length ** 2

    def _way(self, line_index: int) -> int:
        """The side nearly everyone ends up on, or 0 if there is none yet."""
        a, b = self.ways.get(line_index, (0, 0))
        if a + b < config.HIDDEN_MIN_CROSSINGS or max(a, b) < config.HIDDEN_ONE_WAY * (a + b):
            return 0
        return 1 if a > b else -1

    def update(self, frame_num: int, fps: float, detections, crossed: dict,
               lines: list, first_seen, wheels) -> list[tuple[int, int]]:
        """Take in one frame. crossed is the line each track crossed in it, and
        first_seen says whether a track is new. Returns (track, line) for each
        vehicle that turns out to have crossed unseen."""
        if self.began is None:
            self.began = frame_num
        boxes = {int(t): [float(v) for v in b]
                 for t, b in zip(detections.tracker_id, detections.xyxy)}
        for track, line_index in crossed.items():
            # Only the first time: one that waits on the line shakes across it.
            if track not in self.over[line_index]:
                side = self._place(lines[line_index], boxes[track])[0]
                self.ways.setdefault(line_index, [0, 0])[0 if side > 0 else 1] += 1
                self.over[line_index].add(track)
            for index in range(len(lines)):
                self.waiting.pop((track, index), None)

        if frame_num - self.began > config.HIDDEN_START_SECONDS * fps:
            self.restored = []
        new = [t for t in boxes if first_seen(t) and t not in crossed]
        for track in new:
            self._first_sight(track, frame_num, fps, boxes, new, lines)

        found = []
        for (track, index), seen in list(self.waiting.items()):
            if track not in boxes:
                continue
            distance = self._place(lines[index], boxes[track])[0] * seen["side"]
            if (distance - seen["distance"] < config.HIDDEN_MOVE * seen["size"]
                    or self._way(index) != seen["side"]):
                continue
            del self.waiting[track, index]
            # Lost where this one was found: the same vehicle under a new id. In
            # a queue the next vehicle turns up there too, so it must also be of
            # the same kind, and one lost vehicle can only be found once.
            known = next((t for t in seen["lost_here"]
                          if t in self.over[index]
                          and self.last_seen.get(t, (0,))[0] <= seen["frame"] + 2
                          and wheels(t) == wheels(track)), None)
            if known is not None:
                self.over[index].discard(known)
            if known is not None or seen["counts"]:
                self.over[index].add(track)
            if seen["counts"] and known is None:
                found.append((track, index))
                for other in range(len(lines)):
                    self.waiting.pop((track, other), None)

        for track, box in boxes.items():
            self.last_seen[track] = [frame_num, box]
        oldest = frame_num - config.HIDDEN_SECONDS * fps
        needed = {t for seen in self.waiting.values() for t in seen["lost_here"]}
        self.last_seen = {t: v for t, v in self.last_seen.items()
                          if v[0] >= oldest or t in needed}
        return found

    def _first_sight(self, track, frame_num, fps, boxes, new, lines):
        box = boxes[track]
        size = math.dist(box[:2], box[2:])
        others = [b for t, b in boxes.items() if t not in new]
        if others and box_iou_batch(np.array([box]), np.array(others)).max() > config.HIDDEN_OVERLAP:
            return
        same = [r for r in self.restored if box_iou_batch(
            np.array([box]), np.array([r[0]])).max() > config.HIDDEN_OVERLAP]
        if same:
            for restored in same:
                self.restored.remove(restored)
                self.waiting[track, restored[1]] = restored[2]
            return
        # A vehicle close to the camera sometimes gets a second box, as large as
        # the detector can draw, around the one it has. That overlaps by less.
        if any(_centred(box, b) and _area(box) >= config.HIDDEN_LARGER * _area(b) for b in others):
            return
        near = [i for i, line in enumerate(lines)
                if 0 <= self._place(line, box)[1] <= 1
                and 0 < abs(self._place(line, box)[0]) <= config.HIDDEN_DISTANCE * size]
        if not near:
            return
        middle = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        lost_here = [
            t for t, (last, b) in self.last_seen.items()
            if frame_num - last <= config.HIDDEN_SECONDS * fps
            and math.dist(middle, ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)) <= size
        ]
        for index in near:
            distance = self._place(lines[index], box)[0]
            side = 1 if distance > 0 else -1
            self.waiting[track, index] = {
                "frame": frame_num, "side": side,
                "distance": abs(distance), "size": size,
                # Traffic does not go backwards: what turns up behind the place
                # where a vehicle was lost is the next one.
                "lost_here": [t for t in lost_here if abs(distance) >= side * self._place(
                    lines[index], self.last_seen[t][1])[0] - config.HIDDEN_BEHIND * size],
                # Everything on the road is new when the video starts.
                "counts": frame_num - self.began >= config.HIDDEN_START_SECONDS * fps,
            }


class ClassIndex:
    """Two-way map between class names and the integer ids supervision needs.

    Detections must carry class_id through ByteTrack; without it the tracker
    reorders and drops rows while the caller's class list does not, and labels
    end up on the wrong boxes.
    """

    def __init__(self):
        self._names: list[str] = []
        self._ids: dict[str, int] = {}

    def id_for(self, name: str) -> int:
        if name not in self._ids:
            self._ids[name] = len(self._names)
            self._names.append(name)
        return self._ids[name]

    def name_for(self, class_id: int) -> str:
        return self._names[int(class_id)]


def _safe_filename(name: str) -> str:
    return "".join(
        c if (c.isalnum() or c in "-_") else "_" for c in name.replace(" ", "_")
    ).strip("_")


# Bumped when the on-disk shape changes incompatibly. A checkpoint written by
# an older build is not resumable and is ignored rather than misread.
CHECKPOINT_VERSION = 2

_CHECKPOINT_NAME = "checkpoint.json"
_BACKUP_NAME = "checkpoint.json.bak"

# Keys a checkpoint must have to be usable. A file missing any of these was
# written by something else, or truncated.
_REQUIRED_KEYS = ("frame_num", "crossing_events", "counted_crossings", "tracks")


def _checkpoint_paths(output_dir: str) -> tuple[str, str]:
    return (
        os.path.join(output_dir, _CHECKPOINT_NAME),
        os.path.join(output_dir, _BACKUP_NAME),
    )


def build_fingerprint(video_path: str, fps: float, counting_lines=None,
                      road_labels=None) -> dict:
    """Identify the run a checkpoint belongs to.

    Resuming a checkpoint against a different video, or against different
    counting lines, would produce numbers that look valid and are not -- the
    crossings in the checkpoint were counted against lines that are no longer
    there. The fingerprint is compared on resume and a mismatch is refused.
    """
    return {
        "video_path": os.path.abspath(video_path),
        "fps": round(float(fps), 3),
        "lines": [
            [[int(p1[0]), int(p1[1])], [int(p2[0]), int(p2[1])]]
            for (p1, p2) in (counting_lines or [])
        ],
        "labels": [str(label) for label in (road_labels or [])],
    }


def fingerprint_mismatch(checkpoint: dict, fingerprint: dict,
                         fields: tuple[str, ...] | None = None) -> str | None:
    """Return a human-readable reason the checkpoint cannot be resumed, or None.

    fields restricts the comparison. The upload screen does not know the
    counting lines yet -- those are drawn on the next screen -- so it can only
    check the video and the frame rate, and the full check happens when the
    run actually starts.
    """
    if not checkpoint:
        return "no checkpoint"
    if checkpoint.get("checkpoint_version") != CHECKPOINT_VERSION:
        return (f"checkpoint was written by a different version "
                f"(v{checkpoint.get('checkpoint_version')} vs v{CHECKPOINT_VERSION})")

    saved = checkpoint.get("fingerprint") or {}
    if not saved:
        return "checkpoint has no run fingerprint"

    checks = (
        ("video_path", "video"), ("fps", "frame rate"),
        ("lines", "counting lines"), ("labels", "road labels"),
    )
    for key, label in checks:
        if fields is not None and key not in fields:
            continue
        if saved.get(key) != fingerprint.get(key):
            return f"{label} changed since the checkpoint was written"
    return None


def _save_checkpoint(output_dir: str, frame_num: int, crossing_events: list,
                     counted_crossings: set, tracks: dict, total_detections: int,
                     total_frames: int = 0, fingerprint: dict | None = None,
                     elapsed_seconds: float = 0.0, overlaps: dict | None = None,
                     hidden: HiddenCrossings | None = None):
    """Write processing state to disk for crash recovery.

    The write is atomic: state goes to a temp file, is flushed to the platter,
    and is then renamed over the live checkpoint. A kill partway through
    therefore leaves either the previous checkpoint or the new one, never a
    half-written file that cannot be parsed.

    The previous checkpoint is kept as a .bak so a corrupt live file still
    leaves something to resume from.
    """
    path, backup = _checkpoint_paths(output_dir)
    data = {
        "checkpoint_version": CHECKPOINT_VERSION,
        "frame_num": frame_num,
        "total_frames": total_frames,
        "elapsed_seconds": elapsed_seconds,
        "crossing_events": crossing_events,
        "counted_crossings": list(counted_crossings),
        "tracks": {
            str(tid): {
                "frames_seen": rec.frames_seen,
                "class_votes": dict(rec.class_votes),
                "confidence_sum": rec.confidence_sum,
                "first_frame": rec.first_frame,
                "last_frame": rec.last_frame,
                "first_centre": rec.first_centre,
                "size_sum": rec.size_sum,
                "moved": rec.moved,
            }
            for tid, rec in tracks.items()
        },
        "overlaps": [[a, b, n] for (a, b), n in (overlaps or {}).items()],
        "hidden": hidden.state() if hidden else {},
        "total_detections": total_detections,
        "fingerprint": fingerprint or {},
    }

    os.makedirs(output_dir, exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())

    # Keep the last known-good copy before the live file is replaced.
    if os.path.exists(path):
        try:
            shutil.copy2(path, backup)
        except OSError:
            pass

    os.replace(tmp_path, path)

    # fsync the directory so the rename itself survives a power loss, not
    # just the bytes inside the file.
    try:
        dir_fd = os.open(output_dir, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _read_checkpoint_file(path: str) -> dict | None:
    """Parse one checkpoint file. Returns None if it is missing or unusable."""
    if not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None

    if not isinstance(data, dict):
        return None
    if any(key not in data for key in _REQUIRED_KEYS):
        return None

    try:
        tracks = {}
        for tid_str, rec_data in data["tracks"].items():
            rec = TrackRecord(
                frames_seen=rec_data["frames_seen"],
                confidence_sum=rec_data["confidence_sum"],
                first_frame=rec_data.get("first_frame"),
                last_frame=rec_data.get("last_frame"),
                # A checkpoint from v1.4.0 does not say whether it moved. Count
                # and show it, as v1.4.0 did.
                size_sum=rec_data.get("size_sum", 0.0),
                moved=rec_data.get("moved", config.MIN_MOVE),
            )
            if rec_data.get("first_centre"):
                rec.first_centre = tuple(rec_data["first_centre"])
            rec.class_votes = Counter(rec_data.get("class_votes", {}))
            tracks[int(tid_str)] = rec
        data["tracks"] = tracks
        data["counted_crossings"] = set(
            tuple(c) for c in data.get("counted_crossings", [])
        )
        data["overlaps"] = Counter({(a, b): n for a, b, n in data.get("overlaps", [])})
        data["hidden"] = HiddenCrossings(data.get("hidden"))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None

    return data


def _load_checkpoint(output_dir: str) -> dict | None:
    """Load checkpoint state, falling back to the backup if the live file is bad.

    A crash during a non-atomic write used to leave truncated JSON, and the
    parse error took the whole resume path down with it. A corrupt checkpoint
    is now a missing checkpoint.
    """
    path, backup = _checkpoint_paths(output_dir)
    for candidate in (path, backup):
        data = _read_checkpoint_file(candidate)
        if data is not None:
            return data
    return None


def load_checkpoint(output_dir: str) -> dict | None:
    """Public interface: check if a checkpoint exists and return its frame number."""
    return _load_checkpoint(output_dir)


def delete_checkpoint(output_dir: str):
    """Remove checkpoint files after successful completion or a fresh start."""
    for path in _checkpoint_paths(output_dir):
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass
    tmp_path = os.path.join(output_dir, _CHECKPOINT_NAME + ".tmp")
    if os.path.exists(tmp_path):
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def _reserve_tracker_ids(tracker, next_free_id: int):
    """Make the tracker hand out tracker ids above an already-used range.

    supervision's ByteTrack assigns external ids from a counter that starts
    at 1 (supervision/tracker/byte_tracker/core.py). A resumed run builds a
    fresh tracker, so without this the new run reissues ids 1, 2, 3... and
    those collide with the ids restored from the checkpoint. The collision is
    silent and it costs counts: a new vehicle is merged into an old vehicle's
    track record, and the crossing dedup -- keyed on (tracker_id, line) --
    discards the new vehicle's crossing as if it had already been counted.

    Failing to reserve the ids is not something to paper over, so this raises
    rather than resuming into a run that would report the wrong number.
    """
    counter = getattr(tracker, "external_id_counter", None)
    if counter is None or not hasattr(counter, "_id"):
        raise RuntimeError(
            "Cannot resume: this build of supervision does not expose the "
            "tracker's id counter, so new tracks could reuse ids from the "
            "checkpoint and corrupt the counts. Start a fresh run instead."
        )
    counter._id = max(next_free_id, counter._id)
    if counter._id < next_free_id:
        raise RuntimeError(
            "Cannot resume: failed to reserve tracker ids above the "
            "checkpointed range. Start a fresh run instead."
        )


def run_single_model(model: BaseModel, video_path: str, output_dir: str,
                     progress_callback=None, status_callback=None,
                     frame_callback=None, stop_event=None,
                     counting_lines=None, road_labels=None,
                     checkpoint_callback=None, resume_frame=None,
                     pause_event=None, resume_event=None,
                     pause_callback=None, resume_callback=None,
                     live_state: dict | None = None) -> dict:
    """Run one model over the whole video, counting line crossings.

    counting_lines: optional list of ((sx, sy), (ex, ey)) pixel coordinate
    tuples defining user-drawn counting lines. When provided, these replace
    the default horizontal line at config.LINE_POSITION.
    road_labels: optional list of road name strings, one per counting line.
    checkpoint_callback: optional fn(frame_num, total_frames) called after checkpoint save.
    resume_frame: if provided, resume processing from this frame number.
    pause_event: set to ask the run to pause. The run holds its position,
        writes a checkpoint, and waits.
    resume_event: set to let a paused run carry on.
    pause_callback: optional fn(frame_num, total_frames) called when the run pauses.
    resume_callback: optional fn(frame_num, total_frames) called when the run resumes.
    live_state: optional dict the caller keeps between a stopped run and the
        one that resumes it. The tracker cannot be written to a checkpoint, and
        without it every vehicle in view at the stop comes back as a new one:
        its track is split in two, and the half that crosses the line may be
        too short or too uncertain to count. Passing the same dict to both runs
        carries the tracker over, so the stop leaves no mark on the counts.
    """
    safe_name = _safe_filename(model.name)
    os.makedirs(output_dir, exist_ok=True)
    detections_csv = os.path.join(output_dir, f"vehicle_counts_{safe_name}.csv")
    crossings_csv = os.path.join(output_dir, f"crossings_{safe_name}.csv")

    cap = open_video(video_path)
    if not cap.isOpened():
        raise ValueError(f"Cannot open video: {video_path}")

    # From here on, a video of 30 frames a second is one of 15. Frame numbers are
    # turned back into those of the file where they are written down.
    step = config.frame_step(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    if step > 1:
        cap = EveryNth(cap, step)

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0 / step
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fingerprint = build_fingerprint(video_path, fps, counting_lines, road_labels)

    tracker = Tracker(
        frame_rate=fps,
        track_activation_threshold=config.TRACK_ACTIVATION_THRESHOLD,
        minimum_matching_threshold=config.MINIMUM_MATCHING_THRESHOLD,
        lost_track_buffer=config.LOST_TRACK_BUFFER,
        minimum_consecutive_frames=config.MINIMUM_CONSECUTIVE_FRAMES,
    )
    smoother = sv.DetectionsSmoother(length=config.SMOOTHER_LENGTH)
    class_index = ClassIndex()

    # Built from the first decoded frame.
    line_zones = []  # list of CountingLine
    line_y = None  # fallback horizontal line y
    use_custom_lines = counting_lines is not None and len(counting_lines) > 0

    # The preview is a view for the operator, not the work. Throttle it to a
    # fixed rate in preview frames per second of video, so the cost of the
    # preview does not scale with the frame rate of the source.
    preview_interval = max(1, int(round(fps / max(config.PREVIEW_FPS, 0.1))))

    # The per-detection log is written as it is produced rather than being
    # held in memory and written at the end. An hour of footage is over a
    # hundred thousand detections, which is a list of dicts that never needed
    # to exist. A resumed run appends to the file the interrupted run left.
    resuming = resume_frame is not None and resume_frame > 0
    append_to_csv = resuming and os.path.exists(detections_csv)
    detections_file = open(detections_csv, "a" if append_to_csv else "w", newline="")
    csv_writer = csv.DictWriter(detections_file, fieldnames=[
        "frame", "timestamp", "tracker_id",
        "vehicle_type", "canonical_class", "confidence",
    ])
    if not append_to_csv:
        csv_writer.writeheader()
        detections_file.flush()

    tracks: dict[int, TrackRecord] = defaultdict(TrackRecord)
    crossing_events = []   # one entry per line crossing, class resolved at the end
    counted_crossings: set[tuple[int, int]] = set()  # (tracker_id, line_zone_index) — dedup
    overlaps = Counter()   # (tracker_id, tracker_id) -> frames their boxes overlapped
    hidden = HiddenCrossings()
    total_detections = 0
    frame_num = 0
    elapsed_before = 0.0   # time an earlier, stopped run already spent

    # Resume from checkpoint if provided
    if resume_frame is not None and resume_frame > 0:
        checkpoint = _load_checkpoint(output_dir)
        if checkpoint:
            mismatch = fingerprint_mismatch(checkpoint, fingerprint)
            if mismatch:
                raise ValueError(
                    f"Cannot resume: {mismatch}. Start a fresh run instead."
                )

            crossing_events = checkpoint["crossing_events"]
            counted_crossings = checkpoint["counted_crossings"]
            tracks = defaultdict(TrackRecord, checkpoint["tracks"])
            overlaps = checkpoint["overlaps"]
            hidden = checkpoint["hidden"]
            total_detections = checkpoint["total_detections"]
            frame_num = checkpoint["frame_num"]
            elapsed_before = checkpoint.get("elapsed_seconds", 0.0)

            if live_state and live_state["frame_num"] == frame_num:
                tracker = live_state["tracker"]
                smoother = live_state["smoother"]
                class_index = live_state["class_index"]
                line_zones = live_state["line_zones"]
                hidden = live_state["hidden"]
            else:
                # Keep the new run's tracker ids clear of the restored ones.
                _reserve_tracker_ids(tracker, max(tracks.keys(), default=0) + 1)

            # Play up to the frame instead of jumping to it. In recordings with
            # uneven frame times, as CCTV often has, OpenCV's jump lands several
            # frames off and still reports the frame that was asked for. This
            # takes under a minute even near the end of a 15-minute 2880x1620
            # video. When it is stopped again here, the loop below saves the
            # same position.
            if status_callback:
                status_callback(f"[{model.name}] Going back to where the video was stopped...")
            for _ in range(frame_num):
                if (stop_event and stop_event.is_set()) or not cap.grab():
                    break

            if status_callback:
                status_callback(f"[{model.name}] Resumed from frame {frame_num}")

    # Moved back by the time already spent, and forward by every pause, so that
    # now - start_time is always the time spent processing.
    start_time = time.time() - elapsed_before
    partial = False

    # Works ahead of the loop below, which alone decides what has been counted:
    # on a stop, the frames read ahead are dropped and read again on resuming.
    feed = FrameFeed(cap, model.detect, helper=model.start_helper())
    try:
        while True:
            if stop_event and stop_event.is_set():
                partial = True
                _save_checkpoint(output_dir, frame_num, crossing_events,
                               counted_crossings, tracks, total_detections,
                               total_frames=total_frames, fingerprint=fingerprint,
                               elapsed_seconds=time.time() - start_time,
                               overlaps=overlaps, hidden=hidden)
                break

            if pause_event is not None and pause_event.is_set():
                # Hold the position rather than tearing the run down: the model
                # stays loaded and the video stays open, so resuming is instant
                # and costs nothing to set up. The checkpoint written here is
                # what a later resume from the upload screen would pick up.
                _save_checkpoint(output_dir, frame_num, crossing_events,
                               counted_crossings, tracks, total_detections,
                               total_frames=total_frames, fingerprint=fingerprint,
                               elapsed_seconds=time.time() - start_time,
                               overlaps=overlaps, hidden=hidden)
                if checkpoint_callback:
                    checkpoint_callback(frame_num, total_frames)
                if pause_callback:
                    pause_callback(frame_num, total_frames)
                if status_callback:
                    status_callback(f"[{model.name}] Paused at frame {frame_num}")

                paused_at = time.time()
                while True:
                    if resume_event is not None and resume_event.wait(0.2):
                        break
                    if stop_event is not None and stop_event.is_set():
                        break
                start_time += time.time() - paused_at
                if resume_event is not None:
                    resume_event.clear()
                if pause_event is not None:
                    pause_event.clear()

                if stop_event is not None and stop_event.is_set():
                    partial = True
                    break
                if resume_callback:
                    resume_callback(frame_num, total_frames)
                if status_callback:
                    status_callback(f"[{model.name}] Resumed at frame {frame_num}")

            upcoming = next(feed, None)
            if upcoming is None:
                break
            frame, detections = upcoming

            if not line_zones:
                height, width = frame.shape[:2]
                if use_custom_lines:
                    # The lines the user drew
                    for (start_pt, end_pt) in counting_lines:
                        line_zones.append(CountingLine(
                            start=sv.Point(x=start_pt[0], y=start_pt[1]),
                            end=sv.Point(x=end_pt[0], y=end_pt[1]),
                            triggering_anchors=(sv.Position.CENTER,),
                            minimum_crossing_threshold=0,
                        ))
                else:
                    # Fallback: default horizontal line
                    line_y = int(height * config.LINE_POSITION)
                    line_zones = [CountingLine(
                        start=sv.Point(x=0, y=line_y),
                        end=sv.Point(x=width, y=line_y),
                        triggering_anchors=(sv.Position.CENTER,),
                        minimum_crossing_threshold=0,
                    )]

            tracked: list[TrackedDetection] = []

            if detections:
                sv_detections = sv.Detections(
                    xyxy=np.array([d.bbox for d in detections], dtype=np.float32),
                    confidence=np.array([d.confidence for d in detections], dtype=np.float32),
                    class_id=np.array(
                        [class_index.id_for(d.native_class) for d in detections], dtype=int
                    ),
                )
                sv_detections = tracker.update_with_detections(sv_detections)
                sv_detections = smoother.update_with_detections(sv_detections)

                # Trigger all line zones and track which zone each detection crossed
                any_crossed = np.zeros(len(sv_detections), dtype=bool)
                detection_zone_index = np.full(len(sv_detections), -1, dtype=int)
                for zone_idx, lz in enumerate(line_zones):
                    c_in, c_out = lz.trigger(sv_detections)
                    c_crossed = c_in | c_out
                    # If this detection crossed and hasn't been assigned a zone yet, assign it
                    newly_crossed = c_crossed & (detection_zone_index == -1)
                    detection_zone_index[newly_crossed] = zone_idx
                    any_crossed |= c_crossed

                crossed = {int(sv_detections.tracker_id[i]): int(detection_zone_index[i])
                           for i in np.flatnonzero(any_crossed)}
                for tracker_id, zone_idx in hidden.update(
                        frame_num, fps, sv_detections, crossed, line_zones,
                        lambda t: t not in tracks,
                        lambda t: taxonomy.wheels(tracks[t].voted_class) if t in tracks else None):
                    i = int(np.flatnonzero(sv_detections.tracker_id == tracker_id)[0])
                    any_crossed[i], detection_zone_index[i] = True, zone_idx

                for i in range(len(sv_detections)):
                    tracker_id = int(sv_detections.tracker_id[i])
                    native_class = class_index.name_for(sv_detections.class_id[i])
                    canonical_class = taxonomy.to_canonical(native_class)
                    confidence = float(sv_detections.confidence[i])

                    total_detections += 1
                    tracks[tracker_id].observe(frame_num, native_class, confidence,
                                               sv_detections.xyxy[i])

                    if any_crossed[i]:
                        dedup_key = (tracker_id, int(detection_zone_index[i]))
                        if dedup_key not in counted_crossings:
                            counted_crossings.add(dedup_key)
                            crossing_events.append({
                                "tracker_id": tracker_id,
                                "frame": frame_num,
                                "timestamp": round(frame_num / fps, 3),
                                "line_zone_index": int(detection_zone_index[i]),
                            })

                    csv_writer.writerow({
                        "frame": frame_num * step,
                        "timestamp": round(frame_num / fps, 3),
                        "tracker_id": tracker_id,
                        "vehicle_type": native_class,
                        "canonical_class": canonical_class,
                        "confidence": round(confidence, 4),
                    })

                    tracked.append(TrackedDetection(
                        bbox=tuple(sv_detections.xyxy[i]),
                        tracker_id=tracker_id,
                        native_class=native_class,
                        canonical_class=canonical_class,
                        confidence=confidence,
                    ))

                overlaps.update(_overlapping_pairs(sv_detections))

            if frame_callback and frame_num % preview_interval == 0:
                # The same rules as the report, so the two do not disagree.
                counted_so_far, _ = _sort_crossings(crossing_events, tracks, overlaps, fps)
                live_by_line = Counter(e["line_zone_index"] for e in counted_so_far)
                # Per-road live counts
                live_road_counts = {}
                for zi in range(len(line_zones)):
                    label = road_labels[zi] if road_labels and zi < len(road_labels) else f"Road {zi + 1}"
                    live_road_counts[label] = live_by_line[zi]
                frame_callback(
                    overlay.draw(
                        frame,
                        # A hut the detector takes for a truck never moves.
                        [d for d in tracked if tracks[d.tracker_id].has_moved],
                        line_y,
                        model.name, frame_num, total_frames,
                        counted=len(counted_so_far),
                        counting_lines=[
                            (lz.vector.start.x, lz.vector.start.y, lz.vector.end.x, lz.vector.end.y)
                            for lz in line_zones
                        ] if use_custom_lines else None,
                        road_labels=road_labels,
                        road_counts=live_road_counts,
                    ),
                    frame_num,
                    total_frames,
                )

            frame_num += 1
            if progress_callback:
                progress_callback(frame_num, total_frames)
            if status_callback and frame_num % 30 == 0:
                status_callback(f"[{model.name}] Frame {frame_num}/{total_frames}")

            # Periodic checkpoint save
            if config.CHECKPOINT_INTERVAL > 0 and frame_num % config.CHECKPOINT_INTERVAL == 0:
                _save_checkpoint(output_dir, frame_num, crossing_events,
                               counted_crossings, tracks, total_detections,
                               total_frames=total_frames, fingerprint=fingerprint,
                               elapsed_seconds=time.time() - start_time,
                               overlaps=overlaps, hidden=hidden)
                if checkpoint_callback:
                    checkpoint_callback(frame_num, total_frames)
                # Push the detection log to disk alongside the checkpoint, so
                # a run that is killed loses at most one interval of rows.
                detections_file.flush()
    finally:
        elapsed = time.time() - start_time
        feed.close()
        if not detections_file.closed:
            detections_file.flush()
            detections_file.close()

    cap.release()

    # Only a run that reached the end of the video is finished. A run that
    # was stopped or paused still has work to do, and its checkpoint is the
    # only way back to it -- deleting it here would make the whole resume
    # path unreachable.
    if not partial:
        delete_checkpoint(output_dir)

    if live_state is not None:
        live_state.clear()
        if partial:
            live_state.update(frame_num=frame_num, tracker=tracker, smoother=smoother,
                              class_index=class_index, line_zones=line_zones,
                              hidden=hidden)

    result = _summarise(model, tracks, crossing_events, overlaps, frame_num, fps,
                        total_detections, elapsed, line_zones, partial,
                        road_labels)

    counted = result.pop("_counted_events")
    for row in (*counted, *result["rejected_crossings"]):
        row["frame"] *= step
    _write_crossings(crossings_csv, counted)

    # For the estimates: a run that had help says little about one that has none.
    result["detectors"] = 2 if feed.helped > frame_num / 4 else 1
    result["csv_path"] = detections_csv
    result["crossings_csv_path"] = crossings_csv
    return result


def _overlapping_pairs(detections) -> list[tuple[int, int]]:
    """The tracks whose boxes largely cover each other in this frame."""
    shared = np.triu(sv.box_iou_batch(detections.xyxy, detections.xyxy), k=1)
    ids = detections.tracker_id
    return [tuple(sorted((int(ids[a]), int(ids[b]))))
            for a, b in zip(*np.nonzero(shared > config.SAME_VEHICLE_OVERLAP))]


def _same_vehicle(tracks: dict, overlaps: dict, fps: float) -> dict[int, set]:
    """tracker_id -> the other tracks that are boxes on the same vehicle.

    A car close to the camera can be larger than any box the detector can
    draw. It then gets several, a step apart, and each is tracked as a vehicle
    of its own. Such boxes stay on top of each other for most of the time they
    are seen. Two vehicles that pass each other overlap only for a moment.
    """
    same = defaultdict(set)
    for (a, b), frames in overlaps.items():
        if frames < config.SAME_VEHICLE_SECONDS * fps:
            continue
        if frames >= config.SAME_VEHICLE_SHARE * min(tracks[a].frames_seen, tracks[b].frames_seen):
            same[a].add(b)
            same[b].add(a)
    return same


def _sort_crossings(crossing_events, tracks, overlaps, fps) -> tuple[list, list]:
    """Which crossings count, and which do not and why."""
    counted, rejected = [], []
    same_vehicle = _same_vehicle(tracks, overlaps, fps)
    on_line = defaultdict(set)   # line -> tracks counted on it
    for event in crossing_events:
        record = tracks[event["tracker_id"]]
        native_class = record.voted_class
        row = {
            **event,
            "vehicle_type": native_class,
            "canonical_class": taxonomy.to_canonical(native_class),
            "track_frames": record.frames_seen,
            "mean_confidence": round(record.mean_confidence, 4),
        }
        tracker_id, others = event["tracker_id"], on_line[event["line_zone_index"]]
        if record.frames_seen < config.MIN_TRACK_FRAMES_TO_COUNT:
            rejected.append({**row, "reason": "seen too briefly"})
        elif record.mean_confidence < config.MIN_MEAN_CONFIDENCE_TO_COUNT:
            rejected.append({**row, "reason": "low confidence"})
        elif record.still_there(event["frame"], fps):
            rejected.append({**row, "reason": "did not move"})
        elif same_vehicle[tracker_id] & others:
            rejected.append({**row, "reason": "same vehicle counted already"})
        else:
            others.add(tracker_id)
            counted.append(row)
    return counted, rejected


def _summarise(model, tracks, crossing_events, overlaps, frame_num, fps,
               total_detections, elapsed, line_zones, partial,
               road_labels=None) -> dict:
    """Turn raw crossing events into counts, filtering out what is not traffic."""
    counted, rejected = _sort_crossings(crossing_events, tracks, overlaps, fps)

    native_counts = Counter()
    canonical_counts = Counter()
    for event in counted:
        native_counts[event["vehicle_type"]] += 1
        canonical_counts[event["canonical_class"]] += 1

    # Per-road breakdown
    road_counts = {}
    num_zones = len(line_zones)
    for zi in range(num_zones):
        label = road_labels[zi] if road_labels and zi < len(road_labels) else f"Road {zi + 1}"
        zone_events = [e for e in counted if e.get("line_zone_index") == zi]
        zone_native = Counter(e["vehicle_type"] for e in zone_events)
        zone_canonical = Counter(e["canonical_class"] for e in zone_events)
        road_counts[label] = {
            "total": len(zone_events),
            "by_type": dict(zone_native.most_common()),
            "by_canonical": {
                cls: zone_canonical[cls]
                for cls in taxonomy.CANONICAL_CLASSES if zone_canonical[cls]
            },
        }

    return {
        "model_name": model.name,
        "device": model.device,
        "largest_picture": config.INFERENCE_SIZE,
        "native_classes": model.native_classes,
        "canonical_classes": model.canonical_classes,
        "classes": model.native_classes,

        "total_frames": frame_num,
        "processing_fps": round(frame_num / elapsed, 1) if elapsed > 0 else 0,
        "elapsed_seconds": round(elapsed, 2),
        "total_detections": total_detections,
        "detections_per_frame": round(total_detections / max(frame_num, 1), 2),

        "total_crossings": len(counted),
        "vehicle_counts": dict(native_counts.most_common()),
        "canonical_counts": {
            cls: canonical_counts[cls]
            for cls in taxonomy.CANONICAL_CLASSES if canonical_counts[cls]
        },

        "road_counts": road_counts,

        # Diagnostics, not counts.
        "tracks_seen_anywhere": len(tracks),
        "crossings_rejected": len(rejected),
        "rejected_crossings": rejected,

        "partial": partial,
        "_counted_events": counted,
    }


def _write_crossings(path: str, counted_events: list[dict]):
    """One row per counted vehicle -- the file to compare against manual counts."""
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=[
            "tracker_id", "frame", "timestamp", "line_zone_index",
            "vehicle_type", "canonical_class", "track_frames", "mean_confidence",
        ])
        writer.writeheader()
        writer.writerows(sorted(counted_events, key=lambda e: e["frame"]))


def _write_native_summary(path: str, models: dict):
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["model", "vehicle_class", "crossings"])
        for model_name, data in models.items():
            for cls, count in data["vehicle_counts"].items():
                writer.writerow([model_name, cls, count])


def _write_canonical_summary(path: str, models: dict):
    """Cross-model comparison table, one column per model.

    A class the model's taxonomy cannot express is written "n/a" rather than 0:
    RT-DETR reporting no three-wheelers is a limit of COCO, not a detection
    miss, and scoring it as zero would be misleading.
    """
    names = list(models.keys())
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["metric"] + names)

        for cls in taxonomy.CANONICAL_CLASSES:
            row = [f"canonical:{cls}"]
            for name in names:
                data = models[name]
                row.append("n/a" if cls not in data["canonical_classes"]
                           else data["canonical_counts"].get(cls, 0))
            writer.writerow(row)

        for metric in ("total_crossings",
                       "tracks_seen_anywhere", "crossings_rejected",
                       "total_detections", "processing_fps"):
            writer.writerow([metric] + [models[name][metric] for name in names])


def process_video_multi(video_path, output_dir, models: list[BaseModel],
                        progress_callback=None, status_callback=None,
                        frame_callback=None, stop_event=None,
                        counting_lines=None) -> dict:
    """Run every selected model over the same video and write the comparison.

    counting_lines: optional list of ((sx, sy), (ex, ey)) pixel coordinate
    tuples defining user-drawn counting lines.
    """
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise ValueError(f"Cannot open video: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()

    taxonomy.reset_unmapped()

    has_custom_lines = counting_lines is not None and len(counting_lines) > 0
    if has_custom_lines:
        counting_desc = (
            f"{len(counting_lines)} user-drawn counting line(s); "
            f"a crossing counts only if its track was seen >= "
            f"{config.MIN_TRACK_FRAMES_TO_COUNT} frames"
        )
    else:
        counting_desc = (
            "line crossings at y = "
            f"{config.LINE_POSITION:.2f} x frame height; a crossing counts only if "
            f"its track was seen >= {config.MIN_TRACK_FRAMES_TO_COUNT} frames"
        )

    results = {
        "video": video_path,
        "video_name": os.path.splitext(os.path.basename(video_path))[0],
        "resolution": f"{width}x{height}",
        "fps": fps,
        "total_frames": total_frames,
        "counting_method": counting_desc,
        "inference_size": config.INFERENCE_SIZE or "native (matches video)",
        "confidence_threshold": config.DEFAULT_CONFIDENCE,
        "canonical_taxonomy": taxonomy.CANONICAL_CLASSES,
        "models": {},
    }

    for i, model in enumerate(models):
        if stop_event and stop_event.is_set():
            break

        if status_callback:
            status_callback(f"Loading model {i + 1}/{len(models)}: {model.name}")
        model.load()

        if status_callback:
            status_callback(f"Processing with {model.name}...")

        def model_progress(current, total, index=i):
            if progress_callback:
                progress_callback((index + current / max(total, 1)) / len(models) * 100)

        results["models"][model.name] = run_single_model(
            model, video_path, output_dir,
            progress_callback=model_progress,
            status_callback=status_callback,
            frame_callback=frame_callback,
            stop_event=stop_event,
            counting_lines=counting_lines,
        )

    results["unmapped_native_labels"] = taxonomy.unmapped_labels()

    _write_native_summary(os.path.join(output_dir, "vehicle_summary.csv"), results["models"])
    _write_canonical_summary(os.path.join(output_dir, "canonical_summary.csv"), results["models"])

    with open(os.path.join(output_dir, "summary.json"), "w") as f:
        json.dump(results, f, indent=2)

    results["output_dir"] = output_dir

    if status_callback:
        status_callback("All models complete!")

    return results
