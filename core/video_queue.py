"""The processing queue: which videos run, in what order, and how each ended.

The queue lives on the server and belongs to nobody's browser tab. One worker
thread takes the first waiting video, processes it to the end, and moves on to
the next. Closing the page changes nothing; only a stop does.

A video goes through these states:

    draft       uploaded; its roads and lines are still being drawn
    waiting     in the queue, and can be moved or removed
    processing  the one being counted now; it cannot be moved or removed
    done        finished, with results
    failed      ended with an error; the queue carried on without it
    stopped     stopped by the user part way; it can carry on from there

A video with a prediction is done as well, although only its first part was
counted. count_rest() sends it back to the queue to count the remainder.

This module knows nothing about HTTP or models. The server hands it a
`process` function that does the counting and an `on_change` function that is
told whenever the queue looks different.
"""
import threading
import time
import traceback
from typing import Callable, Optional

from core import pace, prediction

DRAFT = "draft"
WAITING = "waiting"
PROCESSING = "processing"
DONE = "done"
FAILED = "failed"
STOPPED = "stopped"

RUNNING = "running"
PAUSING = "pausing"
PAUSED = "paused"
STOPPING = "stopping"


class QueueError(Exception):
    """The request does not fit the state the queue is in. The message is
    written for the user."""


class UnknownVideo(QueueError):
    """No video with that id is in the queue."""


def annotation_problem(annotations: list) -> Optional[str]:
    """What is still missing before a video can be processed, or None.

    Every video needs at least one road area, and every road area needs its
    counting line: a road without one would silently count nothing.
    """
    if not annotations:
        return "Needs a road area and counting line"
    for road in annotations:
        label = road.get("label") or "Unnamed Road"
        if len(road.get("polygon") or []) < 3:
            return f"{label} needs a road area"
        line = road.get("line") or {}
        if not (line.get("start") and line.get("end")):
            return f"{label} needs a counting line"
    return None


class Run:
    """One pass of one video through the processor.

    Stop and pause are separate because they mean different things to the
    user: a stop ends the run, a pause holds it where it is.
    """

    def __init__(self, queue: "VideoQueue", item: "QueueItem", resume: bool,
                 worked_before: float = 0.0):
        self._queue = queue
        self._item = item
        # Carry on from the checkpoint of an earlier, stopped run.
        self.resume = resume
        self.state = RUNNING
        # Go back to waiting when stopped, rather than ending as "stopped".
        self.requeue = False
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.resume_event = threading.Event()
        self.pace = pace.Pace(worked_before)
        self._paused_at = None

    # ── Called by the processor, from the worker thread ──

    def on_status(self, text: str):
        self._item.status_text = text

    def on_progress(self, frame_num: int, total_frames: int) -> dict:
        self.pace.add(frame_num)
        left = self.pace.seconds_for(max(total_frames - frame_num, 0))
        percent = frame_num / total_frames * 100 if total_frames > 0 else 0
        self._item.progress = {
            "frame": frame_num,
            "total": total_frames,
            "percent": round(min(percent, 100), 1),
            "fps": round(self.pace.fps, 1),
            "eta_seconds": None if left is None else round(left, 1),
        }
        return self._item.progress

    def on_paused(self, frame_num: int, total_frames: int):
        self._paused_at = time.time()
        with self._queue.lock:
            # A resume can arrive before the processor notices the pause.
            if self.state == PAUSING:
                self.state = PAUSED
            self._queue.changed()

    def on_resumed(self, frame_num: int, total_frames: int):
        if self._paused_at is not None:
            self.pace.paused_for(time.time() - self._paused_at)
        self._paused_at = None
        with self._queue.lock:
            if self.state in (PAUSING, PAUSED):
                self.state = RUNNING
            self._queue.changed()

    # ── Called by the queue, with its lock held ──

    def pause(self):
        if self.state == RUNNING:
            self.resume_event.clear()
            self.pause_event.set()
            self.state = PAUSING

    def unpause(self):
        if self.state in (PAUSING, PAUSED):
            self.resume_event.set()
            self.state = RUNNING

    def stop(self, requeue: bool):
        self.requeue = requeue
        self.state = STOPPING
        self.stop_event.set()
        # A paused run waits on resume_event, so a stop has to wake it too.
        self.resume_event.set()


class QueueItem:
    def __init__(self, video_id: str, meta: dict):
        self.video_id = video_id
        self.meta = meta
        self.status = DRAFT
        self.annotations: list = []
        # When the user started it, as time.time(). Videos started together share
        # it, and running one again keeps it: their results belong together.
        self.submitted_at: Optional[float] = None
        # Count every frame, as v1.4.4 did (accurate/), instead of the faster way.
        self.high_accuracy = False
        # Count only the first part and predict the rest (core/prediction.py).
        self.prediction = False
        # What the finished run left is such a prediction, not a count.
        self.predicted = False
        self.progress: Optional[dict] = None
        self.status_text = ""
        self.error: Optional[str] = None
        self.total_crossings: Optional[int] = None
        # The run can finish without its Excel report; see final_results.publish.
        self.has_report = False
        # Set when a stopped run left a checkpoint worth carrying on from.
        self.resumable = False
        # What the processor carries over from a stopped run to the resumed one.
        self.live_state: dict = {}

    @property
    def share_to_count(self) -> float:
        """How much of the video a run counts: 1 is all of it."""
        return prediction.share_to_count(self.meta.get("duration")) if self.prediction else 1.0

    def to_dict(self) -> dict:
        return {
            "video_id": self.video_id,
            "filename": self.meta.get("filename"),
            "duration": self.meta.get("duration"),
            "status": self.status,
            "annotations": self.annotations,
            "problem": annotation_problem(self.annotations),
            "progress": self.progress,
            "status_text": self.status_text,
            "error": self.error,
            "total_crossings": self.total_crossings,
            "has_report": self.has_report,
            "high_accuracy": self.high_accuracy,
            # Off for a video too short to predict: that one is simply counted.
            "prediction": self.share_to_count < 1,
            "predicted": self.predicted,
        }


class VideoQueue:
    """
    estimate:  fn(meta, high_accuracy, ahead) -> how long a video will take to
               process, with "seconds", "low" and "high", or None. ahead is the
               work in front of it, in seconds.
    process:   fn(item, run) -> summary dict, or None if the run was stopped
               before the end of the video. Anything it raises marks the video
               as failed.
    on_change: fn(snapshot) called, with the lock held, on every change. It
               must not block.
    """

    def __init__(self, process: Callable, on_change: Callable = None,
                 estimate: Callable = lambda meta, high_accuracy, ahead: None):
        self.lock = threading.RLock()
        self._process = process
        self._on_change = on_change
        self._estimate = estimate
        # Kept in order: everything finished, then the video being processed,
        # then the waiting ones. Drafts sit wherever they were added.
        self._items: list[QueueItem] = []
        self._worker: Optional[threading.Thread] = None
        self._run: Optional[Run] = None
        # How long the computer has been at work without a break, up to when.
        self._worked = 0.0
        self._worked_until = 0.0
        # The user stopped the whole queue. Waiting videos stay put until it
        # is started again.
        self._halted = False
        # The switch on the first page. It is for the videos being set up: those
        # already in the queue keep what they were started with.
        self._high_accuracy = False
        self._prediction = False  # the other switch, which works the same way
        # Goes up with every change, so a page can tell which of two
        # snapshots is the newer one.
        self._revision = 0

    # ── Reading ──

    def snapshot(self) -> dict:
        with self.lock:
            estimates = self._estimates()
            return {
                "revision": self._revision,
                "running": self._worker is not None,
                "halted": self._halted,
                "high_accuracy": self._high_accuracy,
                "prediction": self._prediction,
                "run_state": self._run.state if self._run else None,
                "items": [{**item.to_dict(), **estimates[item.video_id]} for item in self._items],
            }

    def _estimates(self) -> dict:
        """For each video, how long it will take: the best guess, and the range
        that is in. Each comes after the work in front of it."""
        estimates, ahead = {}, 0.0
        in_turn = [item for status in (PROCESSING, WAITING, DRAFT) for item in self._with_status(status)]
        for item in in_turn + [item for item in self._items if item not in in_turn]:
            found = self._estimate(item.meta, item.high_accuracy, ahead) or {}
            seconds, *spread = (None if found.get(key) is None else round(found[key] * item.share_to_count, 1)
                                for key in ("seconds", "low", "high"))
            estimates[item.video_id] = {
                "estimate_seconds": seconds, "estimate_range": None if seconds is None else spread}
            if item in in_turn and seconds is not None:
                progress = item.progress or {}
                left = progress.get("eta_seconds") if item.status == PROCESSING else None
                ahead += seconds * (1 - progress.get("percent", 0) / 100) if left is None else left
        return estimates

    @property
    def processing(self) -> bool:
        with self.lock:
            return bool(self._with_status(PROCESSING))

    @property
    def worked(self) -> float:
        """How long the computer has been at work without a break long enough to
        cool down, in seconds."""
        with self.lock:
            rested = time.time() - self._worked_until
            return self._worked if rested < pace.HOT_AFTER else 0.0

    def changed(self):
        with self.lock:
            self._revision += 1
            if self._on_change is not None:
                self._on_change(self.snapshot())

    def _find(self, video_id: str) -> QueueItem:
        for item in self._items:
            if item.video_id == video_id:
                return item
        raise UnknownVideo("This video is no longer in the queue.")

    def _with_status(self, status: str) -> list:
        return [item for item in self._items if item.status == status]

    # ── Setting up ──

    def add(self, video_id: str, meta: dict):
        with self.lock:
            item = QueueItem(video_id, meta)
            item.high_accuracy = self._high_accuracy
            item.prediction = self._prediction
            self._items.append(item)
            self.changed()

    def set_high_accuracy(self, on: bool):
        with self.lock:
            self._high_accuracy = on
            for item in self._with_status(DRAFT):
                item.high_accuracy = on
            self.changed()

    def set_prediction(self, on: bool):
        with self.lock:
            self._prediction = on
            for item in self._with_status(DRAFT):
                item.prediction = on
            self.changed()

    def set_annotations(self, video_id: str, annotations: list):
        with self.lock:
            item = self._find(video_id)
            if item.status != DRAFT:
                raise QueueError("This video is already in the queue, so its "
                                 "roads and lines can no longer be changed.")
            item.annotations = annotations
            self.changed()

    def submit(self):
        """Queue every draft and start. Refused while any is still undrawn."""
        with self.lock:
            drafts = self._with_status(DRAFT)
            if not drafts:
                raise QueueError("There are no new videos to process.")
            undrawn = [d for d in drafts if annotation_problem(d.annotations)]
            if undrawn:
                names = ", ".join(str(d.meta.get("filename")) for d in undrawn)
                raise QueueError(f"Still to be drawn: {names}")
            now = time.time()
            for item in drafts:
                item.submitted_at = now
                item.status = WAITING
                self._move_to_end(item)
            self._halted = False
            self._ensure_worker()
            self.changed()

    # ── Changing the queue ──

    def reorder(self, video_ids: list):
        """Put the videos that can still move in the given order.

        The order was chosen on a page that may be a moment out of date: a
        video in it may have started or been removed since. Those are ignored,
        and any video the page did not know about goes last.
        """
        with self.lock:
            rank = {video_id: i for i, video_id in enumerate(video_ids)}
            for status in (WAITING, DRAFT):
                slots = [i for i, item in enumerate(self._items) if item.status == status]
                ordered = sorted((self._items[i] for i in slots),
                                 key=lambda item: rank.get(item.video_id, len(rank)))
                for slot, item in zip(slots, ordered):
                    self._items[slot] = item
            self.changed()

    def remove(self, video_id: str) -> QueueItem:
        with self.lock:
            item = self._find(video_id)
            if item.status == PROCESSING:
                raise QueueError("This video is being processed. Stop it first.")
            self._items.remove(item)
            self.changed()
            return item

    def retry(self, video_id: str):
        """Send a stopped or failed video to the end of the queue."""
        with self.lock:
            item = self._find(video_id)
            if item.status not in (STOPPED, FAILED):
                raise QueueError("Only a stopped or failed video can be run again.")
            item.status = WAITING
            item.error = None
            self._move_to_end(item)
            self._ensure_worker()
            self.changed()

    def count_rest(self, video_id: str):
        """Count the remainder of a video that has a prediction. It goes to the
        end of the queue and carries on from where the prediction stopped."""
        with self.lock:
            item = self._find(video_id)
            if item.status != DONE or not item.predicted:
                raise QueueError("Only a video with a prediction can be counted further.")
            if item.progress:
                # It was measured against the part to count, and now against all.
                percent = item.progress["percent"] * item.share_to_count
                item.progress = {**item.progress, "percent": round(percent, 1), "eta_seconds": None}
            item.prediction = item.predicted = False
            item.total_crossings = None
            item.has_report = False
            item.status = WAITING
            self._move_to_end(item)
            self._ensure_worker()
            self.changed()

    # ── Controlling the run ──

    def start(self):
        """Carry on with a queue the user stopped."""
        with self.lock:
            self._halted = False
            self._ensure_worker()
            self.changed()

    def pause(self):
        with self.lock:
            if self._run is not None:
                self._run.pause()
                self.changed()

    def unpause(self):
        with self.lock:
            if self._run is not None:
                self._run.unpause()
                self.changed()

    def stop_video(self, video_id: str):
        """Stop one video; the queue moves on to the next.

        The id is required so that a click that arrives just after a video
        finished does not stop the one that started in its place.
        """
        with self.lock:
            if self._find(video_id).status != PROCESSING or self._run is None:
                raise QueueError("This video is not being processed any more.")
            self._run.stop(requeue=False)
            self.changed()

    def stop_all(self):
        """Stop the queue. The current video goes back to the front of it."""
        with self.lock:
            self._halted = True
            if self._run is not None:
                self._run.stop(requeue=True)
            self.changed()

    # ── Worker ──

    def _move_to_end(self, item: QueueItem):
        self._items.remove(item)
        self._items.append(item)

    def _ensure_worker(self):
        if self._worker is None and not self._halted and self._with_status(WAITING):
            self._worker = threading.Thread(target=self._work, daemon=True)
            self._worker.start()

    def _work(self):
        while True:
            with self.lock:
                waiting = self._with_status(WAITING)
                if self._halted or not waiting:
                    if not waiting:
                        self._halted = False
                    # Cleared under the lock, so a video queued a moment later
                    # starts a new worker instead of waiting for this one.
                    self._worker = None
                    self.changed()
                    return
                item = waiting[0]
                run = self._run = Run(self, item, resume=item.resumable,
                                      worked_before=self.worked)
                item.status = PROCESSING
                item.resumable = False
                item.status_text = "Starting..."
                if not run.resume:
                    item.progress = None
                self.changed()

            summary = error = None
            try:
                summary = self._process(item, run)
            except Exception as exc:
                traceback.print_exc()
                error = str(exc) or type(exc).__name__

            with self.lock:
                self._run = None
                self._worked = run.pace.worked_before + run.pace.seconds
                self._worked_until = time.time()
                item.status_text = ""
                if error is not None:
                    item.status = FAILED
                    item.error = error
                elif summary is None:
                    item.resumable = True
                    item.status = STOPPED
                    if run.requeue:
                        item.status = WAITING
                        self._move_before_waiting(item)
                else:
                    item.status = DONE
                    item.predicted = bool(summary.get("prediction"))
                    item.resumable = item.predicted
                    item.has_report = bool(summary.get("results_folder"))
                    item.total_crossings = sum(
                        (m or {}).get("total_crossings", 0)
                        for m in (summary.get("models") or {}).values()
                    )
                self.changed()

    def _move_before_waiting(self, item: QueueItem):
        self._items.remove(item)
        index = next((i for i, other in enumerate(self._items)
                      if other.status == WAITING), len(self._items))
        self._items.insert(index, item)
