"""Ties cameras, detector, tracker and MQTT together."""
from __future__ import annotations

import collections
import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .camera import CameraReader
from .config import Config, gval
from .detector import Det, Detector, draw
from .mqtt import Mqtt
from .tracker import Tracker

LOG = logging.getLogger("engine")
VERSION = "0.6.2"


def point_in_poly(x: float, y: float, poly: list[list[float]]) -> bool:
    return cv2.pointPolygonTest(np.array(poly, np.float32), (float(x), float(y)), False) >= 0


def merge_animals(main: list[Det], wild: list[Det]) -> list[Det]:
    """Main model's detections + the wildlife model's animals. Where both found the same animal,
    keep the higher score. A main-model 'person' that is really a wildlife-model animal is kept too
    (the person rules then decide); the event label is decided by each group's own track."""
    out = list(main)
    for w in wild:
        if w.group != "animal":
            continue
        same = [m for m in out if m.group == "animal" and _iou(m.box, w.box) > 0.5]
        if same:
            best = max(same, key=lambda m: m.score)
            if w.score > best.score:
                out[out.index(best)] = Det(w.cls, "animal (MD)", "animal", w.score, w.box)
        else:
            out.append(Det(w.cls, "animal (MD)", "animal", w.score, w.box))
    return out


def _enhance(img: np.ndarray) -> np.ndarray:
    """Stretch brightness and local contrast (dark IR night crops)."""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l = lab[:, :, 0]
    lo, hi = np.percentile(l, 1), np.percentile(l, 99.5)
    l = np.clip((l.astype(np.float32) - lo) * 255.0 / max(1.0, hi - lo), 0, 255).astype(np.uint8)
    lab[:, :, 0] = cv2.createCLAHE(2.5, (4, 4)).apply(l)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def track_pair(first: np.ndarray, last: np.ndarray, b0, b1, size: int = 480) -> np.ndarray:
    """Two enlarged crops side by side – where the object was first seen and where it is now – of the same
    window around both boxes, with the box drawn thin. Lets a reviewer see a small dark animal and that it moved."""
    h, w = last.shape[:2]
    x1, y1 = min(b0[0], b1[0]), min(b0[1], b1[1])
    x2, y2 = max(b0[2], b1[2]), max(b0[3], b1[3])
    side = max(x2 - x1, y2 - y1) * 1.6 + 40
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    side = min(side, w, h)
    ax = int(min(max(0, cx - side / 2), w - side)); ay = int(min(max(0, cy - side / 2), h - side))
    s = int(side)
    out = []
    for img, b, label in ((first, b0, "foerst"), (last, b1, "nu")):
        if img.shape[:2] != (h, w):
            img = cv2.resize(img, (w, h))
        crop = img[ay:ay + s, ax:ax + s].copy()
        f = size / max(1, s)
        crop = cv2.resize(crop, (size, size), interpolation=cv2.INTER_CUBIC if f > 1 else cv2.INTER_AREA)
        crop = _enhance(crop)
        cv2.rectangle(crop, (int((b[0] - ax) * f), int((b[1] - ay) * f)), (int((b[2] - ax) * f), int((b[3] - ay) * f)),
                      (0, 165, 255), 1)
        cv2.putText(crop, label, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
        out.append(crop)
    return np.hstack([out[0], np.full((size, 6, 3), 255, np.uint8), out[1]])


def filter_dets(cam: dict, w: int, h: int, dets: list[Det]) -> list[Det]:
    """Camera rules: classes, min_score, min/max area and exclude zones (box bottom-centre)."""
    persons = [d.box for d in dets if d.group == "person" and d.score >= float(gval(cam, "person", "min_score"))]
    out = []
    for d in dets:
        if d.group in ("animal", "small_animal") and any(_inside(d.box, p) > 0.5 for p in persons):
            continue          # an "animal" that is really (part of) a person, e.g. someone bending over
        if d.group not in cam["classes"] or d.score < float(gval(cam, d.group, "min_score")):
            continue
        x1, y1, x2, y2 = d.box
        area = (x2 - x1) * (y2 - y1) / (w * h)
        if area < float(gval(cam, d.group, "min_area")) or area > float(gval(cam, d.group, "max_area")):
            continue
        fx, fy = (x1 + x2) / 2 / w, y2 / h
        if any(point_in_poly(fx, fy, z) for z in cam["exclude_zones"]):
            continue
        out.append(d)
    return out


def track_update(tr: Tracker, cam: dict, dets: list[Det], w: int, h: int, now: float):
    fps = max(0.2, float(cam["fps"]))
    return tr.update(dets, min_hits=lambda g: int(gval(cam, g, "min_hits")), max_misses=max(2, int(fps * 3)),
                     move_rel=lambda g: float(gval(cam, g, "move_rel")),
                     require_movement=bool(cam["require_movement"]), now=now,
                     min_travel=lambda g: float(gval(cam, g, "min_travel")), frame_wh=(w, h),
                     leave_iou=lambda g: float(gval(cam, g, "leave_iou")))


def _inside(a, b) -> float:
    """Fraction of box a that lies inside box b."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    area = (a[2] - a[0]) * (a[3] - a[1])
    return ix * iy / area if area > 0 else 0.0


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


class Engine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.started = time.time()
        self.detector = Detector(cfg.resolve(cfg.data["model"]), cfg.data["device"], int(cfg.data["imgsz"]),
                                 cfg.data.get("perf_hint", "THROUGHPUT"), int(cfg.data.get("infer_requests", 4)))
        self.wildlife = None
        if cfg.data.get("wildlife_model"):
            try:
                wdev = cfg.data.get("wildlife_device", "CPU")
                self.wildlife = Detector(cfg.resolve(cfg.data["wildlife_model"]), wdev,
                                         int(cfg.data.get("wildlife_imgsz", 0)),
                                         "THROUGHPUT" if wdev.startswith("GPU") else "LATENCY",
                                         int(cfg.data.get("infer_requests", 4)) if wdev.startswith("GPU") else 2,
                                         int(cfg.data.get("wildlife_cpu_threads", 4)))
            except Exception:  # noqa: BLE001
                LOG.exception("wildlife model could not be loaded – running without it")
        self.readers: dict[str, CameraReader] = {}
        self.trackers: dict[str, Tracker] = {}
        self.next_due: dict[str, float] = {}
        self.last_dets: dict[str, list[Det]] = {}
        self.last_frame_used: dict[str, float] = {}
        self.wild_due: dict[str, float] = {}
        self.wild_dets: dict[str, tuple[float, list]] = {}
        self.events: collections.deque = collections.deque(maxlen=500)
        self.events_path = cfg.root / "events.jsonl"
        self._load_events()
        sec = cfg.secrets
        self.last_det: dict[tuple, float] = {}     # (camera, group) -> last time any filtered detection was seen
        self.last_event: dict[tuple, dict] = {}    # (camera, group) -> newest event (for MQTT attributes)
        self.mqtt = Mqtt(cfg.data["mqtt"], sec.get("mqtt_user", ""), sec.get("mqtt_password", ""))
        self.lock = threading.RLock()
        self.loops = 0
        self.rate: dict[str, float] = {}
        self._rate_t0 = time.time()
        self._rate_n = {"main": 0, "wild": 0}
        self._stop = threading.Event()

    # ---------- lifecycle ----------
    def start(self) -> None:
        self.mqtt.start()
        self.apply_cameras()
        threading.Thread(target=self._loop, daemon=True, name="engine").start()
        if self.wildlife:
            threading.Thread(target=self._wild_loop, daemon=True, name="wildlife").start()

    def stop(self) -> None:
        self._stop.set()
        for r in self.readers.values():
            r.stop()
        self.mqtt.stop()

    def apply_cameras(self) -> None:
        """(Re)start readers to match config; publish MQTT entities."""
        with self.lock:
            cams = self.cfg.data["cameras"]
            for cid in list(self.readers):
                url = self.cfg.rtsp_url(cid) if cid in cams else None
                if cid not in cams or not cams[cid]["enabled"] or self.readers[cid].url != url:
                    self.readers.pop(cid).stop()
            for cid, cam in cams.items():
                if cam["enabled"] and cid not in self.readers:
                    r = CameraReader(cid, self.cfg.rtsp_url(cid))
                    r.start()
                    self.readers[cid] = r
                    self.trackers[cid] = Tracker()
            self.mqtt.set_entities(
                {cid: cam.get("name", cid) for cid, cam in cams.items() if cam["enabled"]},
                {cid: [g for g in cam["classes"]] for cid, cam in cams.items()})

    # ---------- main loop ----------
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                LOG.exception("tick failed")
                time.sleep(1)
            time.sleep(0.02)

    def _tick(self) -> None:
        now = time.time()
        batch: list[tuple[str, np.ndarray]] = []
        with self.lock:
            for cid, r in self.readers.items():
                if now < self.next_due.get(cid, 0):
                    continue
                frame, ft = r.latest()
                if frame is None or ft == self.last_frame_used.get(cid) or now - ft > 5:
                    continue
                cam = self.cfg.camera(cid)
                self.next_due[cid] = now + 1.0 / max(0.2, float(cam["fps"]))
                self.last_frame_used[cid] = ft
                batch.append((cid, frame))
        if not batch:
            time.sleep(0.03)
            self._update_states(now)
            return
        min_score = min(float(gval(self.cfg.camera(c), g, "min_score"))
                        for c, _ in batch for g in self.cfg.camera(c)["classes"])
        results = self.detector.detect_many([f for _, f in batch], min(min_score, 0.2))
        self._count("main", len(batch))
        if self.wildlife:
            for i, (c, _) in enumerate(batch):
                wd = self.wild_dets.get(c)
                if wd and now - wd[0] <= 1.5 / max(0.1, float(self.cfg.camera(c).get("wildlife_fps", 1))):
                    results[i] = merge_animals(results[i], wd[1])
        self.loops += 1
        for (cid, frame), dets in zip(batch, results):
            self._process(cid, frame, dets, now)
        self._update_states(now)

    def _wild_loop(self) -> None:
        """Runs the (slower) wildlife model in its own thread so it never holds up the main model."""
        while not self._stop.is_set():
            try:
                now = time.time()
                batch = []
                with self.lock:
                    for cid, r in self.readers.items():
                        cam = self.cfg.camera(cid)
                        if not cam.get("wildlife") or now < self.wild_due.get(cid, 0):
                            continue
                        frame, ft = r.latest()
                        if frame is None or now - ft > 5:
                            continue
                        self.wild_due[cid] = now + 1.0 / max(0.1, float(cam.get("wildlife_fps", 1)))
                        batch.append((cid, frame))
                if not batch:
                    time.sleep(0.1)
                    continue
                ms = min(float(gval(self.cfg.camera(c), "animal", "min_score")) for c, _ in batch)
                res = self.wildlife.detect_many([f for _, f in batch], min(ms, 0.2))
                self._count("wild", len(batch))
                t = time.time()
                for (cid, _), dets in zip(batch, res):
                    self.wild_dets[cid] = (t, [d for d in dets if d.group == "animal"])
            except Exception:  # noqa: BLE001
                LOG.exception("wildlife loop failed")
                time.sleep(2)

    def _count(self, key: str, n: int) -> None:
        self._rate_n[key] += n
        dt = time.time() - self._rate_t0
        if dt >= 10:
            self.rate = {k: v / dt for k, v in self._rate_n.items()}
            self._rate_n = {k: 0 for k in self._rate_n}
            self._rate_t0 = time.time()

    def filter(self, cid: str, frame: np.ndarray, dets: list[Det]) -> list[Det]:
        return filter_dets(self.cfg.camera(cid), frame.shape[1], frame.shape[0], dets)

    def _process(self, cid: str, frame: np.ndarray, raw: list[Det], now: float) -> None:
        cam = self.cfg.camera(cid)
        dets = self.filter(cid, frame, raw)
        self.last_dets[cid] = dets
        tr = self.trackers.setdefault(cid, Tracker())
        for d in dets:
            self.last_det[(cid, d.group)] = now
        new = track_update(tr, cam, dets, frame.shape[1], frame.shape[0], now)
        for t in tr.tracks:
            if t.first_frame is None and t.created == now and t.group in ("animal", "small_animal"):
                t.first_frame = frame
        for t in new:
            # with quiet_seconds, a new track while the group is still on (someone already there) is no new event
            if float(gval(cam, t.group, "quiet_seconds")) > 0 and self.mqtt.state.get((cid, t.group)):
                continue
            self._event(cid, frame, dets, t, now)

    def _event(self, cid, frame, dets, track, now) -> None:
        cam = self.cfg.camera(cid)
        ev = {"id": f"{cid}-{int(now * 1000)}-{track.id}", "time": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
              "ts": now, "camera": cid, "camera_name": cam.get("name", cid), "group": track.group,
              "class": track.name, "score": round(track.best_score, 3), "track": track.id, "image": None}
        snap = self.cfg.data.get("snapshots", {})
        if snap.get("path"):
            try:
                d = Path(snap["path"]) / cid / datetime.fromtimestamp(now).strftime("%Y-%m-%d")
                d.mkdir(parents=True, exist_ok=True)
                p = d / f"{datetime.fromtimestamp(now).strftime('%H%M%S')}-{track.group}-{track.id}.jpg"
                cv2.imwrite(str(p), draw(frame, dets, cam["exclude_zones"]), [cv2.IMWRITE_JPEG_QUALITY, 85])
                ev["image"] = str(p)
            except OSError as exc:
                LOG.warning("snapshot failed: %s", exc)
        if ev["image"]:
            try:
                ev["image_rel"] = Path(ev["image"]).relative_to(Path(snap["path"])).as_posix()
            except ValueError:
                pass
            if track.first_frame is not None:
                try:
                    pair = track_pair(track.first_frame, frame, track.first_box, track.box)
                    pp = Path(ev["image"]).with_name(Path(ev["image"]).stem + "-spor.jpg")
                    cv2.imwrite(str(pp), pair, [cv2.IMWRITE_JPEG_QUALITY, 90])
                    ev["image_track_rel"] = Path(pp).relative_to(Path(snap["path"])).as_posix()
                except (OSError, ValueError, cv2.error) as exc:
                    LOG.warning("track image failed: %s", exc)
        ev["travel"] = round(track.travelled, 3)
        ev["seconds"] = round(now - track.created, 1)
        self.last_event[(cid, track.group)] = ev
        LOG.info("EVENT %s %s %s %.2f", cid, track.group, track.name, track.best_score)
        self.events.append(ev)
        try:
            with self.events_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _update_states(self, now: float) -> None:
        for cid, cam in self.cfg.data["cameras"].items():
            if not cam["enabled"] or cid not in self.trackers:
                continue
            active = self.trackers[cid].active_groups(lambda g: float(gval(cam, g, "hold_seconds")),
                                                      bool(cam["require_movement"]), now)
            for g in cam["classes"]:
                tracks = active.get(g, [])
                on = bool(tracks)
                quiet = float(gval(cam, g, "quiet_seconds"))
                was_on = bool(self.mqtt.state.get((cid, g)))
                if not on and was_on and quiet > 0 and now - self.last_det.get((cid, g), 0) <= quiet:
                    on = True          # still something of this kind in the picture within quiet_seconds
                attrs = None
                if on or was_on:
                    ev = self.last_event.get((cid, g)) or {}
                    attrs = {"objects": [t.name for t in tracks], "score": max((t.best_score for t in tracks), default=0),
                             "count": len(tracks), "event_id": ev.get("id"), "event_ts": ev.get("ts"),
                             "event_class": ev.get("class"), "event_score": ev.get("score"),
                             "image": ev.get("image_rel"), "image_track": ev.get("image_track_rel"),
                             "travel": ev.get("travel"), "seconds": ev.get("seconds")} if on else None
                self.mqtt.set_state(cid, g, on, attrs)

    def _load_events(self) -> None:
        try:
            lines = self.events_path.read_text(encoding="utf-8").splitlines()[-500:]
            for ln in lines:
                self.events.append(json.loads(ln))
        except (OSError, ValueError):
            pass

    # ---------- helpers for MCP ----------
    def frame(self, cid: str):
        r = self.readers.get(cid)
        return r.latest()[0] if r else None

    def status(self) -> dict:
        cams = {}
        for cid, cam in self.cfg.data["cameras"].items():
            r = self.readers.get(cid)
            tr = self.trackers.get(cid)
            cams[cid] = {"name": cam.get("name", cid), "enabled": cam["enabled"], "classes": cam["classes"],
                         **(r.status() if r else {"connected": False}),
                         "tracks": [t.as_dict() for t in tr.tracks] if tr else [],
                         "active": {g: self.mqtt.state.get((cid, g), False) for g in cam["classes"]}}
        return {"version": VERSION, "uptime_s": round(time.time() - self.started),
                "model": self.detector.model_name, "device": self.detector.device,
                "wildlife_model": self.wildlife.model_name if self.wildlife else None,
                "wildlife_device": self.wildlife.device if self.wildlife else None,
                "wildlife_ms_per_frame": round(self.wildlife.stats_ms, 1) if self.wildlife else None,
                "main_fps": round(self.rate.get("main", 0), 1), "wildlife_fps": round(self.rate.get("wild", 0), 1),
                "device_name": self.detector.device_name, "available_devices": self.detector.available,
                "infer_ms_per_frame": round(self.detector.stats_ms, 1), "frames_inferred": self.detector.stats_n,
                "mqtt": {"connected": self.mqtt.connected, "error": self.mqtt.error},
                "events_total": len(self.events), "cameras": cams}
