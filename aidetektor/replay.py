"""Run recorded hassnvr segments through the same chain as live detection (main model, wildlife model,
camera filters, tracker) and report what would have triggered.

python -m aidetektor.replay --camera nordost --start 2026-12-24T04:58 --end 2026-12-24T05:03
Segments are read from <storage>/<nvr_id>/<UTC date>/<HH-MM-SS>.mp4 (hassnvr's layout, UTC names).
Results: <snapshots>/replay/<tag>/summary.json + annotated jpgs (event_image("replay:<tag>/<file>")).
"""
from __future__ import annotations

import argparse
import calendar
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2

from .config import Config, gval
from .detector import Detector, draw
from .engine import filter_dets, merge_animals, track_pair, track_update
from .tracker import Tracker


def segments(storage: Path, nvr_id: str, start: float, end: float) -> list[tuple[float, Path]]:
    out = []
    d0 = datetime.fromtimestamp(start - 120, timezone.utc).date()
    d1 = datetime.fromtimestamp(end, timezone.utc).date()
    d = d0
    while d <= d1:
        folder = storage / nvr_id / d.isoformat()
        if folder.is_dir():
            for f in folder.glob("*.mp4"):
                try:
                    t = calendar.timegm(time.strptime(f"{d.isoformat()} {f.stem}", "%Y-%m-%d %H-%M-%S"))
                except ValueError:
                    continue
                if start - 120 <= t <= end:
                    out.append((float(t), f))
        d += timedelta(days=1)
    return sorted(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--camera", required=True)
    ap.add_argument("--nvr-id", default="", help="hassnvr's camera id (default = --camera)")
    ap.add_argument("--start", required=True, help="local time, e.g. 2026-12-24T04:58")
    ap.add_argument("--end", required=True)
    ap.add_argument("--storage", default="D:/nvr")
    ap.add_argument("--width", type=int, default=640, help="scale frames to this width (live uses the substream)")
    ap.add_argument("--device", default="GPU")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    cfg = Config(Path(args.root))
    cam = cfg.camera(args.camera)
    start = datetime.fromisoformat(args.start).timestamp()
    end = datetime.fromisoformat(args.end).timestamp()
    tag = args.tag or f"{args.camera}-{datetime.fromtimestamp(start):%Y%m%d-%H%M}"
    out = Path(cfg.data["snapshots"]["path"]) / "replay" / tag
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*.jpg"):
        f.unlink()

    main_det = Detector(cfg.resolve(cfg.data["model"]), args.device, int(cfg.data["imgsz"]), "LATENCY", 1)
    wild = None
    if cam.get("wildlife") and cfg.data.get("wildlife_model"):
        wild = Detector(cfg.resolve(cfg.data["wildlife_model"]), args.device,
                        int(cfg.data.get("wildlife_imgsz", 0)), "LATENCY", 1)
    min_main = min(0.2, min(float(gval(cam, g, "min_score")) for g in cam["classes"]))
    min_wild = min(0.2, float(gval(cam, "animal", "min_score")))
    step = 1.0 / max(0.2, float(cam["fps"]))
    wstep = 1.0 / max(0.1, float(cam.get("wildlife_fps", 1)))

    segs = segments(Path(args.storage), args.nvr_id or args.camera, start, end)
    print(f"{len(segs)} segmenter for {args.camera} {args.start} – {args.end}", flush=True)
    tr = Tracker()
    events, dets_log = [], []
    next_t, next_w, wild_last = 0.0, 0.0, (-1e9, [])
    n_main = n_wild = 0
    last_saved = -1e9
    t0 = time.time()
    for seg_t, path in segs:
        cap = cv2.VideoCapture(str(path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        i = 0
        while True:
            ok = cap.grab()
            if not ok:
                break
            t = seg_t + i / fps
            i += 1
            if t < start or t > end or t < next_t:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                continue
            if args.width and frame.shape[1] > args.width:
                frame = cv2.resize(frame, (args.width, round(frame.shape[0] * args.width / frame.shape[1])),
                                   interpolation=cv2.INTER_AREA)
            h, w = frame.shape[:2]
            next_t = t + step
            raw = main_det.detect(frame, min_main)
            n_main += 1
            if wild and t >= next_w:
                next_w = t + wstep
                wild_last = (t, [d for d in wild.detect(frame, min_wild) if d.group == "animal"])
                n_wild += 1
            if wild and t - wild_last[0] <= 1.5 * wstep:
                raw = merge_animals(raw, wild_last[1])
            dets = filter_dets(cam, w, h, raw)
            new = track_update(tr, cam, dets, w, h, t)
            for trk in tr.tracks:
                if trk.first_frame is None and trk.created == t and trk.group in ("animal", "small_animal"):
                    trk.first_frame = frame
            stamp = datetime.fromtimestamp(t).strftime("%H%M%S")
            for d in dets:
                if d.group == "animal":
                    trk = next((x for x in tr.tracks if x.box == d.box), None)
                    dets_log.append({"time": datetime.fromtimestamp(t).isoformat(timespec="seconds"),
                                     **d.as_dict(), "track": trk.id if trk else None,
                                     "hits": trk.hits if trk else None,
                                     "travel": round(trk.travelled, 3) if trk else None})
            if any(d.group == "animal" for d in dets) and t - last_saved >= 2:
                last_saved = t
                cv2.imwrite(str(out / f"{stamp}-det.jpg"), draw(frame, dets, cam["exclude_zones"]))
            for trk in new:
                name = f"{stamp}-EVENT-{trk.group}-{trk.id}.jpg"
                cv2.imwrite(str(out / name), draw(frame, dets, cam["exclude_zones"]))
                if trk.first_frame is not None:
                    cv2.imwrite(str(out / name.replace(".jpg", "-spor.jpg")),
                                track_pair(trk.first_frame, frame, trk.first_box, trk.box))
                events.append({"time": datetime.fromtimestamp(t).isoformat(timespec="seconds"), "group": trk.group,
                               "class": trk.name, "score": round(trk.best_score, 3), "track": trk.id,
                               "travel": round(trk.travelled, 3), "box": [round(v) for v in trk.box],
                               "first_box": [round(v) for v in trk.first_box],
                               "ref_box": [round(v) for v in trk.ref_box] if trk.ref_box else None,
                               "hits": trk.hits, "image": f"replay:{tag}/{name}"})
                print("HÆNDELSE", json.dumps(events[-1], ensure_ascii=False), flush=True)
        cap.release()
    tracks = {}
    for x in dets_log:
        k = x["track"]
        s = tracks.setdefault(k, {"track": k, "first": x["time"], "last": x["time"], "n": 0, "max_score": 0,
                                  "max_travel": 0, "box_first": x["box"]})
        s["last"], s["n"] = x["time"], s["n"] + 1
        s["max_score"] = max(s["max_score"], x["score"])
        s["max_travel"] = max(s["max_travel"], x["travel"] or 0)
        s["box_last"] = x["box"]
    summary = {"camera": args.camera, "start": args.start, "end": args.end, "segments": len(segs),
               "frames_main": n_main, "frames_wild": n_wild, "seconds": round(time.time() - t0, 1),
               "events": events, "animal_tracks": list(tracks.values()),
               "images": sorted(f"replay:{tag}/{f.name}" for f in out.glob("*.jpg"))}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "images"}, ensure_ascii=False, indent=1))
    print("billeder:", ", ".join(summary["images"][:60]))


if __name__ == "__main__":
    main()
