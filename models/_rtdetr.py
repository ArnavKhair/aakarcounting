"""Loading and inference for RT-DETRv2-S (ResNet-18) checkpoints.

The UVH-26 team trained with the authors' own code (github.com/lyuwenyu/RT-DETR)
and published its training checkpoint. The same network ships with the
transformers library under different layer names, so the weights are renamed
once, after the download, and saved next to the other models.
"""
import os
import re

import cv2
import numpy as np

from core import config
from core.base import BaseModel, Detection
from core.paths import WEIGHTS_DIR, ensure_weights_dir
from models._device import pick_device

# The network was trained on pictures stretched to this size.
INPUT_SIZE = 640

_NORM_OR_CONV = {"conv": "convolution", "norm": "normalization"}
_STAGE = r"^backbone\.res_layers\.(\d)\.blocks\.(\d)\."
_HF_STAGE = "model.backbone.model.encoder.stages.{0}.layers.{1}."

# (name in the checkpoint, name in transformers). The first match is used.
_RENAMES = [
    (r"^backbone\.conv1\.conv1_(\d)\.(conv|norm)\.",
     lambda m: f"model.backbone.model.embedder.embedder.{int(m[1]) - 1}.{_NORM_OR_CONV[m[2]]}."),
    (_STAGE + r"short\.conv\.(conv|norm)\.",
     lambda m: _HF_STAGE.format(m[1], m[2]) + f"shortcut.1.{_NORM_OR_CONV[m[3]]}."),
    (_STAGE + r"short\.(conv|norm)\.",
     lambda m: _HF_STAGE.format(m[1], m[2]) + f"shortcut.{_NORM_OR_CONV[m[3]]}."),
    (_STAGE + r"branch2([ab])\.(conv|norm)\.",
     lambda m: _HF_STAGE.format(m[1], m[2]) + f"layer.{'ab'.index(m[3])}.{_NORM_OR_CONV[m[4]]}."),
    (r"^(encoder|decoder)\.input_proj\.(\d)\.(conv|norm)\.",
     lambda m: f"model.{m[1]}_input_proj.{m[2]}.{('conv', 'norm').index(m[3])}."),
    (r"^encoder\.encoder\.0\.", lambda m: "model.encoder.aifi.0."),
    (r"^encoder\.", lambda m: "model.encoder."),
    (r"^decoder\.decoder\.layers\.", lambda m: "model.decoder.layers."),
    (r"^decoder\.dec_score_head\.", lambda m: "model.decoder.class_embed."),
    (r"^decoder\.dec_bbox_head\.", lambda m: "model.decoder.bbox_embed."),
    (r"^decoder\.query_pos_head\.", lambda m: "model.decoder.query_pos_head."),
    (r"^decoder\.enc_output\.(proj|norm)\.",
     lambda m: f"model.enc_output.{('proj', 'norm').index(m[1])}."),
    (r"^decoder\.", lambda m: "model."),
]
_ENCODER_LAYER = {".norm1.": ".self_attn_layer_norm.", ".norm2.": ".final_layer_norm."}
_DECODER_LAYER = {".norm1.": ".self_attn_layer_norm.", ".norm2.": ".encoder_attn_layer_norm.",
                  ".norm3.": ".final_layer_norm.", ".cross_attn.": ".encoder_attn.",
                  "num_points_scale": "n_points_scale"}
_EITHER_LAYER = {".linear1.": ".mlp.fc1.", ".linear2.": ".mlp.fc2.",
                 "self_attn.out_proj": "self_attn.o_proj"}


def convert_weights(source: dict) -> dict:
    """The authors' weights under the names transformers uses."""
    converted = {}
    for name, value in source.items():
        for pattern, rename in _RENAMES:
            renamed, found = re.subn(pattern, rename, name)
            if found:
                name = renamed
                break
        swaps = {}
        if ".encoder.aifi." in name:
            swaps = {**_ENCODER_LAYER, **_EITHER_LAYER}
        elif ".decoder.layers." in name:
            swaps = {**_DECODER_LAYER, **_EITHER_LAYER}
        for old, new in swaps.items():
            name = name.replace(old, new)

        # Query, key and value are one block of numbers in the checkpoint.
        packed = re.search(r"in_proj_(weight|bias)$", name)
        if packed:
            for letter, part in zip("qkv", value.chunk(3)):
                converted[f"{name[:packed.start()]}{letter}_proj.{packed[1]}"] = part.clone()
        else:
            converted[name] = value
    return converted


def build_network(num_labels: int):
    """An empty RT-DETRv2-S network."""
    from transformers import RTDetrResNetConfig, RTDetrV2Config, RTDetrV2ForObjectDetection

    backbone = RTDetrResNetConfig(
        depths=[2, 2, 2, 2], hidden_sizes=[64, 128, 256, 512], layer_type="basic",
        embedding_size=64, out_features=["stage2", "stage3", "stage4"],
        downsample_in_first_stage=False, downsample_in_bottleneck=False)
    return RTDetrV2ForObjectDetection(RTDetrV2Config(
        backbone_config=backbone, encoder_in_channels=[128, 256, 512],
        hidden_expansion=0.5, decoder_layers=3, num_labels=num_labels,
        anchor_image_size=None))


def load_weights(network, weights: dict):
    """Fill the network, refusing weights that do not fit it exactly."""
    result = network.load_state_dict(weights, strict=False)
    # The heads are listed twice in transformers: one set of numbers, two names.
    missing = [k for k in result.missing_keys if f"model.decoder.{k}" not in weights]
    unused = [k for k in result.unexpected_keys
              if not k.endswith("num_batches_tracked")
              and k not in ("model.anchors", "model.valid_mask")]
    if missing or unused:
        raise RuntimeError(f"The model file does not fit the network: "
                           f"missing {missing[:3]}, not used {unused[:3]}")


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


class RTDetrModel(BaseModel):
    def __init__(self, repo_id: str, filename: str, model_name: str, local_name: str,
                 classes: list, conf: float = config.DEFAULT_CONFIDENCE,
                 max_overlap: float = config.MAX_BOX_OVERLAP, device: str | None = None):
        self._repo_id = repo_id
        self._filename = filename
        self._model_name = model_name
        self._local_name = local_name
        self._classes = list(classes)
        self._conf = conf
        self._max_overlap = max_overlap
        self._device = device
        self._network = None

    @property
    def name(self) -> str:
        return self._model_name

    @property
    def native_classes(self) -> list[str]:
        return self._classes

    @property
    def device(self) -> str:
        return self._device or "cpu"

    @property
    def weights_path(self) -> str:
        return os.path.join(WEIGHTS_DIR, self._local_name)

    def _download(self):
        import tempfile

        import torch
        from huggingface_hub import hf_hub_download

        ensure_weights_dir()
        print(f"  Downloading {self._model_name} from {self._repo_id}...")
        with tempfile.TemporaryDirectory(dir=WEIGHTS_DIR) as folder:
            path = hf_hub_download(repo_id=self._repo_id, filename=self._filename,
                                   local_dir=folder)
            checkpoint = torch.load(path, map_location="cpu", weights_only=True)
            # Written in full before it gets its name, so an interrupted
            # download is never taken for a model.
            part = os.path.join(folder, "converted.pt")
            torch.save(convert_weights(checkpoint["ema"]["module"]), part)
            os.replace(part, self.weights_path)
        print(f"  Downloaded {self._local_name}")

    def load(self):
        import torch

        if not os.path.exists(self.weights_path):
            self._download()
        # Label 0 is not used: the training data numbered its labels from 1.
        network = build_network(num_labels=len(self._classes) + 1)
        load_weights(network, torch.load(self.weights_path, map_location="cpu", weights_only=True))
        self._device = self._device or pick_device()
        self._network = network.to(self._device).eval()

    def detect(self, frame) -> list[Detection]:
        import torch

        if self._network is None:
            raise RuntimeError(f"{self._model_name} not loaded. Call load() first.")

        height, width = frame.shape[:2]
        picture = cv2.resize(frame, (INPUT_SIZE, INPUT_SIZE))[:, :, ::-1].copy()
        pixels = torch.from_numpy(picture).to(self._device).permute(2, 0, 1)[None].float() / 255
        with torch.inference_mode():
            output = self._network(pixel_values=pixels)
        scores = output.logits[0].sigmoid().cpu().numpy()[:, 1:]
        centres = output.pred_boxes[0].cpu().numpy()

        labels = scores.argmax(1)
        best = scores.max(1)
        sure = best >= self._conf
        labels, best, centres = labels[sure], best[sure], centres[sure]
        half = centres[:, 2:] / 2
        boxes = np.concatenate([centres[:, :2] - half, centres[:, :2] + half], axis=1)
        boxes = np.clip(boxes, 0, 1) * [width, height, width, height]
        return [
            self.make_detection(tuple(int(v) for v in boxes[i]), float(best[i]),
                                self._classes[labels[i]])
            for i in drop_double_boxes(boxes, best, self._max_overlap)
        ]
