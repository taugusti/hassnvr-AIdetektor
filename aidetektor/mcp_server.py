"""MCP server (streamable HTTP, bearer token) to inspect and control the detector."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from collections import deque

import cv2
import uvicorn
from mcp.server.fastmcp import FastMCP, Image
from mcp.server.transport_security import TransportSecuritySettings

from .config import CAMERA_DEFAULTS
from .detector import draw
from .engine import Engine

LOG = logging.getLogger("mcp")
LOG_BUFFER: deque = deque(maxlen=2000)


class BufferHandler(logging.Handler):
    def emit(self, record):
        LOG_BUFFER.append(self.format(record))


EDITABLE = {"enabled": bool, "name": str, "classes": list, "fps": float, "min_score": float, "min_hits": int,
            "move_rel": float, "require_movement": bool, "hold_seconds": float, "min_area": float,
            "max_area": float, "min_travel": float, "leave_iou": float, "quiet_seconds": float, "exclude_zones": list, "groups": dict, "wildlife": bool, "wildlife_fps": float, "type": str, "host": str, "url": str, "username": str, "rtsp_port": int}
GROUPS = {"person", "vehicle", "animal", "small_animal"}


def _jpeg(img, width: int) -> Image:
    if width and img.shape[1] > width:
        img = cv2.resize(img, (width, int(img.shape[0] * width / img.shape[1])), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return Image(data=buf.tobytes(), format="jpeg")


def _download(url: str, dst) -> None:
    import urllib.request
    dst.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=60) as r:
        data = r.read()
    dst.write_bytes(data)


def _run_job(root, name: str, script, args: list[str]) -> dict:
    """Run a PowerShell script as a one-off SYSTEM scheduled task (so it survives this process being stopped)."""
    import subprocess
    jobs = root / "jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    log = jobs / f"{name}.log"
    runner = jobs / f"run-{name}.ps1"
    def tok(a: str) -> str:
        if re.fullmatch(r"-[A-Za-z][A-Za-z0-9]*", a):      # parameter name: must not be quoted
            return a
        return "'" + a.replace("'", "''") + "'"
    argline = " ".join(tok(a) for a in args)
    lg = str(log).replace("'", "''")
    runner.write_text(
        "$ProgressPreference = 'SilentlyContinue'\r\n"
        f"$log = '{lg}'\r\n"
        "\"=== start $(Get-Date -Format s) ===\" | Out-File -FilePath $log -Encoding utf8\r\n"
        "$code = 0\r\n"
        "try {\r\n"
        f"  & '{script}' {argline} *>&1 | ForEach-Object {{ \"$_\" }} | Out-File -FilePath $log -Append -Encoding utf8\r\n"
        "  $code = $LASTEXITCODE\r\n"
        "} catch { \"FEJL: $($_ | Out-String)\" | Out-File -FilePath $log -Append -Encoding utf8; $code = 1 }\r\n"
        "\"=== slut $(Get-Date -Format s) (exit $code) ===\" | Out-File -FilePath $log -Append -Encoding utf8\r\n",
        encoding="utf-8-sig")
    task = f"hassnvr-aidetektor-job-{name}"
    cmd = f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{runner}"'
    c = subprocess.run(["schtasks", "/Create", "/TN", task, "/TR", cmd, "/SC", "ONCE", "/ST", "00:00",
                        "/RU", "SYSTEM", "/RL", "HIGHEST", "/F"], capture_output=True, text=True)
    if c.returncode != 0:
        return {"ok": False, "error": (c.stderr or c.stdout).strip()}
    r = subprocess.run(["schtasks", "/Run", "/TN", task], capture_output=True, text=True)
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or r.stdout).strip()}
    return {"ok": True, "job": name, "log": str(log), "note": "kører i baggrunden – se job_status"}


def _task_state(task: str) -> str:
    import subprocess
    r = subprocess.run(["schtasks", "/Query", "/TN", task, "/FO", "LIST"], capture_output=True, text=True)
    if r.returncode != 0:
        return "ukendt"
    for line in r.stdout.splitlines():
        if line.strip().lower().startswith("status"):
            return line.split(":", 1)[1].strip()
    return "ukendt"


def build(engine: Engine) -> FastMCP:
    cfg = engine.cfg
    mcp = FastMCP(
        "hassnvr-aidetektor",
        instructions=("Lokal AI-detektor (YOLO/OpenVINO) for hassnvr-kameraerne på Thomas' NUC. "
                      "Hændelser sendes til Home Assistant som binary_sensor.hassnvr_aidetektor_<kamera>_<gruppe>. "
                      "Grupper: person, vehicle, animal, small_animal. Brug status først."),
        stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @mcp.tool()
    async def status() -> dict:
        """Overall status: model, device, inference time, MQTT, per-camera stream state, tracks and active events."""
        return engine.status()

    @mcp.tool()
    async def get_config() -> dict:
        """Current configuration (without passwords)."""
        with cfg.lock:
            return {k: v for k, v in cfg.data.items()}

    @mcp.tool()
    async def set_camera(camera_id: str, settings: dict) -> dict:
        """Create or change a camera. Keys: enabled, name, type (milesight/hikvision/reolink), host, url, username,
        rtsp_port, classes (list of person/vehicle/animal/small_animal), fps, min_score, min_hits, move_rel,
        require_movement, hold_seconds, min_area, max_area (largest box, fraction of frame),
        min_travel (fraction of the frame an object must cross before an event; default 0.05),
        leave_iou (object must overlap its start spot - or the parked spot it was found on - less than this;
        1.01 = off, e.g. 0.3 for cars), quiet_seconds (stay on until nothing of the group has been seen for this long,
        and no new events meanwhile; 0 = off), exclude_zones (list of polygons, each a list of [x,y] in 0..1;
        an object whose bottom-centre is inside is ignored), wildlife (true = also run MegaDetector for animals), wildlife_fps (default 1), groups (per-group overrides of min_score, min_hits,
        move_rel, hold_seconds, min_area, max_area, min_travel, leave_iou, e.g. {"animal": {"min_score": 0.3, "hold_seconds": 60}}).
        Saved to config.yaml and applied at once."""
        bad = [k for k in settings if k not in EDITABLE]
        if bad:
            return {"ok": False, "error": f"ukendte felter: {bad}"}
        if "groups" in settings:
            from .config import GROUP_KEYS
            g = settings["groups"]
            if not isinstance(g, dict) or not set(g) <= GROUPS or any(
                    not isinstance(v, dict) or not set(v) <= set(GROUP_KEYS) for v in g.values()):
                return {"ok": False, "error": f"groups: grupper blandt {sorted(GROUPS)}, felter blandt {GROUP_KEYS}"}
        if "classes" in settings and not set(settings["classes"]) <= GROUPS:
            return {"ok": False, "error": f"classes skal være blandt {sorted(GROUPS)}"}
        with cfg.lock:
            cams = cfg.data["cameras"]
            cam = cams.get(camera_id) or dict(CAMERA_DEFAULTS)
            for k, v in settings.items():
                cam[k] = EDITABLE[k](v) if EDITABLE[k] in (bool, int, float, str) else v
            if not (cam.get("host") or cam.get("url")):
                return {"ok": False, "error": "host eller url mangler"}
            cams[camera_id] = cam
            cfg.save()
        await asyncio.to_thread(engine.apply_cameras)
        return {"ok": True, "camera": cam}

    @mcp.tool()
    async def remove_camera(camera_id: str) -> dict:
        """Remove a camera from the detector (its MQTT entities are removed too)."""
        with cfg.lock:
            if camera_id not in cfg.data["cameras"]:
                return {"ok": False, "error": "findes ikke"}
            del cfg.data["cameras"][camera_id]
            cfg.save()
        await asyncio.to_thread(engine.apply_cameras)
        return {"ok": True}

    @mcp.tool()
    async def recent_events(camera_id: str = "", limit: int = 20) -> list[dict]:
        """Newest detector events (newest first), optionally for one camera."""
        evs = [e for e in reversed(engine.events) if not camera_id or e["camera"] == camera_id]
        return evs[:max(1, min(limit, 200))]

    @mcp.tool(structured_output=False)
    async def event_image(event_id: str, width: int = 960) -> Image | str:
        """The saved, annotated image for an event. Replay images: event_id = "replay:<tag>/<file>.jpg"."""
        if event_id.startswith("replay:"):
            base = os.path.realpath(os.path.join(cfg.data.get("snapshots", {}).get("path", ""), "replay"))
            p = os.path.realpath(os.path.join(base, event_id[7:]))
            if not p.startswith(base + os.sep) or not p.lower().endswith(".jpg") or not os.path.exists(p):
                return "intet replay-billede med det navn"
            return _jpeg(cv2.imread(p), width)
        ev = next((e for e in engine.events if e["id"] == event_id), None)
        if not ev or not ev.get("image") or not os.path.exists(ev["image"]):
            return "intet billede for den hændelse"
        img = cv2.imread(ev["image"])
        return _jpeg(img, width)

    @mcp.tool(structured_output=False)
    async def snapshot(camera_id: str, annotate: bool = True, width: int = 960) -> Image | str:
        """Newest frame from a camera, with the detector's current (filtered) boxes and exclude zones drawn."""
        frame = engine.frame(camera_id)
        if frame is None:
            return "intet billede (kamera ikke forbundet?)"
        if annotate:
            frame = draw(frame, engine.last_dets.get(camera_id, []), cfg.camera(camera_id)["exclude_zones"])
        return _jpeg(frame, width)

    @mcp.tool(structured_output=False)
    async def detect_now(camera_id: str, min_score: float = 0.2, width: int = 960) -> list:
        """Run the model on the newest frame right now, unfiltered (all classes >= min_score).
        Returns the detections and an annotated image. Useful for tuning thresholds and zones."""
        frame = engine.frame(camera_id)
        if frame is None:
            return ["intet billede (kamera ikke forbundet?)"]
        dets = await asyncio.to_thread(engine.detector.detect, frame, min_score)
        kept = {id(d) for d in engine.filter(camera_id, frame, dets)}
        listing = [{**d.as_dict(), "passes_filter": id(d) in kept} for d in dets]
        return [{"frame_size": [frame.shape[1], frame.shape[0]], "detections": listing},
                _jpeg(draw(frame, dets, cfg.camera(camera_id)["exclude_zones"]), width)]

    @mcp.tool(structured_output=False)
    async def detect_image(image_base64: str, model: str = "main", min_score: float = 0.1,
                           resize_width: int = 0, width: int = 960) -> list:
        """Run a model on an uploaded JPEG/PNG (base64) instead of a camera frame – for testing on saved pictures.
        model: "main" (YOLO) or "wildlife" (MegaDetector, if loaded). resize_width: scale the picture to this width
        first (e.g. 1280 to match a camera's substream); 0 = as is."""
        import base64
        import numpy as np
        buf = np.frombuffer(base64.b64decode(image_base64), np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if img is None:
            return ["kunne ikke læse billedet"]
        if resize_width and img.shape[1] != resize_width:
            img = cv2.resize(img, (resize_width, int(img.shape[0] * resize_width / img.shape[1])),
                             interpolation=cv2.INTER_AREA)
        det = engine.wildlife if model == "wildlife" else engine.detector
        if det is None:
            return ["wildlife-modellen er ikke indlæst (set_global wildlife_model + restart)"]
        dets = await asyncio.to_thread(det.detect, img, min_score)
        dets.sort(key=lambda d: -d.score)
        return [{"model": det.model_name, "imgsz": det.imgsz, "frame_size": [img.shape[1], img.shape[0]],
                 "detections": [d.as_dict() for d in dets[:30]]}, _jpeg(draw(img, dets), width)]

    @mcp.tool()
    async def set_global(model: str = "", device: str = "", imgsz: int = 0, wildlife_model: str | None = None,
                         wildlife_imgsz: int | None = None, wildlife_device: str | None = None,
                         wildlife_cpu_threads: int | None = None) -> dict:
        """Change model folder (e.g. models/yolo11n_openvino_model), device (GPU/CPU/AUTO), input size, or the
        wildlife model (MegaDetector folder, "" = off), its input size (0 = as exported), its device (CPU/GPU)
        and CPU threads.
        Takes effect after restart (use the restart tool)."""
        with cfg.lock:
            if wildlife_model is not None:
                cfg.data["wildlife_model"] = wildlife_model
            if wildlife_imgsz is not None:
                cfg.data["wildlife_imgsz"] = wildlife_imgsz
            if wildlife_device:
                cfg.data["wildlife_device"] = wildlife_device
            if wildlife_cpu_threads is not None:
                cfg.data["wildlife_cpu_threads"] = wildlife_cpu_threads
            if model:
                cfg.data["model"] = model
            if device:
                cfg.data["device"] = device
            if imgsz:
                cfg.data["imgsz"] = imgsz
            cfg.save()
        return {"ok": True, "restart_needed": True}

    @mcp.tool()
    async def logs(lines: int = 100, contains: str = "") -> str:
        """Newest log lines from the detector."""
        out = [ln for ln in LOG_BUFFER if contains.lower() in ln.lower()] if contains else list(LOG_BUFFER)
        return "\n".join(out[-max(1, min(lines, 1000)):])

    async def _start_update(branch: str = "main") -> dict:
        url = f"https://raw.githubusercontent.com/taugusti/hassnvr-AIdetektor/{branch}/scripts/install.ps1"
        dst = cfg.root / "jobs" / "install.ps1"
        try:
            await asyncio.to_thread(_download, url, dst)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"kunne ikke hente install.ps1: {exc}"}
        return await asyncio.to_thread(_run_job, cfg.root, "update", dst, ["-Root", str(cfg.root), "-Branch", branch])

    def start_update_sync(branch: str = "main") -> dict:
        return asyncio.run(_start_update(branch))

    from .updater import AutoUpdater
    updater = AutoUpdater(cfg, start_update_sync)
    updater.start()

    @mcp.tool()
    async def auto_update(enabled: bool | None = None, time: str | None = None, check_now: bool = False) -> dict:
        """Daily automatic update from GitHub (default off, 04:30). Set enabled/time ("HH:MM"), or check_now=True
        to compare with GitHub right away and update if a newer commit exists. Returns the current settings."""
        with cfg.lock:
            au = dict(cfg.data.get("auto_update") or {})
            if enabled is not None:
                au["enabled"] = enabled
            if time is not None:
                if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time):
                    return {"ok": False, "error": "time skal være HH:MM"}
                au["time"] = time
            if enabled is not None or time is not None:
                cfg.data["auto_update"] = au
                cfg.save()
        res = await asyncio.to_thread(updater.check) if check_now else None
        return {"settings": updater.status(), "check": res}

    @mcp.tool()
    async def update(branch: str = "main") -> dict:
        """Update the detector to the newest code on GitHub (taugusti/hassnvr-AIdetektor, given branch).
        Downloads the newest install.ps1 and runs it as a separate Windows task, so this process may be
        stopped and restarted by it. config.yaml and secrets.json are kept. Check with job_status("update")."""
        if not re.fullmatch(r"[A-Za-z0-9._/-]{1,60}", branch):
            return {"ok": False, "error": "ugyldigt branch-navn"}
        return await _start_update(branch)

    @mcp.tool()
    async def run_script(name: str, args: list[str] | None = None) -> dict:
        """Run one of the detector's own maintenance scripts (scripts/<name>.ps1 in the install folder,
        e.g. export-megadetector) as a separate Windows task. Only scripts that ship with the detector can run.
        Check with job_status(name)."""
        if not re.fullmatch(r"[a-z0-9-]{1,40}", name) or name in ("setup-secrets", "mcp-bridge"):
            return {"ok": False, "error": "ukendt eller ikke tilladt script"}
        path = cfg.root / "scripts" / f"{name}.ps1"
        if not path.exists():
            return {"ok": False, "error": f"{path.name} findes ikke"}
        safe = [a for a in (args or []) if re.fullmatch(r"[-A-Za-z0-9_.:=/\\ ]{1,200}", a)]
        if len(safe) != len(args or []):
            return {"ok": False, "error": "ugyldige argumenter"}
        return await asyncio.to_thread(_run_job, cfg.root, name, path, ["-Root", str(cfg.root), *safe])

    @mcp.tool()
    async def job_status(name: str = "update", lines: int = 60) -> dict:
        """Status and newest log lines of a job started with update or run_script."""
        if not re.fullmatch(r"[a-z0-9-]{1,40}", name):
            return {"ok": False, "error": "ugyldigt navn"}
        log = cfg.root / "jobs" / f"{name}.log"
        state = await asyncio.to_thread(_task_state, f"hassnvr-aidetektor-job-{name}")
        text = ""
        if log.exists():
            text = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-max(1, min(lines, 500)):])
        return {"task_state": state, "log": text}

    @mcp.tool()
    async def restart() -> dict:
        """Restart the detector (stops and starts its Windows task through a separate job; back in ~10 s)."""
        return await asyncio.to_thread(_run_job, cfg.root, "restart", cfg.root / "scripts" / "restart-detector.ps1",
                                       ["-Root", str(cfg.root)])

    return mcp


def serve(engine: Engine, host: str, port: int, token: str) -> None:
    """Run the MCP server in a background thread."""
    mcp = build(engine)
    app = mcp.streamable_http_app()

    async def auth_app(scope, receive, send):
        if scope["type"] == "http":
            if scope.get("path") == "/health":
                await send({"type": "http.response.start", "status": 200,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"ok"})
                return
            headers = dict(scope.get("headers") or [])
            given = headers.get(b"authorization", b"").decode()
            if not token or given != f"Bearer {token}":
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"unauthorized"})
                return
        await app(scope, receive, send)

    server = uvicorn.Server(uvicorn.Config(auth_app, host=host, port=port, log_level="warning", lifespan="on"))
    threading.Thread(target=server.run, daemon=True, name="mcp").start()
    LOG.info("MCP server on http://%s:%d/mcp", host, port)
