import base64
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

import server
from core import final_results, uploads
from core.video_queue import PROCESSING

ROOT = Path(__file__).resolve().parent.parent


class LeftoverUploadsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def folder(self, name, age=0):
        folder = self.root / name
        folder.mkdir()
        (folder / "video.mp4").write_bytes(b"x" * 1000)
        then = time.time() - age
        os.utime(folder / "video.mp4", (then, then))
        os.utime(folder, (then, then))
        return folder

    def test_folder_of_an_app_that_was_killed_is_removed(self):
        code = ("import sys; from core.uploads import UploadFolder; f = UploadFolder(sys.argv[1]);"
                "(f.path / 'video.mp4').write_bytes(b'x' * 1000);"
                "print(f.path, flush=True); sys.stdin.read()")
        app = subprocess.Popen([sys.executable, "-c", code, str(self.root)], cwd=ROOT,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            folder = Path(app.stdout.readline().strip())
            self.assertEqual(uploads.remove_leftovers(self.root), 0)
            self.assertTrue((folder / "video.mp4").exists())   # that app is still open
        finally:
            app.kill()
            app.communicate()
        self.assertEqual(uploads.remove_leftovers(self.root), 1000)
        self.assertFalse(folder.exists())

    def test_folders_from_before_the_lock(self):
        old = self.folder("vcai_uploads_old", age=2 * uploads.UNLOCKED_MAX_AGE)
        recent = self.folder("vcai_uploads_recent")
        other = self.folder("someone_else", age=2 * uploads.UNLOCKED_MAX_AGE)
        uploads.remove_leftovers(self.root)
        self.assertEqual([old.exists(), recent.exists(), other.exists()], [False, True, True])

    def test_closing_removes_the_folder(self):
        own = uploads.UploadFolder(self.root)
        own.remove()
        self.assertFalse(own.path.exists())


class LeftoverRunsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_folder(self, name, summary=None):
        folder = self.root / name
        folder.mkdir()
        for file in ("checkpoint.json", "checkpoint.json.bak", "vehicle_counts_x.csv", "crossings_x.csv"):
            (folder / file).write_text("x")
        if summary is not None:
            (folder / "summary.json").write_text(json.dumps(summary))
        return folder

    def files(self, folder):
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else None

    def test_a_run_that_did_not_finish_leaves_nothing(self):
        folder = self.run_folder("stopped")
        final_results.remove_leftovers(folder)
        self.assertIsNone(self.files(folder))
        final_results.remove_leftovers(folder)   # there is nothing to do, and no error

    def test_a_prediction_keeps_what_the_results_page_needs(self):
        folder = self.run_folder("predicted", {"results_folder": "1/2/3", "prediction": {}})
        final_results.remove_leftovers(folder)
        self.assertEqual(self.files(folder), ["summary.json"])

    def test_the_only_copy_of_a_log_stays(self):
        for name, summary in (("old", {}), ("no report", {"report_error": "disk full"})):
            folder = self.run_folder(name, summary)
            final_results.remove_leftovers(folder)
            self.assertEqual(len(self.files(folder)), 5)

    def test_closing_the_app_leaves_the_run_that_is_still_going(self):
        going, stopped = self.run_folder("going"), self.run_folder("stopped")
        items = [{"video_id": "going", "status": PROCESSING}, {"video_id": "stopped", "status": "stopped"}]
        with mock.patch.object(server, "OUTPUT_DIR", self.root), mock.patch.object(server, "_upload_folder"), \
                mock.patch.object(server, "video_queue", mock.Mock(snapshot=lambda: {"items": items})):
            server._cleanup()
        self.assertEqual((len(self.files(going)), self.files(stopped)), (4, None))


class DebugPicturesTest(unittest.TestCase):
    def test_small_pictures_and_only_recent_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            debug = Path(tmp)
            for n in range(12):
                folder = debug / f"20250101-0000{n:02d}_x"
                folder.mkdir()
                for name in ("drawing.png", "processing_view.jpg", "report.json"):
                    (folder / name).write_bytes(b"x")
            picture = "data:image/jpeg;base64," + base64.b64encode(b"jpeg").decode()
            frame = np.zeros((2160, 3840, 3), np.uint8)
            with mock.patch.object(server, "DEBUG_DIR", debug), \
                    mock.patch.dict(server.video_store, {"abc": {"path": "none.mp4"}}), \
                    mock.patch.object(server, "_render_processing_view", lambda *_: (frame, {})), \
                    contextlib.redirect_stdout(io.StringIO()):
                saved = Path(server.debug_snapshot("abc", {"canvas_jpeg": picture})["saved"])
            self.assertEqual((saved / "drawing.jpg").read_bytes(), b"jpeg")
            self.assertEqual(cv2.imread(str(saved / "processing_view.jpg")).shape, (900, 1600, 3))
            self.assertEqual(len(list(debug.glob("*/report.json"))), 13)
            self.assertEqual(len(list(debug.glob("*/processing_view.jpg"))), 10)
            self.assertEqual(len(list(debug.glob("*/drawing.png"))), 9)


if __name__ == "__main__":
    unittest.main()
