"""Shared loading and inference for the Ultralytics YOLO checkpoints.

The three YOLO models in this project differ only in which HuggingFace
checkpoint they pull, so the mechanics live here and each model file supplies
its own identity and weights.
"""
import os

from huggingface_hub import hf_hub_download
from ultralytics import YOLO

from core import config
from core.base import BaseModel, Detection
from core.paths import WEIGHTS_DIR, ensure_weights_dir
from models import _helper, _openvino
from models._boxes import drop_repeated_heavy
from models._device import pick_device


class UltralyticsModel(BaseModel):
    def __init__(self, repo_id: str, filename: str, model_name: str,
                 local_name: str, declared_classes: list[str] | None = None,
                 conf: float = config.DEFAULT_CONFIDENCE,
                 one_box_per_vehicle: bool = True, device: str | None = None,
                 input_size: int | None = None):
        self._repo_id = repo_id
        self._filename = filename
        self._model_name = model_name
        self._local_name = local_name
        # Declared up front so the UI can describe a model before it is
        # loaded; replaced with the checkpoint's real names at load().
        self._native_classes = list(declared_classes or [])
        self._conf = conf
        self._one_box_per_vehicle = one_box_per_vehicle
        self._device = device      # what PyTorch is told to use
        self._runs_on = device     # what the detection really runs on
        self._input_size = input_size  # None: config decides
        self._model = None

    @property
    def name(self) -> str:
        return self._model_name

    @property
    def native_classes(self) -> list[str]:
        return self._native_classes

    @property
    def device(self) -> str:
        return self._runs_on or "cpu"

    @property
    def weights_path(self) -> str:
        return os.path.join(WEIGHTS_DIR, self._local_name)

    def _download(self):
        ensure_weights_dir()
        print(f"  Downloading {self._model_name} from {self._repo_id}...")
        hf_hub_download(
            repo_id=self._repo_id,
            filename=self._filename,
            local_dir=WEIGHTS_DIR,
            local_dir_use_symlinks=False,
        )
        # hf_hub_download preserves the repo's subdirectories, so a filename
        # like "weights/YOLOv11-S/model.pt" lands nested. Flatten it onto the
        # local name we expect, then clear the empty directories it left.
        downloaded = os.path.join(WEIGHTS_DIR, self._filename)
        target = self.weights_path
        if downloaded != target:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.rename(downloaded, target)
            parent = os.path.dirname(downloaded)
            while parent != WEIGHTS_DIR and os.path.isdir(parent) and not os.listdir(parent):
                os.rmdir(parent)
                parent = os.path.dirname(parent)
        print(f"  Downloaded {self._local_name}")

    def load(self):
        if not os.path.exists(self.weights_path):
            self._download()

        self._model = YOLO(self.weights_path)
        self._runs_on = self._device = self._device or pick_device()
        # The checkpoint is the authority on class names -- the declared list
        # is only a placeholder for the UI.
        self._native_classes = list(self._model.names.values())
        if self._device == "cpu" and _openvino.is_available():
            try:
                self._model, self._runs_on = _openvino.load(self.weights_path)
            except Exception as error:  # slower, but it works
                print(f"  OpenVINO cannot be used, staying with PyTorch: {error}")

    def start_helper(self):
        # Only where it was measured to help. An NVIDIA card may differ.
        if self._device != "mps":
            return None
        return _helper.start({
            "repo_id": self._repo_id, "filename": self._filename,
            "model_name": self._model_name, "local_name": self._local_name,
            "conf": self._conf, "one_box_per_vehicle": self._one_box_per_vehicle,
            "device": self._device, "input_size": self._input_size,
        }, self.make_detection)

    def detect(self, frame) -> list[Detection]:
        if self._model is None:
            raise RuntimeError(f"{self._model_name} not loaded. Call load() first.")

        # Not the Ultralytics default of 640. On 720p input that halves every
        # object before the network sees it, which is what was losing distant
        # two-wheelers. See config.INFERENCE_SIZE.
        results = self._model.predict(
            source=frame,
            conf=self._conf,
            imgsz=self._input_size or config.resolve_imgsz(frame),
            iou=config.MAX_BOX_OVERLAP,
            agnostic_nms=self._one_box_per_vehicle,
            device=self._device,
            verbose=False,
        )

        detections = []
        for result in results:
            # Fetched from the graphics chip in one go. Asking for each number of
            # each box separately took longer than some of the detection itself.
            for x1, y1, x2, y2, confidence, label in result.boxes.data.tolist():
                detections.append(self.make_detection(
                    (int(x1), int(y1), int(x2), int(y2)), confidence,
                    self._model.names[int(label)]))
        return drop_repeated_heavy(detections) if self._one_box_per_vehicle else detections
