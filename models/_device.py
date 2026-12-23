"""Where a detector runs: the graphics chip when there is one.

Neither PyTorch nor Ultralytics picks Apple's graphics chip by itself, so it
has to be asked for.
"""


def pick_device() -> str:
    """"cuda" for an NVIDIA card, "mps" for Apple's chip, otherwise "cpu"."""
    import torch

    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"
