"""How fast a video is being processed right now, and what heat will do to that.

A computer does not keep one speed. Other programs take a share, a laptop runs on
its battery, and one that has worked hard for a few minutes gets hot and slows
itself down. The temperature cannot be read on most computers, but its effect can
be measured: how much slower the computer is after a few minutes of work than it
was at the start. That number is the "slowdown": 1.2 means that a frame takes 20%
longer once the computer is hot. It is learned from finished runs (core/estimate.py).
"""
import time

# How far back "right now" goes. Shorter jumps about, longer notices changes late.
# How far off the time left was on average, with speeds measured on a busy M2 Pro
# and with made-up ones:
#
#     seconds                          60    180    the whole run
#     speed going up and down         44%    27%    27%
#     a program opened part way       14%    18%    31%
#     getting hot                      4%     6%    10%
RECENT_SECONDS = 180
# Nothing for this long between two updates: the computer was asleep.
ASLEEP_SECONDS = 60
# How often a point is kept to look back at.
_MARK_SECONDS = 5

# A computer is taken to be hot after this much work without a break, and cold
# again after a break as long.
HOT_AFTER = 300
# The first seconds say little: the second detector is still starting.
_COLD_FROM, _COLD_TO = 30, 90
# What is compared with that starts at HOT_AFTER and has to last this long.
_HOT_AT_LEAST = 120
MOST_SLOWDOWN = 2.0


def heat_at(worked: float, slowdown: float) -> float:
    """How much longer a frame takes than on a cold computer, after so many
    seconds of work."""
    return 1 + (slowdown - 1) * min(max(worked, 0) / HOT_AFTER, 1)


def heat_during(worked: float, seconds: float, slowdown: float) -> float:
    """The average of heat_at() over the seconds of work that come next."""
    if seconds <= 0:
        return heat_at(worked, slowdown)
    warming = min(max(HOT_AFTER - worked, 0), seconds)
    warm_part = (heat_at(worked, slowdown) + heat_at(worked + warming, slowdown)) / 2 * warming
    return (warm_part + slowdown * (seconds - warming)) / seconds


class Pace:
    """Follows one run. Times are in seconds, and leave out pauses and sleep."""

    def __init__(self, worked_before: float = 0.0, slowdown: float = 1.0):
        """worked_before: how long the computer was already at work without a break."""
        self.worked_before = worked_before
        self.expected_slowdown = slowdown
        self._idle = 0.0     # paused or asleep
        self._marks = []     # (seconds at work, frame), oldest first
        self._latest = None

    def add(self, frame: int, now: float = None):
        """This many frames of the video are done."""
        now = time.time() if now is None else now
        if self._latest is None:
            self._idle = now
        elif now - self._idle - self._latest[0] > ASLEEP_SECONDS:
            self._idle = now - self._latest[0]
        self._latest = (now - self._idle, frame)
        if not self._marks or self._latest[0] - self._marks[-1][0] >= _MARK_SECONDS:
            self._marks.append(self._latest)

    def paused_for(self, seconds: float):
        if self._latest is not None:
            self._idle += seconds

    @property
    def seconds(self) -> float:
        return self._latest[0] if self._latest else 0.0

    @property
    def frames(self) -> int:
        return self._latest[1] - self._marks[0][1] if self._latest else 0

    @property
    def fps(self) -> float:
        """Frames a second, lately."""
        if self._latest is None:
            return 0.0
        since = next((mark for mark in reversed(self._marks)
                      if self.seconds - mark[0] >= RECENT_SECONDS), self._marks[0])
        return self._speed(since, self._latest)

    def seconds_for(self, frames: int):
        """How long this many more frames will take, or None if it is too early to say."""
        if self.fps <= 0:
            return None
        worked = self.worked_before + self.seconds
        at_this_pace = frames / self.fps
        # The pace is that of the past minutes, so the heat has to be as well.
        lately = min(self.seconds, RECENT_SECONDS)
        now = heat_during(worked - lately, lately, self.expected_slowdown)
        return at_this_pace * heat_during(worked, at_this_pace, self.expected_slowdown) / now

    @property
    def slowdown(self):
        """How much slower the computer got as it became hot. None if this run
        cannot tell: too short, or the computer was not cold when it began."""
        if self.worked_before + _COLD_FROM > _COLD_TO or self.seconds < HOT_AFTER + _HOT_AT_LEAST:
            return None
        cold = self._speed(self._mark_at(_COLD_FROM), self._mark_at(_COLD_TO))
        hot = self._speed(self._mark_at(HOT_AFTER), self._latest)
        return cold / hot if cold and hot else None

    def _mark_at(self, seconds: float) -> tuple:
        return next(mark for mark in self._marks if mark[0] >= seconds)

    @staticmethod
    def _speed(start: tuple, end: tuple) -> float:
        return (end[1] - start[1]) / (end[0] - start[0]) if end[0] > start[0] else 0.0
