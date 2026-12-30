"""One box per vehicle, whatever the detector says."""
import numpy as np

from accurate.core import config, taxonomy

_HEAVY = {taxonomy.LCV, taxonomy.BUS, taxonomy.TRUCK, taxonomy.MULTI_AXLE}


def drop_double_boxes(boxes, scores, max_overlap: float) -> list:
    """Indexes of the boxes to keep, surest first: one box per vehicle,
    whatever its label."""
    kept = []
    order = np.argsort(-scores)
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    while len(order):
        best, order = order[0], order[1:]
        kept.append(int(best))
        width = np.minimum(boxes[best, 2], boxes[order, 2]) - np.maximum(boxes[best, 0], boxes[order, 0])
        height = np.minimum(boxes[best, 3], boxes[order, 3]) - np.maximum(boxes[best, 1], boxes[order, 1])
        shared = np.clip(width, 0, None) * np.clip(height, 0, None)
        overlap = shared / np.maximum(areas[best] + areas[order] - shared, 1e-9)
        order = order[overlap <= max_overlap]
    return kept


def drop_repeated_heavy(detections: list) -> list:
    """Keep the surest of the boxes around one truck or bus.

    The network cannot draw a box larger than about 306 by 256 of its own
    pixels. A vehicle bigger than that gets several boxes of that size, a step
    apart, and would be counted once for each. They overlap less than two boxes
    around a car do, so they have a limit of their own.
    """
    kept, heavy = [], []
    for found in sorted(detections, key=lambda d: -d.confidence):
        if found.canonical_class in _HEAVY:
            if any(overlap(found.bbox, other) > config.MAX_HEAVY_OVERLAP for other in heavy):
                continue
            heavy.append(found.bbox)
        kept.append(found)
    return kept


def overlap(a, b) -> float:
    """The part two boxes share, from 0 to 1."""
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0.0
    shared = width * height
    return shared / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - shared)
