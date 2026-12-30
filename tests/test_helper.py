import sys
import unittest
from unittest import mock

import numpy as np

from core import config
from core.base import BaseModel
from models import _helper

# A helper whose detector says how bright the picture is, in place of the real one.
PROGRAM = """
import os, sys
from types import SimpleNamespace as Found
from models._helper import _serve
class Model:
    def detect(self, frame):
        if frame[0, 0, 0] == 99:
            os._exit(1)
        return [Found(bbox=(0, 1, frame.shape[1], frame.shape[0]),
                      confidence=float(frame.mean()) / 7, native_class="Sedan")]
print("ready", flush=True)
_serve(Model(), sys.stdin, sys.stdout)
"""


class Fake(BaseModel):
    name, native_classes = "fake", ["Sedan"]

    def load(self):
        pass

    def detect(self, frame):
        return []


def picture(value, size=(48, 64)):
    return np.full((*size, 3), value, np.uint8)


class HelperTest(unittest.TestCase):
    def setUp(self):
        room = mock.patch.object(_helper, "free_gigabytes", lambda: 8.0)
        room.start()
        self.addCleanup(room.stop)
        self.helper = _helper.Helper({}, Fake().make_detection, [sys.executable, "-c", PROGRAM])
        self.addCleanup(self.helper.close)
        self.assertTrue(self.helper.wait(30))

    def test_it_sees_each_picture_and_answers_exactly(self):
        for value, size in ((10, (48, 64)), (11, (48, 64)), (12, (96, 128))):
            (found,) = self.helper.detect(picture(value, size))
            self.assertEqual(found, Fake().make_detection((0, 1, size[1], size[0]), value / 7, "Sedan"))

    def test_it_says_so_when_the_program_ends(self):
        with self.assertRaises(_helper.HelperGone):
            self.helper.detect(picture(99))

    def test_it_makes_way_when_memory_runs_low(self):
        with mock.patch.object(_helper, "free_gigabytes", lambda: config.HELPER_STOP_GB / 2):
            with self.assertRaises(_helper.HelperGone):
                self.helper.detect(picture(1))
        self.assertIsNotNone(self.helper._process.poll())


class StartTest(unittest.TestCase):
    def test_only_with_enough_memory_and_when_switched_on(self):
        for free, on, starts in ((8, True, True), (1, True, False), (8, False, False)):
            with self.subTest(free=free, on=on), mock.patch.object(_helper, "Helper") as helper, \
                    mock.patch.object(_helper, "free_gigabytes", lambda: free), \
                    mock.patch.object(config, "SECOND_DETECTOR", on):
                self.assertEqual(_helper.start({}, None) is not None, starts)
                self.assertEqual(helper.called, starts)


if __name__ == "__main__":
    unittest.main()
