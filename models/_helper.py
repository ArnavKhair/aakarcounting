"""A second detector next to the app's own, so the graphics chip is never idle.

One detector leaves Apple's chip waiting while it prepares a picture and sorts
out what was found. With two taking turns, 41 instead of 29 frames a second were
counted on an M2 Pro. It has to be a program of its own: two detectors inside
one program crash Apple's graphics driver. A third one adds nothing, and nor
does processing two videos at once, which share the same chip.

It costs about 1.5 GB of memory and little of the processor. It is only used
while there is room for it, and it gives way to other programs. Whatever
happens to it, the app's own detector carries on alone.
"""
import json
import os
import subprocess
import sys
import threading
import time
from multiprocessing import shared_memory
from pathlib import Path

import numpy as np

from core import config

_CHECK_SECONDS = 5  # how often to look whether the memory is needed elsewhere


class HelperGone(Exception):
    """The helper stopped. Its frame has to be looked at by the app's own."""


def free_gigabytes() -> float:
    """Memory that programs can have without others being moved to the disk."""
    try:
        import psutil
        return psutil.virtual_memory().available / 1024 ** 3
    except Exception:  # not known: take it that there is none
        return 0.0


def start(options: dict, make_detection):
    """A Helper with these options for UltralyticsModel, or None without the
    memory for one."""
    if not config.SECOND_DETECTOR or free_gigabytes() < config.HELPER_START_GB:
        return None
    try:
        return Helper(options, make_detection)
    except OSError as error:  # slower, but it works
        print(f"  Continuing with one detector: {error}")
        return None


class Helper:
    def __init__(self, options: dict, make_detection, command=None):
        self._make_detection = make_detection
        self._memory = None   # where the picture is handed over
        self._shape = None
        self._ready = threading.Event()
        self._checked = 0.0
        self._process = subprocess.Popen(
            command or [sys.executable, "-m", "models._helper", json.dumps(options)],
            cwd=Path(__file__).resolve().parent.parent, text=True, encoding="utf-8",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        # Loading takes a few seconds, in which the app's own detector works.
        threading.Thread(target=self._wait_until_loaded, name="load helper", daemon=True).start()

    def _wait_until_loaded(self):
        try:
            self._process.stdout.readline()
        except (OSError, ValueError):
            pass
        self._ready.set()  # also when it stopped: detect() then says so

    def wait(self, seconds: float) -> bool:
        """Whether it is ready to start, waiting for at most this long."""
        return self._ready.wait(seconds)

    def detect(self, frame) -> list:
        """The same as the app's own detector finds. Raises HelperGone."""
        now = time.monotonic()
        if now - self._checked >= _CHECK_SECONDS:
            self._checked = now
            if free_gigabytes() < config.HELPER_STOP_GB:
                print("  Memory is running low: continuing with one detector")
                self.close()
                raise HelperGone()
        try:
            if self._shape != frame.shape:
                self._make_room(frame)
            np.ndarray(frame.shape, frame.dtype, self._memory.buf)[:] = frame
            self._process.stdin.write(json.dumps([self._memory.name, frame.shape]) + "\n")
            self._process.stdin.flush()
            found = json.loads(self._process.stdout.readline())
        except (OSError, ValueError, AttributeError) as error:
            raise HelperGone() from error
        return [self._make_detection(*one) for one in found]

    def _make_room(self, frame):
        self._drop_memory()
        self._memory = shared_memory.SharedMemory(create=True, size=frame.nbytes)
        self._shape = frame.shape

    def _drop_memory(self):
        memory, self._memory, self._shape = self._memory, None, None
        if memory is not None:
            memory.close()
            memory.unlink()

    def stop(self):
        """End the program, also while it is at work on a frame."""
        self._process.kill()
        self._process.wait()

    def close(self):
        """Clean up. Only when no detect() is under way."""
        self.stop()
        self._ready.wait()
        for pipe in (self._process.stdin, self._process.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        self._drop_memory()


# ── The helper itself ─────────────────────────────────────────────────────────

def _attach(name: str):
    """Open memory that the app made, and leave it to the app to remove it."""
    try:
        return shared_memory.SharedMemory(name, track=False)
    except TypeError:  # before Python 3.13
        from multiprocessing import resource_tracker
        memory = shared_memory.SharedMemory(name)
        resource_tracker.unregister(memory._name, "shared_memory")
        return memory


def _serve(model, requests, answers):
    """Answer until the app closes the line, which it also does when it ends."""
    memory = None
    for request in requests:
        name, shape = json.loads(request)
        if memory is None or memory.name != name:
            memory = _attach(name)
        found = model.detect(np.ndarray(shape, np.uint8, memory.buf))
        answers.write(json.dumps([[d.bbox, d.confidence, d.native_class] for d in found]) + "\n")
        answers.flush()


def main():
    # The answers have the output to themselves; anything printed goes elsewhere.
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    if hasattr(os, "nice"):
        os.nice(10)  # other programs come first
    from models._ultralytics import UltralyticsModel
    model = UltralyticsModel(**json.loads(sys.argv[1]))
    model.load()
    model.detect(np.zeros((720, 1280, 3), np.uint8))  # the first call also sets it up
    answers.write("ready\n")
    answers.flush()
    _serve(model, sys.stdin, answers)


if __name__ == "__main__":
    main()
