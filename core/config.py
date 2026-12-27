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

# Videos are counted on about this many frames a second, so that the time a video
# takes follows its length. Every frame costs the same (about 35 ms on an M2 Pro), so
# five minutes at 30 frames a second took 5.2 minutes, and 15 minutes at 15 took 8.5.
# None means every frame.
#
# Only whole steps: every 2nd frame at 30, every 3rd at 50. The steps never go clearly
# below 15, because fast vehicles are lost there (see PREVIEW_FPS). So videos of 24
# and 25 frames a second still use every frame.
#
# On the Ahmedabad clip (30 frames a second, 5 minutes), with two sets of lines, every
# frame counts 564 and 563, and every second one 549 and 555. Most of the difference is
# two-wheelers.
COUNTING_FPS = 15

# Detector input dimensions must be a multiple of this.
STRIDE = 32

# Let a second detector take turns with the first (models/_helper.py). The counts are
# the same. Only on Apple's chip, the one it was tried on. On an M2 Pro:
#
#                             frames a second   processor   graphics chip   memory
#     one detector                         29          4%             80%   1.6 GB
#     two detectors                        41          7%             92%   3.1 GB
#
# It starts only with this much memory free, in GB, and stops when less than the second
# number is left, because a computer that is short of memory slows down altogether.
SECOND_DETECTOR = True
HELPER_START_GB = 2.5
HELPER_STOP_GB = 1.0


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
# This was 0.60 up to v1.3 and 0.50 in v1.4.0. Both throw out ordinary cars: the
# model is torn between Hatchback, Sedan and SUV, and none of them scores high.
# Vehicle by vehicle, against counts made by eye from tools/line_strips.py, at
# INFERENCE_SIZE 1280:
#
#     clip (part counted by eye)       vehicles   found at 0.50   at 0.45
#     HC00011, first 5 minutes              379             362       369
#     Ahmedabad, first minute                99              94        96
#     hiv00011 left, first 2 minutes         48              38        39
#
# In the first five minutes of those clips, 0.45 counts 38 crossings that 0.50
# leaves out. All were looked at: 35 were real vehicles, 2 were second counts of
# one, and 1 could not be seen. At 0.60, Ahmedabad found 68 of 99.
#
# The manual count of 465 for the whole Ahmedabad clip has rows for cars, trucks,
# buses and two-wheelers, and none for autos or LCVs. On those four rows, 0.45
# counts 463 and 0.50 counts 447. The app's total for the clip is higher because
# it has autos and LCVs in it.
#
# v1.4.2 used 0.45. 0.40 counts 13 more on HC00011, hiv00011 and the
# Ahmedabad clip together: 12 are real vehicles in the footage, often half hidden or
# of an unusual shape, and 1 is a second box on an auto. Below 0.40 the pictures no
# longer show clearly what was seen.
MIN_MEAN_CONFIDENCE_TO_COUNT = 0.40

# How far something must get from where it was first seen, as a multiple of its own
# size (corner to corner), before it is taken to have moved. Until then it has no
# box in the preview. The detector takes some huts and stalls for trucks, and
# their boxes shake.
#
# In the first five minutes of hiv00011, a stall with a tarpaulin roof got three
# "truck" and "bus" tracks. None went further than 0.11. Across the four test
# clips, most things that stay where they are remain under 0.3.
MIN_MOVE = 0.3

# Something that crosses a line, but is still standing there this many seconds later
# without ever having moved (MIN_MOVE), is not counted: only its box shook.
#
# A distance alone would throw out real vehicles. Those hidden by others are seen
# for a second or less as they cross, and get no further than 0.11 to 0.26. Nor is
# it enough that something stood still for long: on hiv00011 a motorcyclist waited
# 18 seconds at the line, and was lost from sight just as they rode over it.
#
# At 3 seconds, an auto on hiv00011 was lost: it waited on the line for 3.4 seconds,
# was hidden by a truck, and drove off unseen. Two others that waited 3.6 and 3.8
# seconds were seen again and counted as they set off, so at 5 seconds those two
# count twice. Parked vehicles stood there for 9.6 seconds and more.
STILL_SECONDS = 5

# Two tracks are one vehicle if their boxes overlap by more than the first number,
# for at least this many seconds and this share of the shorter track's frames. It
# then counts once per line. Without the seconds, a scrap of a track a few frames
# long is enough to take two real vehicles for one.
#
# A car waiting close to the camera on the Ahmedabad clip was counted four times. A
# stricter MAX_BOX_OVERLAP for large boxes also stops that, but it lost up to five
# of the 351 vehicles matched by eye on HC00011.
SAME_VEHICLE_OVERLAP = 0.3
SAME_VEHICLE_SECONDS = 1
SAME_VEHICLE_SHARE = 0.5

# A vehicle hidden behind a truck as it crosses is first seen just past the line. It
# counts too (HiddenCrossings in processor.py) if it is first seen within
# HIDDEN_DISTANCE of the line, then gets HIDDEN_MOVE further from it, both as a
# multiple of its own size. The road must have had HIDDEN_MIN_CROSSINGS crossings, a
# share of HIDDEN_ONE_WAY of them in that direction. A box that overlaps a vehicle
# already followed by more than HIDDEN_OVERLAP is not a new vehicle, and nor is one
# centred on it that is HIDDEN_LARGER times as large.
#
# It is also not new if a vehicle that crossed was lost there in the last
# HIDDEN_SECONDS, with as many wheels (2, 3, or 4 and more), and no further on than
# the new one by HIDDEN_BEHIND of its size. In v1.4.3 any vehicle lost nearby was
# enough. In a queue that is mostly the truck that hid the new one, or a motorcycle
# that rode past it, so real vehicles were thrown out.
#
# Checked without a manual count: a queue should give nearly the same total wherever
# the line is drawn across it. Six lines on the right road of hiv00011, 15 minutes:
# 184 to 281 without this, 256 to 300 in v1.4.3, and 271 to 302 now. The line drawn
# for that road is the lowest of the first two ranges, and counts 281 now.
#
# HIDDEN_LARGER: the second boxes seen there were 2.3 to 4.3 times as large as the
# first. Real vehicles behind another one were 0.4 to 1.1 times as large.
HIDDEN_DISTANCE = 0.5
HIDDEN_MOVE = 0.5
HIDDEN_OVERLAP = 0.5
HIDDEN_LARGER = 2
HIDDEN_SECONDS = 10
HIDDEN_BEHIND = 0.1
HIDDEN_START_SECONDS = 2
HIDDEN_MIN_CROSSINGS = 5
HIDDEN_ONE_WAY = 0.85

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
# the detector runs on every frame that is counted (COUNTING_FPS) regardless.
#
# Detecting on fewer frames was tried, because it takes nearly all the time. In videos
# of 15 frames a second it loses the fast vehicles, two-wheelers first. Of 379 vehicles
# counted by eye on HC00011, 351 are found with every frame, 199 with every second
# one, and 97 to 178 when skipping more the fewer vehicles are in view: a clear road
# is where they go fastest. At 30 frames a second, on the Ahmedabad clip, every
# second frame found 93 of 99 instead of 94.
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


def frame_step(fps: float) -> int:
    """Every how many frames of a video one is counted. 1 is every frame."""
    # The 0.1 is for 29.97, which is meant to be 30.
    return max(1, int(fps / COUNTING_FPS + 0.1)) if COUNTING_FPS else 1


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
