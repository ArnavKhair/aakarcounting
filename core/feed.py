"""Reads and detects ahead of the counting, so the three overlap.

Reading a frame, finding the vehicles in it and following them from frame to
frame each keep a different part of the computer busy. Done one after another,
the graphics chip waits while a frame is read and tracked. Here reading and
detecting run on threads of their own, a few frames ahead of the counting.

Frames come out in order, each with its own detections, so the counts are the
same as without this.
"""
import queue
import threading

# Enough to ride out a slow moment. A frame of 2880x1620 takes 14 MB, so a long
# queue would cost memory and gain nothing.
FRAMES_AHEAD = 4

_CHECK_SECONDS = 0.1  # how often a waiting thread looks whether to give up


class _End:
    """Marks the end of the video, or the error that ended it."""

    def __init__(self, error: BaseException | None = None):
        self.error = error


class FrameFeed:
    """Iterate over it to get (frame, detections). Always close() it: the
    threads use the video until then."""

    def __init__(self, cap, detect, ahead: int = FRAMES_AHEAD):
        self._cap = cap
        self._detect = detect
        self._closed = threading.Event()
        self._frames = queue.Queue(maxsize=ahead)
        self._results = queue.Queue(maxsize=ahead)
        self._threads = [
            threading.Thread(target=self._run, args=(self._read_all, self._frames),
                             name="read frames", daemon=True),
            threading.Thread(target=self._run, args=(self._detect_all, self._results),
                             name="detect vehicles", daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def __iter__(self):
        return self

    def __next__(self):
        item = self._get(self._results)
        if isinstance(item, _End):
            self._results.put(item)  # asked again, the answer is the same
            if item.error is not None:
                raise item.error
            raise StopIteration
        return item

    def close(self):
        """Stop reading ahead. Frames that were not handed out are dropped."""
        self._closed.set()
        for thread in self._threads:
            thread.join()

    # ── On the threads ────────────────────────────────────────────────────

    def _run(self, work, out: queue.Queue):
        try:
            work()
            end = _End()
        except BaseException as error:  # handed to whoever is counting
            end = _End(error)
        self._put(out, end)

    def _read_all(self):
        while not self._closed.is_set():
            ok, frame = self._cap.read()
            if not ok or not self._put(self._frames, frame):
                return

    def _detect_all(self):
        while True:
            frame = self._get(self._frames)
            if isinstance(frame, _End):
                if frame.error is not None:
                    raise frame.error
                return
            if not self._put(self._results, (frame, self._detect(frame))):
                return

    def _put(self, where: queue.Queue, item) -> bool:
        while not self._closed.is_set():
            try:
                where.put(item, timeout=_CHECK_SECONDS)
                return True
            except queue.Full:
                continue
        return False

    def _get(self, where: queue.Queue):
        while not self._closed.is_set():
            try:
                return where.get(timeout=_CHECK_SECONDS)
            except queue.Empty:
                continue
        return _End()
