"""Registry of available detection models.

One file per model in this package; this module is the only place that knows
the full set. Adding a model means writing models/<name>.py with a create()
factory and adding one MODEL_REGISTRY entry -- nothing in the processing
pipeline needs to change.

Factories are imported lazily so that starting the app does not pull in
ultralytics, and so a missing optional dependency only breaks the model
that needs it.
"""
import importlib

# key -> the module with its create()
MODEL_REGISTRY = {
    "yolov11s_uvh26": "models.yolov11s_uvh26",
}


def create(key: str):
    """Import the model's module and build an unloaded instance."""
    return importlib.import_module(MODEL_REGISTRY[key]).create()
