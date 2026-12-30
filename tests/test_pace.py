import unittest

from core import pace
from core.pace import Pace


def follow(p, speeds, step=5.0, now=1000.0, frame=0):
    """Feed it so many seconds at each speed: [(seconds, frames a second)]."""
    p.add(frame, now)
    for seconds, fps in speeds:
        for _ in range(int(seconds / step)):
            now, frame = now + step, frame + fps * step
            p.add(frame, now)
    return now, frame


class PaceTest(unittest.TestCase):
    def test_a_steady_run(self):
        p = Pace()
        self.assertIsNone(p.seconds_for(100))
        follow(p, [(200, 20)], frame=500)
        self.assertAlmostEqual(p.fps, 20)
        self.assertEqual((p.seconds, p.frames), (200, 4000))
        self.assertAlmostEqual(p.seconds_for(1000), 50)

    def test_follows_a_change_of_speed(self):
        p = Pace()
        follow(p, [(600, 20), (180, 10)])
        self.assertAlmostEqual(p.fps, 10)

    def test_sleep_and_pauses_are_left_out(self):
        p = Pace()
        now, frame = follow(p, [(100, 20)])
        p.add(frame + 10, now + 36000)
        self.assertAlmostEqual(p.seconds, 100)
        self.assertAlmostEqual(p.fps, 20, delta=0.5)
        p.paused_for(50)
        p.add(frame + 110, now + 36055)
        self.assertAlmostEqual(p.seconds, 105)

    def test_heat_to_come_is_added_only_once(self):
        cold, hot = Pace(0, 1.4), Pace(3600, 1.4)
        for p in (cold, hot):
            follow(p, [(60, 20)])
        self.assertAlmostEqual(hot.seconds_for(20000), 1000)
        self.assertGreater(cold.seconds_for(20000), 1250)
        self.assertLess(cold.seconds_for(20000), 1400)

    def test_learns_the_slowdown_from_a_long_run_on_a_cold_computer(self):
        speeds = [(120, 30), (180, 27), (600, 24)]
        p = Pace()
        follow(p, speeds)
        self.assertAlmostEqual(p.slowdown, 1.25, places=2)
        already_hot, short = Pace(600), Pace()
        follow(already_hot, speeds)
        follow(short, [(300, 30)])
        self.assertIsNone(already_hot.slowdown)
        self.assertIsNone(short.slowdown)

    def test_average_heat(self):
        self.assertAlmostEqual(pace.heat_during(0, pace.HOT_AFTER, 1.4), 1.2)
        self.assertAlmostEqual(pace.heat_during(0, 2 * pace.HOT_AFTER, 1.4), 1.3)
        self.assertAlmostEqual(pace.heat_during(5000, 60, 1.4), 1.4)
        self.assertAlmostEqual(pace.heat_during(0, 0, 1.4), 1)


if __name__ == "__main__":
    unittest.main()
