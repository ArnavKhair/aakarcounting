"""Predicts the counts of a whole video from its first part.

With "Prediction" on, a video is counted up to share_to_count() and stopped
there. What was counted is then scaled up to the length of the video: 100
vehicles in the first 5 of 15 minutes become 300. That gives a feel for the
numbers in about a third of the time. It is not a count, and everything that
shows these numbers has to say so.

Tried on finished counts of 4 videos (5 sets of lines, 5 to 15 minutes), this
put the total 5% off on average (9% at worst), the roads 9% and the categories
on each road 17%. Compared with the software's own full count, that is: whatever
it miscounts, a prediction repeats. Smarter ways gained little: following the rhythm of traffic
signals gained nothing, and counting short pieces spread over the video 1 to 4
points. What goes wrong is mostly traffic that changes later on, which the
first part cannot show.
"""
import math

SHARE = 1 / 3
# Less than this says too little, however short the video is.
MIN_SECONDS = 180
# Predictions below this rest on a handful of vehicles, so no number is shown.
A_FEW = 10

_ERRORS = ("In tests on 4 videos, the predicted total was off by about 5% on average, "
           "a road by 9%, and one category on one road by 17%. It can be more, "
           "above all when traffic changes later in the video.")


def share_to_count(duration) -> float:
    """The part of a video to count, from 0 to 1. 1 means that the video is too
    short to predict, and is counted as usual."""
    if not duration or duration <= 0:
        return SHARE
    return min(1.0, max(SHARE, MIN_SECONDS / duration))


def frames_to_count(total_frames: int, duration) -> int:
    return math.ceil(total_frames * share_to_count(duration))


def scale_up(counts: dict, share: float) -> dict:
    """Counts of a part -> whole numbers for all of it, which add up to the
    scaled total. None is ever lower than what was already counted."""
    exact = {name: count / share for name, count in counts.items()}
    scaled = {name: math.floor(value + 1e-9) for name, value in exact.items()}
    missing = round(sum(exact.values())) - sum(scaled.values())
    by_remainder = sorted(exact, key=lambda name: scaled[name] - exact[name])
    for name in by_remainder[:missing]:
        scaled[name] += 1
    return scaled


def apply(summary: dict, share: float) -> dict:
    """Replace the counts of the first part by the prediction for the whole
    video. The counts themselves move to summary["prediction"]["counted"]."""
    data = next(iter(summary["models"].values()))
    roads = data.get("road_counts") or {}
    summary["prediction"] = {
        "share": round(share, 4),
        "counted_seconds": round((summary.get("duration_seconds") or 0) * share, 2),
        "accuracy_note": _ERRORS,
        "a_few": A_FEW,
        "counted": {
            "total_crossings": data["total_crossings"],
            "vehicle_counts": data["vehicle_counts"],
            "road_counts": {label: {"total": road["total"], "by_type": road["by_type"]}
                            for label, road in roads.items()},
        },
    }

    everything = {}
    predicted_roads = {}
    for label, road in roads.items():
        by_type = scale_up(road["by_type"], share)
        predicted_roads[label] = {"total": sum(by_type.values()), "by_type": by_type}
        for name, count in by_type.items():
            everything[name] = everything.get(name, 0) + count
    if not roads:
        everything = scale_up(data["vehicle_counts"], share)
    data["road_counts"] = predicted_roads
    data["vehicle_counts"] = dict(sorted(everything.items(), key=lambda item: -item[1]))
    data["total_crossings"] = sum(everything.values())
    # By the shared vehicle classes: nothing shows it, and it would still be the
    # count of the first part.
    data.pop("canonical_counts", None)
    return summary


def show(count):
    """A predicted number as the user sees it. None stays as it is.

    0 would claim that there are none in the part that was not looked at."""
    if count == 0:
        return "none seen"
    return "a few" if count and count < A_FEW else count
