import unittest

import numpy as np

from tools import line_strips


class LineStripsTest(unittest.TestCase):
    def test_a_row_holds_the_pixels_along_the_line(self):
        frame = np.zeros((100, 200, 3), np.uint8)
        frame[:, 100:] = 200  # the right half is bright
        row = line_strips.read_line(frame, line_strips.line_map((50, 40), (150, 60), width=101))
        self.assertEqual(row.shape, (101, 3))
        self.assertLess(row[:45].max(), 10)
        self.assertGreater(row[56:].min(), 190)

    def test_a_steep_line_and_one_past_the_edge(self):
        frame = np.full((100, 200, 3), 90, np.uint8)
        row = line_strips.read_line(frame, line_strips.line_map((100, 90), (100, -20), width=50))
        self.assertEqual(row[0, 0], 90)
        self.assertEqual(row[-1, 0], 0)

    def test_every_frame_is_a_row_with_the_time_beside_it(self):
        rows = np.full((150, 30, 3), 50, np.uint8)
        picture = line_strips.draw_picture(rows, first_frame=0, fps=15)
        self.assertEqual(picture.shape, (150 * line_strips.ROW_HEIGHT,
                                         30 + line_strips.MARGIN, 3))
        marked = np.flatnonzero(picture[:, line_strips.MARGIN - 4].max(1) > 200)
        self.assertEqual(marked.tolist(), [0, 150])  # 0 and 5 seconds


if __name__ == "__main__":
    unittest.main()
