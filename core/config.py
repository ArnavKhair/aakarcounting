"""All tuning knobs in one place, so a parameter sweep is one file to edit.

Values here were chosen from measurements on 720p CCTV footage; the reasoning
is in the comments. Change them together with a re-run against known manual
counts, not in isolation.
"""
import math

# --- Detection -------------------------------------------------------------

# Confidence floor for every detector. Deliberately lower than a per-frame
# "looks right" threshold: a marginal detection that persists across frames is
# rescued by tracking, and a spurious one is rejected at counting time by
# MIN_TRACK_FRAMES_TO_COUNT. Detect low, count strict.
DEFAULT_CONFIDENCE = 0.25

# The longest side of the picture the detector looks at. Larger videos are scaled
# down to it, smaller ones are used as they are. None means never scale.
#
# Bigger is not better. The detector was trained on 640-pixel pictures and cannot
# draw a box larger than about 306 by 256 pixels, so in a 2880-pixel picture it
# overlooks the cars and trucks closest to the camera. On the HC00011 clip, a
# count by eye found 379 vehicles in five minutes. Matched at 2880: 102. At 1280:
# 351. It also takes a quarter of the time.
INFERENCE_SIZE = 1280

# One vehicle, one box: when two boxes overlap by more than this, only the surer
# one is kept, whatever the two labels are. Without it a car can be reported
# twice in the same frame, once as a Hatchback and once as a Sedan.
MAX_BOX_OVERLAP = 0.7

# The same for two boxes that are both a truck, bus or LCV. A big vehicle close to
# the camera gets several boxes that overlap by less than the limit above, and was
# counted up to four times (models/_boxes.py says why).
MAX_HEAVY_OVERLAP = 0.3

# Detector input dimensions must be a multiple of this.
STRIDE = 32


# --- Tracking --------------------------------------------------------------

TRACK_ACTIVATION_THRESHOLD = 0.25
MINIMUM_MATCHING_THRESHOLD = 0.8
LOST_TRACK_BUFFER = 60

# Must stay at 1. At 3, ByteTrack never emits a track whose per-frame
# displacement exceeds roughly 0.4-0.5x its box height -- measured, not
# guessed. On 720p footage that silently deletes far-field two-wheelers and
# autos entirely, and churns IDs (one vehicle counted 6-8 times) just below
# that threshold. False positives are filtered at counting time instead.
MINIMUM_CONSECUTIVE_FRAMES = 1

SMOOTHER_LENGTH = 5


# --- Counting --------------------------------------------------------------

# A line crossing only counts if the tracker was seen at least this many
# frames over its whole life. This replaces MINIMUM_CONSECUTIVE_FRAMES as the
# false-positive filter: it rejects flicker without ever making a real vehicle
# invisible to the tracker.
MIN_TRACK_FRAMES_TO_COUNT = 3

# A counted crossing must have a mean confidence above this threshold across
# its entire track life.  Fragmented tracks from ID churn (vehicle gets
# occluded, tracker loses it, re-detects with a new ID) tend to have lower
# average confidence than unbroken tracks.
#
# This was 0.60 up to v1.3, because it brought the Ahmedabad clip to 461 against
# a manual count of 465.  But 0.60 throws out ordinary cars: the model is torn
# between Hatchback, Sedan and SUV, and none of them scores high.  The 465 looks
# too low for that line; how it was counted is not recorded.
# Vehicle by vehicle, against counts made by eye from tools/line_strips.py, at
# INFERENCE_SIZE 1280:
#
#     clip (part counted by eye)       vehicles   found at 0.60   at 0.50
#     Ahmedabad, first minute                99              68        94
#     hiv00011 left, first 2 minutes         48              30        37
#
# At 0.50 the whole Ahmedabad clip comes to 544.  Of the vehicles that 0.60
# leaves out, 60 picked at random were looked at, and all 60 were real.
MIN_MEAN_CONFIDENCE_TO_COUNT = 0.50

# Counting line height as a fraction of frame height.
#
# THIS IS CAMERA-SPECIFIC AND MUST BE SET PER SITE. Since counting is defined
# as line crossings, a line placed off the traffic stream does not undercount
# slightly -- it counts the wrong population entirely.
#
# Measured on the Ahmedabad junction clip (1280x720, camera looking down the
# median, both carriageways running diagonally across the upper half of the
# frame), 600 frames, YOLOv11-S:
#
#     y=360 (0.50)  ->  14 crossings, ALL cars, no two-wheelers at all
#     y=201 (0.28)  ->  20 crossings, mixed
#     y=251 (0.35)  ->  27 crossings, mixed: 16 car, 7 two-wheeler,
#                       3 three-wheeler, 1 LCV
#
# At 0.50 the line sat below the traffic, over the median, and caught only
# vehicles leaving toward the bottom-left corner -- which is why every count
# came back "car". To re-derive this for another camera, plot vehicle
# ground-contact points per image row and put the line through the dense band.
LINE_POSITION = 0.35

# How often the live preview is sent to the browser, in preview frames per
# second of video. This is a view for the operator, not the work itself:
# the detector runs on every frame regardless.
#
# It used to be every second frame, which on 30fps footage meant 15 preview
# frames a second -- for an hour of video, 54000 JPEG encodes and WebSocket
# messages, each one blocking the inference loop while it was sent. At 2fps
# the same hour is 7200, and the preview still reads as a live view.
PREVIEW_FPS = 2

# How often (in frames) to write a checkpoint to disk for crash recovery.
# Checkpoints store crossing events, tracks, and frame number so processing
# can resume from the last saved point if interrupted.
CHECKPOINT_INTERVAL = 10_000


def round_to_stride(value: int, stride: int = STRIDE) -> int:
    """Round up to the next multiple of the detector stride."""
    return int(math.ceil(value / stride) * stride)


def resolve_imgsz(frame) -> int:
    """The long side to detect at for this frame."""
    height, width = frame.shape[:2]
    return round_to_stride(max(detection_size(width, height)))


def detection_size(width: int, height: int) -> tuple:
    """(width, height) of the picture the detector looks at."""
    scale = min(1, INFERENCE_SIZE / max(width, height, 1)) if INFERENCE_SIZE else 1
    return width * scale, height * scale
