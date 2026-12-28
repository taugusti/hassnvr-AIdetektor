"""Configuration: config.yaml (settings, editable via MCP) + secrets.json (passwords, never returned)."""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from urllib.parse import quote

import yaml

SUB_PATHS = {
    "milesight": "/sub",
    "hikvision": "/Streaming/Channels/102",
    "reolink": "/h264Preview_01_sub",
}

CAMERA_DEFAULTS = {
    "enabled": True,
    "type": "milesight",
    "rtsp_port": 554,
    "url": "",                     # explicit RTSP URL without credentials (overrides host/type)
    "username": "",                # empty -> defaults.username
    "classes": ["person", "animal"],
    "fps": 3,
    "min_score": 0.45,             # per-detection score before tracking
    "min_hits": 3,                 # frames an object must be seen in
    "move_rel": 0.35,              # movement needed, relative to the object's size
    "require_movement": True,
    "hold_seconds": 15,            # event stays on this long after last movement
    "min_area": 0.0015,            # min box area as fraction of the frame
    "max_area": 1.0,               # max box area as fraction of the frame (e.g. drops/webs close to the lens)
    "quiet_seconds": 0,            # >0: stay on until nothing of the group has been seen this long (one event per visit)
    "leave_iou": 1.01,             # object must overlap its start/parked spot less than this (1.01 = off)
    "min_travel": 0.05,            # object must cross this fraction of the frame before an event (0 = off)
    "exclude_zones": [],           # polygons in 0..1 coordinates; box bottom-centre inside = ignored
    # per-group overrides of min_score / min_hits / move_rel / hold_seconds / min_area / max_area / min_travel,
    # e.g. {"animal": {"min_score": 0.3, "move_rel": 0.2, "hold_seconds": 60}}
    "groups": {},
    "wildlife": False,             # also run the wildlife model (MegaDetector) and use its animal detections
    "wildlife_fps": 1,             # how often the (heavier) wildlife model runs on this camera
}

GROUP_KEYS = ("min_score", "min_hits", "move_rel", "hold_seconds", "min_area", "max_area", "min_travel", "leave_iou", "quiet_seconds")


def gval(cam: dict, group: str, key: str):
    """Camera setting for one group: the group override if set, else the camera value."""
    return (cam.get("groups") or {}).get(group, {}).get(key, cam[key])

DEFAULTS = {
    "model": "models/yolo11s_openvino_model",
    "device": "GPU",
    "imgsz": 640,
    "wildlife_model": "",          # e.g. models/mdv6_yolov9c_openvino_model ("" = off)
    "wildlife_imgsz": 0,           # 0 = the size the model was exported with
    "wildlife_device": "CPU",      # CPU keeps the GPU free for the main model
    "wildlife_cpu_threads": 4,
    "perf_hint": "THROUGHPUT",    # THROUGHPUT (GPU, no auto-batching) or LATENCY
    "infer_requests": 4,
    "mcp": {"host": "0.0.0.0", "port": 8765},
    "auto_update": {"enabled": False, "time": "04:30", "branch": "main"},
    "mqtt": {"host": "10.99.98.216", "port": 1883, "prefix": "hassnvr_aidetektor", "discovery": "homeassistant"},
    "snapshots": {"path": "D:/nvr/aidetektor", "keep_days": 30},
    "defaults": {"username": "admin"},
    "cameras": {},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class Config:
    def __init__(self, root: Path):
        self.root = root
        self.path = root / "config.yaml"
        self.secrets_path = root / "secrets.json"
        self.lock = threading.RLock()
        self.data: dict = {}
        self.secrets: dict = {}
        self.load()

    def load(self) -> None:
        with self.lock:
            raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
            self.data = _merge(DEFAULTS, raw or {})
            for cid, cam in list(self.data["cameras"].items()):
                self.data["cameras"][cid] = _merge(CAMERA_DEFAULTS, cam or {})
            self.secrets = json.loads(self.secrets_path.read_text(encoding="utf-8-sig")) \
                if self.secrets_path.exists() else {}

    def save(self) -> None:
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(yaml.safe_dump(self.data, allow_unicode=True, sort_keys=False), encoding="utf-8")
            os.replace(tmp, self.path)

    def camera(self, cid: str) -> dict:
        return self.data["cameras"][cid]

    def rtsp_url(self, cid: str) -> str:
        cam = self.camera(cid)
        user = cam.get("username") or self.data["defaults"].get("username", "")
        pw = self.secrets.get("camera_passwords", {}).get(cid) or self.secrets.get("camera_password", "")
        base = cam.get("url") or f"rtsp://{cam['host']}:{cam.get('rtsp_port', 554)}{SUB_PATHS[cam['type']]}"
        if user and "://" in base and "@" not in base:
            scheme, rest = base.split("://", 1)
            cred = quote(user, safe="") + (":" + quote(pw, safe="") if pw else "")
            base = f"{scheme}://{cred}@{rest}"
        return base

    def resolve(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else self.root / p


def redact(url: str) -> str:
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        return f"{scheme}://***@{rest.split('@', 1)[1]}"
    return url
