"""Optional COCO object detector for the clip extractor (YOLOX-S ONNX through OpenCV DNN).

Used only where classic signals cannot answer the question: *what* is in the frame (vehicles,
people count, animals …). It runs on a sparse time grid (every 2 s) of the 720p proxy and is
cached per media, so it costs a few minutes once per source video. Without the model file the
extractor still works; object tags are simply absent (``scripts/fetch_models.sh`` downloads it).
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np

from app.core.config import get_settings

COCO = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat", "traffic light",
    "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow",
    "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
    "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove", "skateboard", "surfboard",
    "tennis racket", "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch",
    "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard", "cell phone",
    "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors", "teddy bear",
    "hair drier", "toothbrush",
]
VEHICLES = {"bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat"}
ANIMALS = {"bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe"}
INPUT = 640
CONF = 0.35
NMS = 0.45


def model_path() -> Path:
    s = get_settings()
    return Path(s.object_model) if s.object_model else s.storage_dir / "models" / "yolox_s.onnx"


class ObjectDetector:
    def __init__(self, path: Path):
        import cv2

        self.cv2 = cv2
        self.net = cv2.dnn.readNet(str(path))
        with open(path, "rb") as fh:
            self.tag = "yolox-" + hashlib.sha1(fh.read(1 << 20)).hexdigest()[:8]
        strides = [8, 16, 32]
        grids, exp = [], []
        for st in strides:
            n = INPUT // st
            yv, xv = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
            grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
            exp.append(np.full((n * n, 1), st))
        self.grids = np.concatenate(grids).astype(np.float32)
        self.strides = np.concatenate(exp).astype(np.float32)

    def detect(self, bgr: np.ndarray) -> list[list]:
        """Return ``[[label, conf, cx, cy, w, h], …]`` with boxes normalized to the frame."""
        cv2 = self.cv2
        h, w = bgr.shape[:2]
        r = min(INPUT / h, INPUT / w)
        nh, nw = int(round(h * r)), int(round(w * r))
        canvas = np.full((INPUT, INPUT, 3), 114, dtype=np.uint8)
        canvas[:nh, :nw] = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        blob = canvas.transpose(2, 0, 1)[None].astype(np.float32)  # YOLOX: BGR, 0–255, no normalization
        self.net.setInput(blob)
        out = self.net.forward()[0]
        xy = (out[:, :2] + self.grids) * self.strides
        wh = np.exp(np.clip(out[:, 2:4], -10, 10)) * self.strides
        scores = out[:, 4:5] * out[:, 5:]
        cls = scores.argmax(1)
        conf = scores[np.arange(len(cls)), cls]
        keep = conf >= CONF
        if not keep.any():
            return []
        xy, wh, cls, conf = xy[keep] / r, wh[keep] / r, cls[keep], conf[keep]
        boxes = [[float(x - bw / 2), float(y - bh / 2), float(bw), float(bh)] for (x, y), (bw, bh) in zip(xy, wh)]
        idx = cv2.dnn.NMSBoxesBatched(boxes, conf.tolist(), cls.tolist(), CONF, NMS)
        dets = []
        for i in np.ravel(idx) if len(idx) else []:
            x, y, bw, bh = boxes[int(i)]
            cx, cy = (x + bw / 2) / w, (y + bh / 2) / h
            dets.append([COCO[int(cls[i])], round(float(conf[i]), 3), round(cx, 4), round(cy, 4),
                         round(min(1.0, bw / w), 4), round(min(1.0, bh / h), 4)])
        return dets


_detector: ObjectDetector | None = None


def get_detector() -> ObjectDetector | None:
    """The shared detector, or None when the model file is not installed / cannot be loaded."""
    global _detector
    if _detector is not None:
        return _detector
    p = model_path()
    if not p.exists():
        return None
    try:
        _detector = ObjectDetector(p)
    except Exception:  # noqa: BLE001 – a broken model must never break extraction
        return None
    return _detector
