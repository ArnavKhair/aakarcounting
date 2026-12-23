import csv
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from core import config
from models._device import pick_device
from models._rtdetr import convert_weights, drop_double_boxes
from tools import compare_models


class DeviceTest(unittest.TestCase):
    def pick(self, cuda, mps):
        with mock.patch("torch.cuda.is_available", return_value=cuda), \
                mock.patch("torch.backends.mps.is_available", return_value=mps):
            return pick_device()

    def test_the_graphics_chip_comes_first(self):
        self.assertEqual(self.pick(True, False), "cuda")
        self.assertEqual(self.pick(False, True), "mps")
        self.assertEqual(self.pick(False, False), "cpu")


class DoubleBoxesTest(unittest.TestCase):
    def test_one_box_per_vehicle(self):
        boxes = np.array([[0, 0, 100, 100], [2, 2, 102, 102], [60, 0, 160, 100]], float)
        # The second box is the same car, the third a car partly behind it.
        self.assertEqual(drop_double_boxes(boxes, np.array([0.6, 0.8, 0.5]), 0.7), [1, 2])

    def test_no_boxes(self):
        self.assertEqual(drop_double_boxes(np.zeros((0, 4)), np.zeros(0), 0.7), [])


class ConvertWeightsTest(unittest.TestCase):
    def test_names(self):
        import torch
        one = torch.zeros(3, 1)
        names = {
            "backbone.conv1.conv1_2.norm.weight":
                "model.backbone.model.embedder.embedder.1.normalization.weight",
            "backbone.res_layers.0.blocks.0.short.conv.weight":
                "model.backbone.model.encoder.stages.0.layers.0.shortcut.convolution.weight",
            "backbone.res_layers.1.blocks.0.short.conv.norm.weight":
                "model.backbone.model.encoder.stages.1.layers.0.shortcut.1.normalization.weight",
            "backbone.res_layers.3.blocks.1.branch2b.conv.weight":
                "model.backbone.model.encoder.stages.3.layers.1.layer.1.convolution.weight",
            "decoder.decoder.layers.2.norm2.weight":
                "model.decoder.layers.2.encoder_attn_layer_norm.weight",
            "encoder.encoder.0.layers.0.norm2.weight":
                "model.encoder.aifi.0.layers.0.final_layer_norm.weight",
            "decoder.enc_output.norm.weight": "model.enc_output.1.weight",
        }
        self.assertEqual(list(convert_weights({k: one for k in names})), list(names.values()))

    def test_query_key_and_value_are_split(self):
        import torch
        out = convert_weights({"decoder.decoder.layers.0.self_attn.in_proj_bias": torch.arange(6)})
        self.assertEqual({k.rsplit(".", 2)[-2]: v.tolist() for k, v in out.items()},
                         {"q_proj": [0, 1], "k_proj": [2, 3], "v_proj": [4, 5]})


class ReplayTest(unittest.TestCase):
    """Saved detections counted by the app's own rules."""

    LINES, LABELS = [((160, 0), (160, 240))], ["Road"]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def saved(self, tracks, frames=60):
        """tracks: (first frame, last frame, y, confidence, class)"""
        rows = [(n, 20 + n * 4, y, 80 + n * 4, y + 40, conf, cls)
                for n in range(frames) for first, last, y, conf, cls in tracks if first <= n < last]
        path = self.dir / "saved.npz"
        np.savez(path, rows=np.array(rows, float), classes=np.array(["Sedan", "Truck"]),
                 name="fake", frames=frames, fps=25.0, total=frames, size=(320, 240), seconds=1.0)
        return path

    def test_counts_and_reasons(self):
        path = self.saved([(0, 60, 20, 0.9, 0), (0, 60, 100, 0.5, 1), (26, 32, 180, 0.9, 0)])
        with mock.patch.object(config, "MIN_TRACK_FRAMES_TO_COUNT", 10):
            result = compare_models.count(
                compare_models.SavedDetections(path), self.LINES, self.LABELS)
        self.assertEqual(result["vehicle_counts"], {"Sedan": 1})
        self.assertEqual(
            sorted((r["reason"], r["vehicle_type"]) for r in result["rejected_crossings"]),
            [("low confidence", "Truck"), ("seen too briefly", "Sedan")])
        self.assertEqual(result["crossings_rejected"], 2)

    def test_a_car_with_two_labels_is_one_car(self):
        path = self.saved([(0, 60, 20, 0.9, 0), (0, 60, 21, 0.7, 1)])
        both = compare_models.SavedDetections(path, one_box_per_vehicle=False)
        self.assertEqual(compare_models.count(both, self.LINES, self.LABELS)["total_crossings"], 2)
        one = compare_models.SavedDetections(path)
        self.assertEqual(compare_models.count(one, self.LINES, self.LABELS)["total_crossings"], 1)

    def test_manual_count(self):
        path = self.dir / "manual.csv"
        with open(path, "w", newline="") as f:
            csv.writer(f).writerows([("road", "category", "count"), ("Road", "Taxi", 2),
                                     ("Road", "Cars/Vans/Jeeps", 3), ("Road", "LCV", 1)])
        manual = compare_models.read_manual(path)
        self.assertEqual(manual["Road"], {"Cars/Vans/Jeeps": 5, "LCV": 1})
        counts = {"Road": {"Cars/Vans/Jeeps": 4, "2 Axle Truck": 1}}
        self.assertEqual(compare_models.error(counts, manual), 3)


if __name__ == "__main__":
    unittest.main()
