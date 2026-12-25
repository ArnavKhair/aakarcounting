import hashlib
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent

# "Higher accuracy" has to keep counting as v1.4.4 did. If this fails because of a
# change in accurate/, undo the change and make it in core/ or models/ instead.
FROZEN = {
    "__init__.py": "58fe7156b5f657c4",
    "core/__init__.py": "e3b0c44298fc1c14",
    "core/base.py": "8d9b5540b6016f0b",
    "core/config.py": "e60b5d2fb8d4fa36",
    "core/feed.py": "3685e90d2a8c1c5a",
    "core/overlay.py": "3e6da5623729529d",
    "core/processor.py": "4cf3143344d20838",
    "core/taxonomy.py": "702eeed79b27ee5e",
    "core/video.py": "f3b6ffe740dfdecb",
    "models/__init__.py": "e3b0c44298fc1c14",
    "models/_boxes.py": "f8e4c94200bb7e8f",
    "models/_device.py": "e4988c4d782cdc41",
    "models/_openvino.py": "43d18a84c13d650a",
    "models/_ultralytics.py": "151db9f6b3b27106",
    "models/yolov11s_uvh26.py": "7207e26416ceb041",
}


class AccurateTest(unittest.TestCase):
    def test_nothing_in_it_has_changed(self):
        found = {}
        for path in (ROOT / "accurate").rglob("*.py"):
            # Windows may have turned the line ends into its own.
            text = path.read_bytes().replace(b"\r\n", b"\n")
            found[path.relative_to(ROOT / "accurate").as_posix()] = hashlib.sha256(text).hexdigest()[:16]
        self.assertEqual(found, FROZEN)

    def test_it_uses_none_of_the_code_that_may_change(self):
        # In a process of its own, where nothing else has been imported.
        loaded = subprocess.run(
            [sys.executable, "-W", "ignore", "-c",
             "import sys, accurate.core.processor, accurate.models.yolov11s_uvh26\n"
             "print(*sorted(m for m in sys.modules if m.split('.')[0] in ('core', 'models')))"],
            cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(loaded, ["core", "core.paths"])   # only where the files are

    def test_it_counts_every_frame_and_the_other_way_does_not(self):
        from accurate.core import processor as accurate
        from core import processor
        from core.base import BaseModel

        class SeesNothing(BaseModel):
            name, native_classes = "fake", ["Sedan"]

            def load(self):
                pass

            def detect(self, frame):
                return []

        warnings.simplefilter("ignore")
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "video.avi")
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 30, (64, 48))
            for _ in range(20):
                writer.write(np.zeros((48, 64, 3), np.uint8))
            writer.release()
            frames = [p.run_single_model(SeesNothing(), path, folder)["total_frames"]
                      for p in (accurate, processor)]
        self.assertEqual(frames, [20, 10])


if __name__ == "__main__":
    unittest.main()
