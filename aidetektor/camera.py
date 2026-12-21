"""One reader thread per camera: keeps only the newest decoded frame."""
from __future__ import annotations

import logging
import os
import threading
import time

import cv2

from .config import redact

LOG = logging.getLogger("camera")
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;5000000")


class CameraReader(threading.Thread):
    def __init__(self, cid: str, url: str):
        super().__init__(daemon=True, name=f"cam-{cid}")
        self.cid = cid
        self.url = url
        self.frame = None
        self.frame_time = 0.0
        self.size = (0, 0)
        self.connected = False
        self.error = ""
        self.frames_read = 0
        self.fps_in = 0.0
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def stop(self) -> None:
        self._stop.set()

    def latest(self):
        with self._lock:
            return self.frame, self.frame_time

    def run(self) -> None:
        backoff = 2
        while not self._stop.is_set():
            cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                self.connected = False
                self.error = "kan ikke åbne stream"
                LOG.warning("%s: cannot open %s – retry in %ss", self.cid, redact(self.url), backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 120)
                continue
            self.connected, self.error, backoff = True, "", 2
            LOG.info("%s: connected", self.cid)
            n, t0 = 0, time.time()
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    self.error = "stream stoppede"
                    LOG.warning("%s: read failed – reconnecting", self.cid)
                    break
                with self._lock:
                    self.frame, self.frame_time = frame, time.time()
                self.size = (frame.shape[1], frame.shape[0])
                self.frames_read += 1
                n += 1
                if time.time() - t0 >= 5:
                    self.fps_in, n, t0 = n / (time.time() - t0), 0, time.time()
            cap.release()
            self.connected = False
            self._stop.wait(2)

    def status(self) -> dict:
        return {"connected": self.connected, "error": self.error, "size": list(self.size),
                "fps_in": round(self.fps_in, 1),
                "frame_age_s": round(time.time() - self.frame_time, 1) if self.frame_time else None}
