"""Things that never move are not traffic, and one vehicle counts once."""
import json
import tempfile
import threading
import unittest
import warnings
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from core import config, processor
from core.base import BaseModel

FPS = 10
LINE = [((160, 0), (160, 240))]


class NumberedVideo:
    """Frames that carry their own number, so no video file is needed."""

    def __init__(self, frames):
        self.frames, self.n = frames, 0

    def isOpened(self):
        return True

    def get(self, what):
        return {cv2.CAP_PROP_FPS: FPS, cv2.CAP_PROP_FRAME_COUNT: self.frames}.get(what, 0)

    def grab(self):
        self.n += 1
        return self.n <= self.frames

    def read(self):
        frame = np.zeros((240, 320, 3), np.uint8)
        frame[0, 0, :2] = divmod(self.n, 256)
        return self.grab(), frame

    def release(self):
        pass


class Scene(BaseModel):
    """Each thing is a function: frame number -> (class, box), or None."""

    name = "fake"
    native_classes = ["Sedan", "Truck", "Two-wheeler"]

    def __init__(self, *things):
        self.things = things

    def load(self):
        pass

    def detect(self, frame):
        n = int(frame[0, 0, 0]) * 256 + int(frame[0, 0, 1])
        seen = [thing(n) for thing in self.things]
        return [self.make_detection(s[1], 0.9, s[0]) for s in seen if s]


def box(cx, cy=120, w=80, h=60):
    return cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2


def hut(n):
    """Stands on the line. Its box shakes from one side of it to the other."""
    return "Truck", box(160 + 6 * (-1) ** (n // 8))


def parked(n):
    """Beside the road, away from the line."""
    return "Sedan", box(50, 30, 60, 40)


def traffic(start, y=50, way=1):
    """A car that drives over the line, eight frames behind the one before."""
    def car(n):
        x = 160 + way * (8 * (n - 8 * start) - 110)
        return ("Sedan", box(x, y, 40, 30)) if 8 * start <= n and 0 < x < 320 else None
    return car


ONE_WAY = [traffic(i) for i in range(6)]


def from_behind_a_truck(n):
    """First seen just past the line, and then drives on."""
    return ("Sedan", box(175 + 4 * (n - 60), 170)) if 60 <= n < 90 else None


class MovementTest(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def run_scene(self, *things, frames=100, out="out", **kwargs):
        """The result, and per frame how many boxes and which total were drawn."""
        drawn = {}

        def draw(frame, tracked, line_y, name, frame_num, total, counted=None, **more):
            drawn[frame_num] = (len(tracked), counted, more["road_counts"])
            return frame

        with mock.patch.object(processor, "open_video", lambda path: NumberedVideo(frames)), \
                mock.patch.object(processor.overlay, "draw", draw), \
                mock.patch.object(config, "PREVIEW_FPS", FPS):
            result = processor.run_single_model(
                Scene(*things), "video", str(self.dir / out), counting_lines=LINE,
                road_labels=["Road"], frame_callback=lambda *a: None, **kwargs)
        return result, drawn

    def reasons(self, result):
        return [r["reason"] for r in result["rejected_crossings"]]

    def test_a_hut_on_the_line_is_not_counted_or_shown(self):
        result, drawn = self.run_scene(hut)
        self.assertEqual(result["total_crossings"], 0)
        self.assertEqual(self.reasons(result), ["did not move"])
        self.assertEqual({boxes for boxes, _, _ in drawn.values()}, {0})
        self.assertGreater(result["total_detections"], 90)   # still in detections.csv

    def test_a_truck_seen_only_as_it_crosses_is_counted(self):
        # Hidden before and after: it gets no further than the hut's box does.
        result, _ = self.run_scene(
            lambda n: ("Truck", box(150 + 2 * (n - 20))) if 20 <= n < 30 else None)
        self.assertEqual(result["total_crossings"], 1)

    def test_an_auto_hidden_while_it_waits_on_the_line_is_counted(self):
        # Waits there for 3.5 seconds, and is not seen again when it drives off.
        result, _ = self.run_scene(
            lambda n: ("Truck", box(156 if n < 22 else 164)) if 20 <= n < 57 else None)
        self.assertEqual(result["total_crossings"], 1)

    def test_a_rider_lost_from_sight_while_setting_off_is_counted(self):
        # Waits just before the line for eight seconds, then hidden as it goes.
        result, _ = self.run_scene(
            lambda n: ("Sedan", box(155 if n < 80 else 155 + 10 * (n - 79))) if n < 82 else None)
        self.assertEqual(result["total_crossings"], 1)

    def test_a_vehicle_lost_for_a_moment_as_it_crosses_is_counted(self):
        # The tracker loses fast vehicles close to the camera, and finds them
        # again as the same one when they are already over the line. The parked
        # car matters: the line is only looked at when something is in view.
        result, _ = self.run_scene(
            parked, lambda n: ("Sedan", box(60 + 5 * n)) if not 17 <= n < 24 else None)
        self.assertEqual(result["tracks_seen_anywhere"], 2)
        self.assertEqual(result["total_crossings"], 1)

    def test_a_vehicle_that_comes_into_view_at_speed_is_counted(self):
        # It drives in over the edge of the picture, so its box grows as well as
        # moves, and the tracker's own idea of where it is trails far behind.
        def driving_in(n):
            left, right = 30 * (n - 10) - 60, 30 * (n - 10) + 20
            return ("Sedan", (max(left, 0), 90, min(right, 320), 150)) if 10 <= n < 21 else None

        result, _ = self.run_scene(parked, driving_in)
        self.assertEqual(result["total_crossings"], 1)

    def test_a_vehicle_hidden_as_it_crosses_is_counted_when_it_comes_out(self):
        result, _ = self.run_scene(*ONE_WAY, from_behind_a_truck)
        self.assertEqual(result["total_crossings"], 7)

    def test_a_vehicle_that_appears_past_the_line_and_stays_is_not_counted(self):
        result, _ = self.run_scene(
            *ONE_WAY, lambda n: ("Sedan", box(175, 170)) if n >= 60 else None)
        self.assertEqual(result["total_crossings"], 6)

    def test_appearing_by_the_line_is_not_enough_on_a_two_way_road(self):
        back = [traffic(i, y=100, way=-1) for i in range(6)]
        result, _ = self.run_scene(*ONE_WAY, *back, from_behind_a_truck)
        self.assertEqual(result["total_crossings"], 12)

    def test_a_vehicle_lost_after_it_crossed_is_not_counted_again(self):
        # Long enough for the tracker to give it a new id. The parked car
        # matters: the tracker's clock stands still when nothing is in view.
        beside = lambda n: ("Sedan", box(30, 215, 40, 30))
        def hidden_past_the_line(n):
            if n < 60:
                return "Sedan", box(min(100 + 2 * n, 175), 170)
            return ("Sedan", box(175 + 4 * (n - 150), 170)) if 150 <= n < 180 else None

        result, _ = self.run_scene(*ONE_WAY, beside, hidden_past_the_line, frames=190)
        self.assertEqual(result["tracks_seen_anywhere"], 9)
        self.assertEqual(result["total_crossings"], 7)

    def lost_past_the_line(self, first, then):
        """The total when one vehicle crosses and is lost, and another is then
        first seen near there. The parked car keeps the tracker's clock going."""
        beside = lambda n: ("Sedan", box(30, 215, 40, 30))
        result, _ = self.run_scene(
            *ONE_WAY, beside,
            lambda n: (first, box(min(100 + 2 * n, 185), 170)) if n < 60 else None,
            lambda n: (then[0], box(then[1] + 4 * (n - 100), 170)) if 100 <= n < 130 else None,
            frames=140)
        return result["total_crossings"]

    def test_the_next_vehicle_in_a_queue_is_not_taken_for_the_one_lost_there(self):
        self.assertEqual(self.lost_past_the_line("Sedan", ("Sedan", 187)), 7)
        self.assertEqual(self.lost_past_the_line("Two-wheeler", ("Sedan", 187)), 8)
        self.assertEqual(self.lost_past_the_line("Sedan", ("Sedan", 168)), 8)

    def test_one_lost_vehicle_is_only_found_once(self):
        beside = lambda n: ("Sedan", box(30, 215, 40, 30))
        after = lambda start: lambda n: (
            ("Sedan", box(187 + 6 * (n - start), 170)) if start <= n < start + 14 else None)
        result, _ = self.run_scene(
            *ONE_WAY, beside, lambda n: ("Sedan", box(min(100 + 2 * n, 185), 170)) if n < 60 else None,
            after(90), after(130), frames=160)
        self.assertEqual(result["total_crossings"], 8)

    def test_an_oversized_second_box_is_not_a_hidden_vehicle(self):
        there = lambda n: ("Sedan", box(185 + 4 * max(0, n - 60), 170)) if n < 90 else None
        larger = lambda n: ("Sedan", box(180 + 4 * (n - 60), 160, 160, 110)) if 60 <= n < 90 else None
        result, _ = self.run_scene(*ONE_WAY, there, larger)
        self.assertEqual(result["total_crossings"], 6)

    def test_a_second_box_on_a_followed_vehicle_is_not_a_hidden_one(self):
        # It was there when the video started, so it never crossed.
        there = lambda n: ("Sedan", box(185 + 4 * max(0, n - 60), 170)) if n < 90 else None
        result, _ = self.run_scene(*ONE_WAY, there, from_behind_a_truck)
        self.assertEqual(result["tracks_seen_anywhere"], 8)
        self.assertEqual(result["total_crossings"], 6)

    def test_stopping_does_not_lose_or_repeat_hidden_vehicles(self):
        things = [*ONE_WAY, from_behind_a_truck]
        state = self.stop_at(65, *things)
        result, _ = self.run_scene(*things, out="stopped", live_state=state, resume_frame=65)
        self.assertEqual(result["total_crossings"], 7)

        # From the file, everything on the road gets a new id.
        self.stop_at(65, *things)
        result, _ = self.run_scene(*things, out="stopped", resume_frame=65)
        self.assertEqual(result["total_crossings"], 7)

        crossed = lambda n: ("Sedan", box(100 + (n if n < 75 else 75 + 4 * (n - 75)), 170)) if n < 110 else None
        self.stop_at(70, *ONE_WAY, crossed)
        result, _ = self.run_scene(*ONE_WAY, crossed, frames=120, out="stopped", resume_frame=70)
        self.assertEqual(result["total_crossings"], 7)

    def test_the_label_from_close_by_outweighs_the_one_from_far_away(self):
        def coming_closer(n):
            size = 1 + 0.06 * n
            return ("Sedan" if n < 18 else "Truck", box(40 + 6 * n, w=48 * size, h=36 * size)) if n < 36 else None

        result, _ = self.run_scene(coming_closer)
        self.assertEqual(result["tracks_seen_anywhere"], 1)
        self.assertEqual(result["road_counts"]["Road"]["by_type"], {"Truck": 1})

    def test_a_vehicle_lost_before_the_line_that_never_crosses_is_not_counted(self):
        result, _ = self.run_scene(
            parked, lambda n: ("Sedan", box(min(60 + 5 * n, 140))) if not 10 <= n < 17 else None)
        self.assertEqual(result["total_crossings"], 0)

    def test_crossing_and_then_parking_counts_once_and_stays_shown(self):
        result, drawn = self.run_scene(lambda n: ("Sedan", box(min(60 + 5 * n, 200))))
        self.assertEqual(result["total_crossings"], 1)
        self.assertEqual(drawn[99][:2], (1, 1))

    def test_a_waiting_vehicle_is_shown_when_it_sets_off(self):
        result, drawn = self.run_scene(lambda n: ("Sedan", box(60 + 5 * max(0, n - 60))))
        self.assertEqual(result["total_crossings"], 1)
        self.assertEqual(drawn[60][0], 0)
        self.assertEqual(drawn[72][0], 1)

    def test_several_boxes_on_one_car_count_once(self):
        def car(dx, dy):
            return lambda n: ("Sedan", box(60 + 2 * n + dx, 120 + dy, 120, 100))
        result, _ = self.run_scene(car(0, 0), car(25, 10), car(5, -30))
        self.assertEqual(result["total_crossings"], 1)
        self.assertEqual(set(self.reasons(result)), {"same vehicle counted already"})

    def test_two_cars_passing_each_other_count_twice(self):
        result, _ = self.run_scene(lambda n: ("Sedan", box(40 + 3 * n, 110)),
                                   lambda n: ("Sedan", box(300 - 3 * n, 130)))
        self.assertEqual(result["total_crossings"], 2)

    def test_the_preview_shows_the_same_totals_as_the_report(self):
        result, drawn = self.run_scene(
            hut, lambda n: ("Sedan", box(40 + 3 * n, 30, 60, 40)))
        self.assertEqual(result["total_crossings"], 1)
        self.assertEqual(drawn[99][1:], (1, {"Road": 1}))

    def stop_at(self, frame, *things):
        stop, state = threading.Event(), {}
        first, _ = self.run_scene(
            *things, out="stopped", live_state=state, stop_event=stop,
            progress_callback=lambda n, total: n >= frame and stop.set())
        self.assertTrue(first["partial"])
        return state

    def test_stopping_does_not_make_it_forget(self):
        car = [lambda n: ("Sedan", box(60 + 2 * n, 60, 120, 100)),
               lambda n: ("Sedan", box(85 + 2 * n, 70, 120, 100))]
        low_hut = lambda n: ("Truck", box(160 + 6 * (-1) ** (n // 8), 200))
        whole, _ = self.run_scene(*car, low_hut)
        self.assertEqual(whole["total_crossings"], 1)
        state = self.stop_at(85, *car, low_hut)
        rest, _ = self.run_scene(*car, low_hut, out="stopped", live_state=state, resume_frame=85)
        self.assertEqual(rest["road_counts"], whole["road_counts"])
        self.assertEqual(self.reasons(rest), self.reasons(whole))

    def test_carries_on_from_a_checkpoint_of_v1_4_0(self):
        car = lambda n: ("Sedan", box(60 + 3 * n))
        self.stop_at(60, car)
        path = self.dir / "stopped" / "checkpoint.json"
        saved = json.loads(path.read_text())
        del saved["overlaps"]
        for track in saved["tracks"].values():
            for new in ("first_centre", "size_sum", "moved"):
                del track[new]
        path.write_text(json.dumps(saved))
        result, _ = self.run_scene(car, out="stopped", resume_frame=60)
        self.assertFalse(result["partial"])
        self.assertEqual(result["total_crossings"], 1)


if __name__ == "__main__":
    unittest.main()
