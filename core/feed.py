"""Reads and detects ahead of the counting, so the three overlap.

Reading a frame, finding the vehicles in it and following them from frame to
frame each keep a different part of the computer busy. Done one after another,
the graphics chip waits while a frame is read and tracked. Here reading and
detecting run on threads of their own, a few frames ahead of the counting.

Where it helps, a second detector takes turns with the first: whichever is free
takes the next frame.

Frames come out in order, each with its own detections, so the counts are the
same as without this.
"""
import queue
import threading
from concurrent.futures import Future, TimeoutError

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

    def __init__(self, cap, detect, ahead: int = FRAMES_AHEAD, helper=None):
        """helper: a second detector (models/_helper.py), which this closes."""
        self._cap = cap
        self._detect = detect
        self._helper = helper
        self.helped = 0  # frames the helper looked at
        self._turn = threading.Lock()   # one takes a frame at a time
        self._own = threading.Lock()    # the app's own detector does one at a time
        self._all_taken = False
        self._alone = False   # the helper is gone
        self._ended = None
        self._closed = threading.Event()
        self._frames = queue.Queue(maxsize=ahead)
        self._results = queue.Queue(maxsize=ahead)
        self._threads = [
            threading.Thread(target=self._read_all, name="read frames", daemon=True),
            threading.Thread(target=self._detect_all, args=(self._detect_own,),
                             name="detect vehicles", daemon=True),
        ]
        if helper is not None:
            self._threads.append(threading.Thread(target=self._help, name="help detecting",
                                                  daemon=True))
        for thread in self._threads:
            thread.start()

    def __iter__(self):
        return self

    def __next__(self):
        item = self._ended or self._get(self._results)
        if not isinstance(item, _End):
            frame, found = item
            done = self._done(found)
            if done and found.exception() is None:
                return frame, found.result()
            item = _End(found.exception() if done else None)
        self._ended = item  # asked again, the answer is the same
        if item.error is not None:
            raise item.error
        raise StopIteration

    def close(self):
        """Stop reading ahead. Frames that were not handed out are dropped."""
        self._closed.set()
        if self._helper is not None:
            self._helper.stop()  # or it would finish its frame first
        for thread in self._threads:
            thread.join()
        if self._helper is not None:
            self._helper.close()

    # ── On the threads ────────────────────────────────────────────────────

    def _read_all(self):
        error = None
        try:
            while not self._closed.is_set():
                ok, frame = self._cap.read()
                if not ok or not self._put(self._frames, frame):
                    break
        except BaseException as problem:  # handed to whoever is counting
            error = problem
        self._put(self._frames, _End(error))

    def _detect_all(self, detect):
        while True:
            # Taking a frame and its place in the results together keeps the order.
            with self._turn:
                if self._all_taken:
                    return
                frame = self._get(self._frames)
                if isinstance(frame, _End):
                    self._all_taken = True
                    self._put(self._results, frame)
                    return
                found = Future()
                if not self._put(self._results, (frame, found)):
                    return
            try:
                found.set_result(detect(frame))
            except BaseException as error:  # handed to whoever is counting
                found.set_exception(error)
                return

    def _detect_own(self, frame):
        with self._own:
            return self._detect(frame)

    def _help(self):
        while not self._helper.wait(_CHECK_SECONDS):
            if self._closed.is_set():
                return
        self._detect_all(self._detect_with_help)

    def _detect_with_help(self, frame):
        if not self._alone:
            try:
                found = self._helper.detect(frame)
                self.helped += 1
                return found
            except Exception:  # it stopped, or there is no memory left for it
                self._alone = True
                if self._closed.is_set():
                    return []  # nobody is waiting for it
        return self._detect_own(frame)

    def _done(self, found: Future) -> bool:
        """Wait for it. False when closed before it was done."""
        while not self._closed.is_set():
            try:
                found.exception(timeout=_CHECK_SECONDS)
                return True
            except TimeoutError:
                continue
        return False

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
