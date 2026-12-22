"""MCP server (streamable HTTP, bearer token) to inspect and control the detector."""
from __future__ import annotations

import asyncio
import logging
import os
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
            "exclude_zones": list, "groups": dict, "type": str, "host": str, "url": str, "username": str, "rtsp_port": int}
GROUPS = {"person", "vehicle", "animal", "small_animal"}


def _jpeg(img, width: int) -> Image:
    if width and img.shape[1] > width:
        img = cv2.resize(img, (width, int(img.shape[0] * width / img.shape[1])), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return Image(data=buf.tobytes(), format="jpeg")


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
        require_movement, hold_seconds, min_area, exclude_zones (list of polygons, each a list of [x,y] in 0..1;
        an object whose bottom-centre is inside is ignored), groups (per-group overrides of min_score, min_hits,
        move_rel, hold_seconds, min_area, e.g. {"animal": {"min_score": 0.3, "hold_seconds": 60}}).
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
        """The saved, annotated image for an event."""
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

    @mcp.tool()
    async def set_global(model: str = "", device: str = "", imgsz: int = 0) -> dict:
        """Change model folder (e.g. models/yolo11n_openvino_model), device (GPU/CPU/AUTO) or input size.
        Takes effect after restart (use the restart tool)."""
        with cfg.lock:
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

    @mcp.tool()
    async def restart() -> str:
        """Restart the detector process (the Windows scheduled task starts it again within a minute)."""
        def later():
            import time
            time.sleep(1)
            os._exit(3)
        threading.Thread(target=later, daemon=True).start()
        return "genstarter"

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
