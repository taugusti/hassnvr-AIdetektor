"""YOLO (Ultralytics export) on OpenVINO – GPU if available, else CPU."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

LOG = logging.getLogger("detector")

# COCO class id -> group used by the rest of the program
GROUPS: dict[int, str] = {
    0: "person",
    1: "vehicle", 2: "vehicle", 3: "vehicle", 5: "vehicle", 7: "vehicle",   # bicycle, car, motorcycle, bus, truck
    16: "animal", 17: "animal", 18: "animal", 19: "animal", 21: "animal",   # dog, horse, sheep, cow, bear
    15: "small_animal",                                                     # cat
}


@dataclass
class Det:
    cls: int
    name: str
    group: str
    score: float
    box: tuple[float, float, float, float]   # x1, y1, x2, y2 in source-frame pixels

    def as_dict(self) -> dict:
        return {"class": self.name, "group": self.group, "score": round(self.score, 3),
                "box": [round(v) for v in self.box]}


def letterbox(img: np.ndarray, size: int) -> tuple[np.ndarray, float, int, int]:
    h, w = img.shape[:2]
    r = min(size / h, size / w)
    nh, nw = round(h * r), round(w * r)
    out = np.full((size, size, 3), 114, np.uint8)
    top, left = (size - nh) // 2, (size - nw) // 2
    out[top:top + nh, left:left + nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    return out, r, left, top


def postprocess(out: np.ndarray, r: float, left: int, top: int, names: dict[int, str],
                min_score: float, iou: float = 0.45) -> list[Det]:
    """out: (84, N) = cx, cy, w, h, 80 class scores (Ultralytics YOLOv8/11 layout)."""
    pred = out.T                                   # (N, 84)
    scores = pred[:, 4:]
    cls = scores.argmax(1)
    conf = scores[np.arange(len(cls)), cls]
    keep = conf >= min_score
    if not keep.any():
        return []
    pred, cls, conf = pred[keep], cls[keep], conf[keep]
    cx, cy, w, h = pred[:, 0], pred[:, 1], pred[:, 2], pred[:, 3]
    x1 = (cx - w / 2 - left) / r
    y1 = (cy - h / 2 - top) / r
    bw, bh = w / r, h / r
    boxes = np.stack([x1, y1, bw, bh], 1)
    dets: list[Det] = []
    # class-aware NMS
    for c in np.unique(cls):
        idx = np.where(cls == c)[0]
        kept = cv2.dnn.NMSBoxes(boxes[idx].tolist(), conf[idx].tolist(), min_score, iou)
        for k in np.array(kept).reshape(-1):
            i = idx[k]
            x, y, bw_, bh_ = boxes[i]
            name = names.get(int(c), str(int(c)))
            dets.append(Det(int(c), name, GROUPS.get(int(c), "other"), float(conf[i]),
                            (float(x), float(y), float(x + bw_), float(y + bh_))))
    return dets


class Detector:
    def __init__(self, model_dir: str | Path, device: str = "GPU", imgsz: int = 640, hint: str = "LATENCY",
                 nreq: int = 4):
        import openvino as ov
        import yaml

        model_dir = Path(model_dir)
        xml = next(model_dir.glob("*.xml"))
        meta = yaml.safe_load((model_dir / "metadata.yaml").read_text(encoding="utf-8"))
        self.names = {int(k): v for k, v in meta["names"].items()}
        self.imgsz = imgsz
        core = ov.Core()
        self.available = core.available_devices
        if device not in self.available:
            LOG.warning("device %s not available (%s) – using CPU", device, self.available)
            device = "CPU"
        self.device = device
        self.device_name = core.get_property(device, "FULL_DEVICE_NAME")
        model = core.read_model(xml)
        # No automatic batching: on GPU it waits up to 1 s to fill a batch.
        props = {"PERFORMANCE_HINT": hint}
        if device.startswith("GPU"):
            props["ALLOW_AUTO_BATCHING"] = False
        self.compiled = core.compile_model(model, device, props)
        self.hint = hint
        self.nreq = max(1, nreq or int(self.compiled.get_property("OPTIMAL_NUMBER_OF_INFER_REQUESTS")))
        self.queue = ov.AsyncInferQueue(self.compiled, self.nreq)
        self.model_name = xml.stem
        self._lock = threading.Lock()
        self.stats_n = 0
        self.stats_ms = 0.0          # wall time per frame in batches (throughput view)
        LOG.info("model %s on %s (%s), hint %s, %d infer requests", self.model_name, device,
                 self.device_name, hint, self.nreq)

    def detect_many(self, frames: list[np.ndarray], min_score: float) -> list[list[Det]]:
        """Run all frames through the async queue; returns detections per frame."""
        if not frames:
            return []
        results: list[list[Det] | None] = [None] * len(frames)
        metas = []
        with self._lock:
            t0 = time.perf_counter()

            def done(req, i):
                r, left, top = metas[i]
                out = req.get_output_tensor(0).data[0]
                results[i] = postprocess(out, r, left, top, self.names, min_score)

            self.queue.set_callback(done)
            for i, f in enumerate(frames):
                lb, r, left, top = letterbox(f, self.imgsz)
                metas.append((r, left, top))
                blob = np.ascontiguousarray(lb[:, :, ::-1].transpose(2, 0, 1)[None], dtype=np.float32) / 255.0
                self.queue.start_async({0: blob}, i)
            self.queue.wait_all()
            dt = (time.perf_counter() - t0) * 1000 / len(frames)
            self.stats_n += len(frames)
            self.stats_ms = dt if self.stats_n == len(frames) else 0.9 * self.stats_ms + 0.1 * dt
        return [r or [] for r in results]

    def detect(self, frame: np.ndarray, min_score: float) -> list[Det]:
        return self.detect_many([frame], min_score)[0]


def draw(frame: np.ndarray, dets: list[Det], zones: list[list[list[float]]] | None = None) -> np.ndarray:
    img = frame.copy()
    h, w = img.shape[:2]
    colors = {"person": (60, 200, 60), "vehicle": (255, 160, 0), "animal": (0, 140, 255)}
    for z in zones or []:
        pts = np.array([[x * w, y * h] for x, y in z], np.int32)
        cv2.polylines(img, [pts], True, (0, 0, 255), 2, cv2.LINE_AA)
    for d in dets:
        c = colors.get(d.group, (200, 200, 200))
        x1, y1, x2, y2 = map(int, d.box)
        cv2.rectangle(img, (x1, y1), (x2, y2), c, 2, cv2.LINE_AA)
        label = f"{d.name} {d.score:.2f}"
        cv2.putText(img, label, (x1 + 2, max(12, y1 - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, c, 1, cv2.LINE_AA)
    return img
