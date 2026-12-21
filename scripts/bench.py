"""Mål inferenstid: python scripts/bench.py [--device GPU] [--model models/yolo11s_openvino_model] [--n 200]"""
import argparse
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aidetektor.detector import Detector  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--device", default="GPU")
ap.add_argument("--model", default="models/yolo11s_openvino_model")
ap.add_argument("--imgsz", type=int, default=640)
ap.add_argument("--n", type=int, default=200)
ap.add_argument("--batch", type=int, default=8)
ap.add_argument("--hint", default="LATENCY")
ap.add_argument("--nreq", type=int, default=4)
a = ap.parse_args()
root = Path(__file__).resolve().parent.parent
det = Detector(root / a.model, a.device, a.imgsz, a.hint, a.nreq)
rng = np.random.default_rng(0)
frames = [rng.integers(0, 255, (480, 640, 3), np.uint8) for _ in range(a.batch)]
det.detect(frames[0], 0.25)                       # warm-up / compile
t = time.perf_counter()
det.detect(frames[0], 0.25)
single = (time.perf_counter() - t) * 1000
done, t = 0, time.perf_counter()
while done < a.n:
    det.detect_many(frames, 0.25)
    done += len(frames)
dt = time.perf_counter() - t
print(f"RESULT model={det.model_name} device={det.device} ({det.device_name}) hint={det.hint} requests={det.nreq} "
      f"single={single:.1f}ms throughput={done / dt:.1f} fps ({dt * 1000 / done:.1f} ms/frame)")
