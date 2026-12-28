"""Test videos built from real photos, so the real YOLO model has something real to find.

The photos are Ultralytics' own sample pictures (bus.jpg, zidane.jpg) from the ultralytics wheel on PyPI.
A person and the bus are cut out of bus.jpg and moved across a plain background. Each scene is 30 s at 10 fps,
960×540 H.264 with a key frame every 2 s, like the cameras' substreams.
"""
from __future__ import annotations

import glob
import os
import subprocess
import sys
import zipfile

import cv2
import numpy as np

W, H, FPS, SECONDS = 960, 540, 10, 30
PERSON_BOX = (222, 405, 345, 857)     # in bus.jpg (found by the model: person 0.90)
BUS_BOX = (28, 226, 798, 737)          # in bus.jpg (bus 0.94)


def photos(cache: str) -> dict[str, np.ndarray]:
    os.makedirs(cache, exist_ok=True)
    want = {"bus.jpg", "zidane.jpg"}
    if not all(os.path.exists(os.path.join(cache, f)) for f in want):
        subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--no-deps", "ultralytics", "-d", cache],
                       check=True)
        with zipfile.ZipFile(sorted(glob.glob(os.path.join(cache, "ultralytics-*.whl")))[-1]) as z:
            for f in want:
                with open(os.path.join(cache, f), "wb") as fh:
                    fh.write(z.read(f"ultralytics/assets/{f}"))
    return {f: cv2.imread(os.path.join(cache, f)) for f in want}


def background() -> np.ndarray:
    bg = np.zeros((H, W, 3), np.uint8)
    bg[:H // 2] = (200, 180, 150)                       # pale sky (BGR)
    bg[H // 2:] = (90, 100, 95)                         # grey-green ground
    cv2.line(bg, (0, H // 2), (W, H // 2), (60, 60, 60), 2)
    return bg


def _paste(img: np.ndarray, sprite: np.ndarray, x: int, y: int) -> None:
    h, w = sprite.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(W, x + w), min(H, y + h)
    if x1 > x0 and y1 > y0:
        img[y0:y1, x0:x1] = sprite[y0 - y:y1 - y, x0 - x:x1 - x]


def _crop(img, box, height=None, width=None):
    x0, y0, x1, y1 = box
    c = img[y0:y1, x0:x1]
    if height:
        c = cv2.resize(c, (round(c.shape[1] * height / c.shape[0]), height), interpolation=cv2.INTER_AREA)
    if width:
        c = cv2.resize(c, (width, round(c.shape[0] * width / c.shape[1])), interpolation=cv2.INTER_AREA)
    return c


def frames(name: str, ph: dict[str, np.ndarray]):
    bg = background()
    person = _crop(ph["bus.jpg"], PERSON_BOX, height=320)
    bus = _crop(ph["bus.jpg"], BUS_BOX, width=420)
    still = cv2.resize(ph["bus.jpg"], (round(810 * H / 1080), H))
    for i in range(FPS * SECONDS):
        t = i / FPS
        img = bg.copy()
        if name == "person":           # walks left to right over 12 s, then the scene is empty
            if t < 12:
                _paste(img, person, int(-80 + t * 85), H - 340)
        elif name == "person_left":    # walks back and forth in the left third only (for exclusion zones)
            _paste(img, person, int(20 + 120 * abs(((t / 4) % 2) - 1)), H - 340)
        elif name == "bus":            # drives right to left over 10 s
            if t < 10:
                _paste(img, bus, int(W - t * 110), H - bus.shape[0] - 20)
        elif name == "parked":         # the bus and the people in bus.jpg, standing still the whole time
            _paste(img, still, (W - still.shape[1]) // 2, 0)
        # "empty": background only
        yield img


def make(out_dir: str, name: str, cache: str) -> str:
    path = os.path.join(out_dir, f"{name}.mp4")
    if os.path.exists(path):
        return path
    ph = photos(cache)
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                          "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-g", str(2 * FPS),
                          "-pix_fmt", "yuv420p", path + ".tmp.mp4"], stdin=subprocess.PIPE)
    for f in frames(name, ph):
        p.stdin.write(cv2.cvtColor(f, cv2.COLOR_BGR2RGB).tobytes())
    p.stdin.close()
    if p.wait():
        raise RuntimeError("ffmpeg failed")
    os.replace(path + ".tmp.mp4", path)
    return path


SCENES = ("empty", "person", "person_left", "bus", "parked")
