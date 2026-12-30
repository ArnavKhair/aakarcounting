"""Opens a video for processing.

A Mac has a part that does nothing but read video. OpenCV normally reads with
the processor instead, which takes about five times as much processor time. On
an M2 Pro, whole 15-minute videos in 2880x1620 took 10.3 and 10.9 minutes
instead of 11.2 with this, and one in 1080p took the same 8.7. The counts
matched counts made by eye equally well. So on a Mac the video part is used
when it can read the file, with the normal reader behind it.
"""
import sys

import cv2
import numpy as np

# Mean difference, of 255, between the first picture of the two readers. They
# work out colours slightly differently, which comes to 1 to 3. Much more than
# that means that one of them has, for example, turned the picture.
_SAME_PICTURE = 8


def open_video(path: str):
    """Like cv2.VideoCapture(path), and faster to process where possible."""
    normal = cv2.VideoCapture(path)
    if sys.platform != "darwin" or not normal.isOpened():
        return normal
    fast = cv2.VideoCapture(path, cv2.CAP_AVFOUNDATION)
    if fast.isOpened() and _same_first_picture(path, fast):
        fast.release()  # start again from the first frame
        fast = cv2.VideoCapture(path, cv2.CAP_AVFOUNDATION)
        if fast.isOpened():
            return MacVideo(fast, normal)
    fast.release()
    return normal


def _same_first_picture(path: str, fast) -> bool:
    normal = cv2.VideoCapture(path)
    (ok, expected), (fast_ok, picture) = normal.read(), fast.read()
    normal.release()
    if not ok or not fast_ok or expected.shape != picture.shape:
        return False
    small = [cv2.resize(p, (160, 90), interpolation=cv2.INTER_AREA).astype(np.int16)
             for p in (expected, picture)]
    return np.abs(small[0] - small[1]).mean() < _SAME_PICTURE


class MacVideo:
    """Reads with the Mac's video part. The normal reader answers questions
    about the video, and takes over if the other one gives up too early."""

    def __init__(self, fast, normal):
        self._fast = fast
        self._normal = normal
        self._frames = int(normal.get(cv2.CAP_PROP_FRAME_COUNT))
        self._position = 0

    def isOpened(self) -> bool:
        return self._normal.isOpened()

    def get(self, prop):
        return self._normal.get(prop)

    def read(self):
        return (True, self._reader().retrieve()[1]) if self.grab() else (False, None)

    def grab(self) -> bool:
        ok = self._reader().grab()
        if not ok and self._fast is not None and self._position < self._frames:
            self._fast.release()
            self._fast = None
            ok = all(self._normal.grab() for _ in range(self._position + 1))
        self._position += ok
        return ok

    def release(self):
        if self._fast is not None:
            self._fast.release()
        self._normal.release()

    def _reader(self):
        return self._normal if self._fast is None else self._fast


class EveryNth:
    """A video with only every "step"-th frame in it: 30 frames a second becomes
    an ordinary video of 15. The frames in between are passed over without being
    turned into pictures, which is quicker than reading them."""

    def __init__(self, cap, step: int):
        self._cap = cap
        self._step = step

    def isOpened(self) -> bool:
        return self._cap.isOpened()

    def get(self, prop):
        value = self._cap.get(prop)
        if prop == cv2.CAP_PROP_FPS:
            return value / self._step
        if prop == cv2.CAP_PROP_FRAME_COUNT:
            return -(-int(value) // self._step)  # rounded up: the first frame counts
        return value

    def read(self):
        ok, frame = self._cap.read()
        self._pass_over(ok)
        return ok, frame

    def grab(self) -> bool:
        ok = self._cap.grab()
        self._pass_over(ok)
        return ok

    def release(self):
        self._cap.release()

    def _pass_over(self, ok: bool):
        for _ in range(self._step - 1):
            ok = ok and self._cap.grab()
