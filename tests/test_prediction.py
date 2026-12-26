import copy
import json
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import openpyxl

import server
from core import final_results as fr
from core import prediction
from core.base import BaseModel
from core.video_queue import QueueItem, Run, VideoQueue
from tests.test_final_results import CROSSINGS, make_summary


class ScalingTest(unittest.TestCase):
    def test_a_third_and_at_least_three_minutes(self):
        self.assertAlmostEqual(prediction.share_to_count(900), 1 / 3)
        self.assertAlmostEqual(prediction.share_to_count(300), 0.6)
        self.assertEqual(prediction.share_to_count(180), 1)
        self.assertEqual(prediction.share_to_count(60), 1)
        self.assertAlmostEqual(prediction.share_to_count(None), 1 / 3)

    def test_whole_numbers_that_add_up_and_never_fall_below_the_count(self):
        counts = {"a": 7, "b": 1, "c": 0, "d": 5}
        for share in (1 / 3, 0.41, 0.6, 0.99):
            scaled = prediction.scale_up(counts, share)
            self.assertEqual(sum(scaled.values()), round(13 / share))
            self.assertTrue(all(scaled[k] >= counts[k] for k in counts))
        self.assertEqual(prediction.scale_up({"a": 4, "b": 2}, 1 / 3), {"a": 12, "b": 6})
        self.assertEqual(prediction.scale_up({}, 0.5), {})

    def test_every_total_is_the_sum_of_its_parts(self):
        summary = make_summary()
        before = copy.deepcopy(next(iter(summary["models"].values())))
        prediction.apply(summary, 0.37)
        data = next(iter(summary["models"].values()))
        roads = data["road_counts"].values()
        for road in roads:
            self.assertEqual(road["total"], sum(road["by_type"].values()))
        self.assertEqual(data["total_crossings"], sum(r["total"] for r in roads))
        self.assertEqual(data["total_crossings"], sum(data["vehicle_counts"].values()))
        self.assertEqual(summary["prediction"]["counted"]["total_crossings"], before["total_crossings"])


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.summary = fr.add_categories(prediction.apply(make_summary(), 1 / 3))

    def test_the_message_says_it_is_a_prediction(self):
        text = fr.build_share_text(self.summary)
        self.assertTrue(text.startswith("*Traffic Count Prediction - "))
        self.assertIn("Prediction, not a full count", text)
        self.assertIn("*Predicted total: about 1377 vehicles*", text)
        self.assertIn("- Private Bus: a few", text)
        self.assertIn("- Two Wheeler: about 255", text)

    def test_the_report_and_its_folder_say_so_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            detections = work / "vehicle_counts_m.csv"
            detections.write_text("frame\n1\n")
            folder = fr.publish(work, self.summary, ["left", "right", "center"], Path(tmp) / "final")
            self.assertTrue(folder.name.endswith(" - Prediction"))
            self.assertEqual([p.name for p in folder.iterdir()], [fr.PREDICTION_NAME])
            self.assertTrue(detections.exists(), "counting the rest adds to it")
            book = openpyxl.load_workbook(fr.report_in(folder))
            self.assertEqual(book.sheetnames, ["Predicted by road", "Counted so far", "Crossings counted so far"])
            sheet = book["Predicted by road"]
            self.assertIn("NOT A FULL COUNT", sheet["A1"].value)
            self.assertEqual([c.value for c in sheet[5]][:2], ["Vehicle category", "left"])
            cycle = next(r for r in sheet.iter_rows(min_row=6, values_only=True) if r[0].startswith("Cycle"))
            self.assertEqual(cycle[1:], ("none seen",) * 4)
            self.assertEqual([c.value for c in sheet[22]][:5], ["Total", 702, 648, 27, 1377])
            self.assertEqual([c.value for c in book["Counted so far"][18]][:5], ["Total", 234, 216, 9, 459])
            fr.write_zip(Path(tmp) / "final", [folder], Path(tmp) / "all.zip")


FRAMES = 120


class CarsInTurn(BaseModel):
    """One car after another, each crossing the line; 20 frames a car."""

    name = "fake"
    native_classes = ["Sedan"]

    def load(self):
        pass

    def detect(self, frame):
        n = int(round(frame[:, :, 0].mean() / 2))
        x = 10 + (n % 20) * 12
        y = 30 if (n // 20) % 2 else 170   # far apart, so that it is a new car
        return [self.make_detection((x, y, x + 60, y + 40), 0.9, "Sedan")]


class WholeRunTest(unittest.TestCase):
    """The server's own processing, in both modes, with only the detector replaced."""

    def setUp(self):
        warnings.simplefilter("ignore")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.video = str(self.dir / "video.avi")
        writer = cv2.VideoWriter(self.video, cv2.VideoWriter_fourcc(*"MJPG"), 15, (320, 240))
        for n in range(FRAMES):
            writer.write(np.full((240, 320, 3), n * 2, np.uint8))
        writer.release()
        for name, value in {"OUTPUT_DIR": self.dir / "outputs", "FINAL_RESULTS_DIR": self.dir / "final",
                            "DEBUG_DIR": self.dir / "debug"}.items():
            if hasattr(server, name):
                patch = mock.patch.object(server, name, value)
                patch.start()
                self.addCleanup(patch.stop)
        for patch in (mock.patch.object(server, "_get_model", lambda *_: CarsInTurn()),
                      mock.patch.object(server.processing_speed, "add_run"),
                      mock.patch.object(prediction, "MIN_SECONDS", 1),
                      mock.patch("builtins.print")):
            patch.start()
            self.addCleanup(patch.stop)

    def item(self, video_id, high_accuracy, predict):
        item = QueueItem(video_id, {"path": self.video, "filename": "Road.avi", "duration": FRAMES / 15,
                                    "width": 320, "height": 240, "fps": 15, "frames": FRAMES})
        item.submitted_at = time.time()
        item.high_accuracy, item.prediction = high_accuracy, predict
        item.annotations = [{"label": "Road", "normalized": True,
                             "polygon": [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 1, "y": 1}],
                             "line": {"start": {"x": 0.5, "y": 0}, "end": {"x": 0.5, "y": 1}}}]
        return item

    def process(self, item, resume=False):
        return server._process_video(item, Run(VideoQueue(lambda *_: None), item, resume))

    def test_predict_then_count_the_rest(self):
        for high_accuracy in (False, True):
            with self.subTest(high_accuracy=high_accuracy):
                digit = str(int(high_accuracy))
                full = self.process(self.item("a" * 11 + digit, high_accuracy, False))
                self.assertNotIn("prediction", full)
                full_total = full["models"]["fake"]["total_crossings"]
                self.assertGreaterEqual(full_total, 5)

                item = self.item("b" * 11 + digit, high_accuracy, True)
                predicted = self.process(item)
                self.assertEqual(predicted["models"]["fake"]["total_frames"], FRAMES // 3)
                self.assertAlmostEqual(predicted["prediction"]["share"], 1 / 3, places=3)
                counted = predicted["prediction"]["counted"]["total_crossings"]
                self.assertEqual(predicted["models"]["fake"]["total_crossings"], counted * 3)
                self.assertEqual(item.progress["percent"], 100)

                item.prediction = False
                rest = self.process(item, resume=True)
                self.assertNotIn("prediction", rest)
                self.assertEqual(rest["models"]["fake"]["total_crossings"], full_total)
                self.assertEqual(rest["models"]["fake"]["total_frames"], FRAMES)
                saved = json.loads((server.OUTPUT_DIR / item.video_id / "summary.json").read_text())
                self.assertNotIn("prediction", saved)
                a, b = [(server.FINAL_RESULTS_DIR / s["results_folder"] / fr.DETECTIONS_NAME).read_text()
                        for s in (full, rest)]
                self.assertEqual(a.count("\n"), b.count("\n"))

    def test_stopped_by_the_user_before_that_is_no_prediction(self):
        item = self.item("c" * 12, False, True)
        run = Run(VideoQueue(lambda *_: None), item, False)
        run.stop(requeue=False)
        self.assertIsNone(server._process_video(item, run))


if __name__ == "__main__":
    unittest.main()
