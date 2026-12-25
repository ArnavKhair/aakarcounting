"""Faster detection on computers without an NVIDIA card or Apple's chip.

OpenVINO runs the same network with the same results. It is made for Intel's
processors and can use the graphics built into them, which PyTorch cannot. The
converted model is made once, next to the original.
"""
import os
import time

import numpy as np

# The picture sizes videos end up at: 16:9 at config.INFERENCE_SIZE.
_TRIAL_SIZE = (736, 1280)
_TRIAL_RUNS = 3


def is_available() -> bool:
    try:
        import openvino  # noqa: F401
        return True
    except ImportError:
        return False


def load(weights_path: str):
    """(model, device): the model ready to use, and what it runs on.

    Raises if anything about it does not work, and the caller then stays with
    PyTorch.
    """
    import openvino as ov
    from ultralytics import YOLO

    folder = _converted(weights_path)
    model = YOLO(folder, task="detect")
    # The first prediction is what loads the model.
    model.predict(source=np.zeros((*_TRIAL_SIZE, 3), np.uint8), imgsz=_TRIAL_SIZE[1],
                  device="cpu", verbose=False)

    core = ov.Core()
    network = core.read_model(_network_file(folder))
    choices = {}
    for device in ("CPU", "GPU"):
        if device == "GPU" and not any(d.startswith("GPU") for d in core.available_devices):
            continue
        try:
            # Full precision. OpenVINO's own choice is half precision on many
            # devices, and that lost 4 of 35 vehicles in one of the test frames.
            compiled = core.compile_model(network, device, {
                "INFERENCE_PRECISION_HINT": ov.Type.f32, "PERFORMANCE_HINT": "LATENCY"})
            choices[device] = (_seconds(compiled), compiled)
        except RuntimeError:
            if device == "CPU":
                raise
    # Built-in graphics can be slower than the processor next to it.
    device = min(choices, key=lambda name: choices[name][0])
    model.predictor.model.backend.ov_compiled_model = choices[device][1]
    return model, f"openvino-{device.lower()}"


def _converted(weights_path: str) -> str:
    folder = os.path.splitext(weights_path)[0] + "_openvino_model"
    # metadata.yaml is written last, so a conversion that was cut short is redone.
    if not os.path.exists(os.path.join(folder, "metadata.yaml")):
        from ultralytics import YOLO
        print("  Preparing the model for this computer (only the first time)...")
        YOLO(weights_path).export(format="openvino", dynamic=True, device="cpu", verbose=False)
    return folder


def _network_file(folder: str) -> str:
    return next(os.path.join(folder, name) for name in os.listdir(folder) if name.endswith(".xml"))


def _seconds(compiled) -> float:
    picture = np.zeros((1, 3, *_TRIAL_SIZE), np.float32)
    compiled(picture)  # the first run also sets things up
    started = time.perf_counter()
    for _ in range(_TRIAL_RUNS):
        compiled(picture)
    return (time.perf_counter() - started) / _TRIAL_RUNS
