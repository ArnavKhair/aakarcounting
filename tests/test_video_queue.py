import contextlib
import io
import threading
import time
import unittest

from core import video_queue as vq

ROAD = {
    "label": "Main Road",
    "polygon": [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 1, "y": 1}],
    "line": {"start": {"x": 0, "y": 0.5}, "end": {"x": 1, "y": 0.5}},
    "normalized": True,
}


class FakeProcessor:
    """Stands in for the model. Each video runs until the test lets it end."""

    def __init__(self):
        self.started = []       # (video_id, resumed) in the order they ran
        self.release = {}       # video_id -> Event that ends the run
        self.fail = set()
        self._cond = threading.Condition()

    def __call__(self, item, run):
        with self._cond:
            self.started.append((item.video_id, run.resume))
            self.release.setdefault(item.video_id, threading.Event())
            self._cond.notify_all()
        while not self.release[item.video_id].is_set():
            if run.stop_event.is_set():
                return None
            if run.pause_event.is_set():
                run.on_paused(5, 10)
                while not run.resume_event.wait(0.01):
                    pass
                run.resume_event.clear()
                run.pause_event.clear()
                if run.stop_event.is_set():
                    return None
                run.on_resumed(5, 10)
            time.sleep(0.002)
        if item.video_id in self.fail:
            raise ValueError("broken video")
        return {"models": {"m": {"total_crossings": 7}}}

    def finish(self, video_id):
        self.release.setdefault(video_id, threading.Event()).set()


class VideoQueueTest(unittest.TestCase):
    def setUp(self):
        self.processor = FakeProcessor()
        self.snapshots = []
        self.queue = vq.VideoQueue(self.processor, self.snapshots.append)

    def tearDown(self):
        self.queue.stop_all()
        self.wait(lambda: not self.queue.snapshot()["running"])

    def wait(self, condition):
        deadline = time.time() + 5
        while not condition():
            if time.time() > deadline:
                self.fail(f"Timed out. Queue: {self.states()}")
            time.sleep(0.002)

    def states(self):
        return [(i["video_id"], i["status"]) for i in self.queue.snapshot()["items"]]

    def status(self, video_id):
        return dict(self.states()).get(video_id)

    def order(self, status):
        return [v for v, s in self.states() if s == status]

    def add(self, *video_ids, drawn=True):
        for video_id in video_ids:
            self.queue.add(video_id, {"filename": f"{video_id}.mp4"})
            if drawn:
                self.queue.set_annotations(video_id, [ROAD])

    def start(self, *video_ids):
        """Queue the videos and wait until the first is being processed."""
        self.add(*video_ids)
        self.queue.submit()
        self.wait(lambda: self.status(video_ids[0]) == vq.PROCESSING)

    # ── Before processing ──

    def test_nothing_starts_until_every_video_is_drawn(self):
        self.add("a")
        self.add("b", drawn=False)
        with self.assertRaisesRegex(vq.QueueError, "b.mp4"):
            self.queue.submit()
        self.assertEqual(self.states(), [("a", vq.DRAFT), ("b", vq.DRAFT)])
        self.queue.set_annotations("b", [ROAD])
        self.queue.submit()
        self.wait(lambda: self.status("a") == vq.PROCESSING)

    def test_every_road_needs_an_area_and_a_line(self):
        self.assertIsNone(vq.annotation_problem([ROAD]))
        self.assertIn("road area", vq.annotation_problem([]))
        self.assertIn("counting line", vq.annotation_problem([ROAD, {**ROAD, "line": None}]))
        self.assertIn("road area", vq.annotation_problem([{**ROAD, "polygon": []}]))

    def test_submitting_an_empty_queue_is_refused(self):
        with self.assertRaises(vq.QueueError):
            self.queue.submit()

    def test_videos_started_together_share_a_time_and_keep_it(self):
        self.add("a", "b")
        self.assertIsNone(self.queue._find("a").submitted_at)
        self.queue.submit()
        self.add("c")
        self.queue.submit()
        times = [self.queue._find(v).submitted_at for v in "abc"]
        self.assertEqual(times[0], times[1])
        self.assertGreater(times[2], times[0])
        self.wait(lambda: self.status("a") == vq.PROCESSING)
        self.queue.stop_video("a")
        self.wait(lambda: self.status("a") == vq.STOPPED)
        self.queue.retry("a")
        self.assertEqual(self.queue._find("a").submitted_at, times[0])

    def test_higher_accuracy_is_for_the_videos_being_set_up(self):
        def accurate():
            return {i["video_id"]: i["high_accuracy"] for i in self.queue.snapshot()["items"]}

        self.assertFalse(self.queue.snapshot()["high_accuracy"])
        self.add("a")
        self.queue.set_high_accuracy(True)
        self.add("b")                        # added later, it follows the switch
        self.queue.submit()
        self.queue.set_high_accuracy(False)  # too late for those two
        self.add("c")
        self.assertEqual(accurate(), {"a": True, "b": True, "c": False})
        self.assertFalse(self.queue.snapshot()["high_accuracy"])

    def test_a_prediction_can_be_counted_to_the_end(self):
        self.queue._estimate = lambda *_: dict.fromkeys(("seconds", "low", "high"), 300)
        self.queue.set_prediction(True)
        self.queue.add("a", {"filename": "a.mp4", "duration": 900})
        self.queue.add("short", {"filename": "short.mp4", "duration": 120})
        items = self.queue.snapshot()["items"]
        self.assertEqual([i["prediction"] for i in items], [True, False])
        self.assertEqual([i["estimate_seconds"] for i in items], [100, 300])
        self.queue.remove("short")
        self.queue.set_annotations("a", [ROAD])

        results = [{"models": {}, "prediction": {"share": 0.33}, "results_folder": "p"}, {"models": {}}]
        runs = []

        def process(item, run):
            runs.append((run.resume, item.share_to_count))
            run.on_progress(10, 10)
            return results.pop(0)

        self.queue._process = process
        self.queue.submit()
        self.wait(lambda: self.status("a") == vq.DONE)
        self.assertTrue(self.queue.snapshot()["items"][0]["predicted"])
        self.queue.stop_all()   # hold it, to look at it while it waits
        self.queue._worker = threading.current_thread()
        self.queue.count_rest("a")
        item = self.queue.snapshot()["items"][0]
        self.assertEqual((item["status"], item["predicted"], item["has_report"]), (vq.WAITING, False, False))
        self.assertEqual(item["progress"]["percent"], 33.3)
        self.queue._worker = None
        self.queue.start()
        self.wait(lambda: self.status("a") == vq.DONE)
        self.assertEqual(runs, [(False, 1 / 3), (True, 1.0)])
        with self.assertRaises(vq.QueueError):   # it is a full count now
            self.queue.count_rest("a")

    # ── Processing ──

    def test_videos_run_one_at_a_time_in_order(self):
        self.start("a", "b", "c")
        self.assertEqual(self.order(vq.WAITING), ["b", "c"])
        for video_id in "abc":
            self.wait(lambda: self.status(video_id) == vq.PROCESSING)
            self.assertEqual(len(self.order(vq.PROCESSING)), 1)
            self.processor.finish(video_id)
        self.wait(lambda: not self.queue.snapshot()["running"])
        self.assertEqual([v for v, _ in self.processor.started], ["a", "b", "c"])
        self.assertEqual(self.order(vq.DONE), ["a", "b", "c"])
        self.assertEqual(self.queue.snapshot()["items"][0]["total_crossings"], 7)

    def test_a_failed_video_does_not_hold_up_the_queue(self):
        self.processor.fail.add("a")
        self.start("a", "b")
        with contextlib.redirect_stderr(io.StringIO()):
            self.processor.finish("a")
            self.wait(lambda: self.status("b") == vq.PROCESSING)
        self.assertEqual(self.status("a"), vq.FAILED)
        self.assertEqual(self.queue.snapshot()["items"][0]["error"], "broken video")

        # Trying again starts from the beginning, behind the others.
        self.processor.fail.clear()
        self.queue.retry("a")
        self.processor.finish("b")
        self.wait(lambda: self.status("a") == vq.DONE)
        self.assertEqual(self.processor.started, [("a", False), ("b", False), ("a", False)])

    def test_videos_can_be_added_while_running(self):
        self.start("a", "b")
        self.add("c", drawn=False)
        self.assertEqual(self.status("c"), vq.DRAFT)
        self.queue.set_annotations("c", [ROAD])
        self.queue.submit()
        self.assertEqual(self.order(vq.WAITING), ["b", "c"])
        self.assertEqual(self.status("a"), vq.PROCESSING)

    def test_a_queue_that_finished_starts_again(self):
        self.start("a")
        self.processor.finish("a")
        self.wait(lambda: not self.queue.snapshot()["running"])
        self.start("b")

    def test_a_queued_video_can_no_longer_be_redrawn(self):
        self.start("a", "b")
        for video_id in "ab":
            with self.assertRaises(vq.QueueError):
                self.queue.set_annotations(video_id, [])

    # ── Reordering and removing ──

    def test_waiting_videos_can_be_reordered(self):
        self.start("a", "b", "c", "d")
        self.queue.reorder(["d", "b", "c"])
        self.assertEqual(self.order(vq.WAITING), ["d", "b", "c"])
        self.processor.finish("a")
        self.wait(lambda: self.status("d") == vq.PROCESSING)

    def test_the_video_being_processed_never_moves(self):
        self.start("a", "b", "c")
        self.queue.reorder(["c", "b", "a"])
        self.assertEqual([v for v, _ in self.states()], ["a", "c", "b"])
        self.assertEqual(self.status("a"), vq.PROCESSING)

    def test_an_out_of_date_order_is_still_applied(self):
        self.start("a", "b", "c", "d")
        self.queue.remove("c")
        self.queue.reorder(["d", "c", "gone"])   # does not know about b
        self.assertEqual(self.order(vq.WAITING), ["d", "b"])

    def test_the_video_being_processed_cannot_be_removed(self):
        self.start("a", "b")
        with self.assertRaises(vq.QueueError):
            self.queue.remove("a")
        self.queue.remove("b")
        self.assertEqual(self.states(), [("a", vq.PROCESSING)])
        with self.assertRaises(vq.UnknownVideo):
            self.queue.remove("b")

    # ── Pause and stop ──

    def test_pause_holds_the_queue(self):
        self.start("a", "b")
        self.queue.pause()
        self.wait(lambda: self.queue.snapshot()["run_state"] == vq.PAUSED)
        self.processor.finish("a")
        time.sleep(0.05)
        self.assertEqual(self.status("a"), vq.PROCESSING)
        self.queue.unpause()
        self.wait(lambda: self.status("a") == vq.DONE)

    def test_stopping_one_video_moves_on_to_the_next(self):
        self.start("a", "b")
        self.queue.stop_video("a")
        self.wait(lambda: self.status("b") == vq.PROCESSING)
        self.assertEqual(self.status("a"), vq.STOPPED)
        self.queue.retry("a")
        self.processor.finish("a")
        self.processor.finish("b")
        self.wait(lambda: self.status("a") == vq.DONE)
        self.assertEqual(self.processor.started[-1], ("a", True))

    def test_a_late_stop_does_not_hit_the_next_video(self):
        self.start("a", "b")
        self.processor.finish("a")
        self.wait(lambda: self.status("b") == vq.PROCESSING)
        with self.assertRaises(vq.QueueError):
            self.queue.stop_video("a")
        self.assertEqual(self.status("b"), vq.PROCESSING)

    def test_a_paused_video_can_be_stopped(self):
        self.start("a", "b")
        self.queue.pause()
        self.wait(lambda: self.queue.snapshot()["run_state"] == vq.PAUSED)
        self.queue.stop_video("a")
        self.wait(lambda: self.status("b") == vq.PROCESSING)
        self.assertEqual(self.queue.snapshot()["run_state"], vq.RUNNING)

    def test_stopping_the_queue_keeps_its_place(self):
        self.start("a", "b", "c")
        self.queue.stop_all()
        self.wait(lambda: not self.queue.snapshot()["running"])
        self.assertTrue(self.queue.snapshot()["halted"])
        self.assertEqual(self.order(vq.WAITING), ["a", "b", "c"])
        self.queue.start()
        self.wait(lambda: self.status("a") == vq.PROCESSING)
        self.assertEqual(self.processor.started, [("a", False), ("a", True)])

    def test_a_stopped_queue_can_be_reordered_before_it_starts_again(self):
        self.start("a", "b")
        self.queue.stop_all()
        self.wait(lambda: not self.queue.snapshot()["running"])
        self.queue.reorder(["b", "a"])
        self.queue.start()
        self.wait(lambda: self.status("b") == vq.PROCESSING)

    def test_pages_are_told_about_the_final_state(self):
        self.start("a")
        self.processor.finish("a")
        self.wait(lambda: not self.queue.snapshot()["running"])
        self.assertEqual(self.snapshots[-1], self.queue.snapshot())


class RunProgressTest(unittest.TestCase):
    def test_speed_is_measured_from_where_the_run_started(self):
        item = vq.QueueItem("a", {})
        run = vq.Run(vq.VideoQueue(None), item, resume=True)
        self.assertIsNone(run.on_progress(9000, 10000)["eta_seconds"])
        run.pace._idle -= 10
        progress = run.on_progress(9100, 10000)
        self.assertAlmostEqual(progress["fps"], 10, delta=0.2)
        self.assertAlmostEqual(progress["eta_seconds"], 90, delta=2)
        self.assertEqual(progress["percent"], 91)


class EstimatesTest(unittest.TestCase):
    def test_each_video_comes_after_the_work_in_front_of_it(self):
        asked = []

        def estimate(meta, high_accuracy, ahead):
            asked.append((meta["n"], ahead))
            return {"seconds": 100, "low": 90, "high": 120} if meta["n"] != "c" else None

        queue = vq.VideoQueue(None, estimate=estimate)
        for n in "abcd":
            queue.add(n, {"n": n})
        queue._items[2].status = vq.PROCESSING      # no estimate, but timed as it goes
        queue._items[2].progress = {"percent": 50, "eta_seconds": 30}
        queue._items[1].status = vq.WAITING
        asked.clear()
        items = queue.snapshot()["items"]
        self.assertEqual(asked, [("c", 0), ("b", 0), ("a", 100), ("d", 200)])
        self.assertEqual(items[0]["estimate_range"], [90, 120])
        self.assertEqual((items[2]["estimate_seconds"], items[2]["estimate_range"]), (None, None))

    def test_a_computer_cools_down_after_a_break(self):
        queue = vq.VideoQueue(None)
        queue._worked, queue._worked_until = 900, time.time() - 10
        self.assertEqual(queue.worked, 900)
        queue._worked_until -= 600
        self.assertEqual(queue.worked, 0)


if __name__ == "__main__":
    unittest.main()
