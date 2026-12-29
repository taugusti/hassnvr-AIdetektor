"""Acceptance test for hassnvr-AIdetektor – see SPEC.md.

Starts, on this (Linux) machine:
  * mediamtx (RTSP server) with one path per test camera; ffmpeg publishes test videos (harness/scenes.py) to them,
  * an MQTT broker (amqtt) and a recorder that keeps every message,
  * the real detector (python -m aidetektor) with the real YOLO model on CPU, its MCP server and a test config.
Tests change what a camera "sees" with play(camera, scene) and talk to the detector through MCP like Claude does.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request

import pytest
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
OUT = os.path.join(HERE, "out")
CACHE = os.path.join(HERE, ".cache")
sys.path.insert(0, os.path.join(HERE, "harness"))
import scenes  # noqa: E402

MEDIAMTX = "https://github.com/bluenviron/mediamtx/releases/download/v1.15.5/mediamtx_v1.15.5_linux_amd64.tar.gz"
RTSP_PORT, MQTT_PORT, MCP_PORT = 18554, 18830, 18765
TOKEN = "test-token-7f3a"
CAM_PASSWORD = "kamerakode-17"          # must never show up in MCP answers or the log
PREFIX = "hassnvr_aidetektor"
HOLD = 5                                # hold_seconds in the test (the real default is 15)

# camera id -> (settings, first scene)
CAMERAS = {
    "gang": ({"name": "Gang", "classes": ["person", "animal"]}, "empty"),
    "vej": ({"name": "Vej", "classes": ["vehicle"]}, "empty"),
    "parkering": ({"name": "Parkering", "classes": ["person", "vehicle"]}, "parked"),
    "zone": ({"name": "Zone", "classes": ["person"],
              "exclude_zones": [[[0, 0], [0.45, 0], [0.45, 1], [0, 1]]]}, "person_left"),
    "ude": ({"name": "Ude", "classes": ["person"]}, None),       # nothing is published: camera offline
}


def free(port: int) -> None:
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) != 0, f"port {port} is in use"


def wait_for(fn, timeout=30, step=0.5, what="betingelse"):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = fn()
            if v:
                return v
        except Exception:  # noqa: BLE001
            pass
        time.sleep(step)
    raise AssertionError(f"timeout ({timeout} s): {what}")


# ---------------- MQTT recorder ----------------
class MqttLog:
    def __init__(self):
        import paho.mqtt.client as mqtt
        self.msgs: list[tuple[float, str, str, bool]] = []
        self.retained: dict[str, str] = {}
        self.lock = threading.Lock()
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="testrecorder")
        self.c.on_connect = lambda c, *a: c.subscribe("#")
        self.c.on_message = self._msg
        self.c.reconnect_delay_set(1, 2)
        self.c.connect_async("127.0.0.1", MQTT_PORT)
        self.c.loop_start()

    def _msg(self, c, u, m):
        p = m.payload.decode("utf-8", "replace")
        with self.lock:
            self.msgs.append((time.time(), m.topic, p, bool(m.retain)))
            self.retained[m.topic] = p

    def last(self, topic: str):
        with self.lock:
            for _, t, p, _ in reversed(self.msgs):
                if t == topic:
                    return p
        return None

    def since(self, t0: float, topic: str | None = None):
        with self.lock:
            return [(t, tp, p) for t, tp, p, _ in self.msgs if t >= t0 and (topic is None or tp == topic)]

    def state(self, cam: str, group: str):
        return self.last(f"{PREFIX}/{cam}/{group}")

    def attrs(self, cam: str, group: str):
        a = self.last(f"{PREFIX}/{cam}/{group}/attr")
        return json.loads(a) if a else None


# ---------------- MCP client ----------------
def mcp_call(tool: str, args: dict | None = None, token: str | None = TOKEN):
    """Call one MCP tool like Claude does (streamable HTTP + Bearer token). Returns (structured or text, images)."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with streamablehttp_client(f"http://127.0.0.1:{MCP_PORT}/mcp", headers=headers) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool(tool, args or {})
                texts = [c.text for c in res.content if c.type == "text"]
                images = [c for c in res.content if c.type == "image"]
                data = res.structuredContent
                if isinstance(data, dict) and set(data) == {"result"}:
                    data = data["result"]
                if data is None and texts:
                    try:
                        data = json.loads(texts[0]) if len(texts) == 1 else [json.loads(t) for t in texts]
                    except ValueError:
                        data = texts[0] if len(texts) == 1 else texts
                return data, images, res.isError
    return asyncio.run(go())


def mcp_tools(token: str = TOKEN) -> list[str]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def go():
        async with streamablehttp_client(f"http://127.0.0.1:{MCP_PORT}/mcp",
                                         headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return [t.name for t in (await s.list_tools()).tools]
    return asyncio.run(go())


# ---------------- the world ----------------
class World:
    def __init__(self, root: str, scn: str):
        self.root, self.scn = root, scn
        self.pubs: dict[str, subprocess.Popen] = {}
        self.procs: list[subprocess.Popen] = []
        self.mqtt: MqttLog | None = None
        self.detector: subprocess.Popen | None = None
        self.scene: dict[str, str | None] = {}

    def play(self, cam: str, scene: str | None) -> None:
        """What the camera sees from now on (looped). None = the camera goes offline."""
        old = self.pubs.pop(cam, None)
        if old:
            old.terminate(); old.wait(5)
        self.scene[cam] = scene
        if scene:
            self.pubs[cam] = subprocess.Popen(
                ["ffmpeg", "-v", "error", "-re", "-stream_loop", "-1", "-i", os.path.join(self.scn, scene + ".mp4"),
                 "-c", "copy", "-f", "rtsp", "-rtsp_transport", "tcp", f"rtsp://127.0.0.1:{RTSP_PORT}/{cam}"],
                stdout=subprocess.DEVNULL, stderr=open(os.path.join(OUT, f"publish-{cam}.log"), "a"))

    def start_detector(self) -> None:
        log = open(os.path.join(OUT, "aidetektor.out"), "a")
        self.detector = subprocess.Popen([sys.executable, "-m", "aidetektor", "--root", self.root], cwd=REPO,
                                         stdout=log, stderr=log)
        wait_for(lambda: urllib.request.urlopen(f"http://127.0.0.1:{MCP_PORT}/health", timeout=2).read() == b"ok",
                 90, 1, "the detector answers on /health")

    def stop_detector(self) -> None:
        if self.detector and self.detector.poll() is None:
            self.detector.send_signal(signal.SIGTERM)
            try:
                self.detector.wait(15)
            except subprocess.TimeoutExpired:
                self.detector.kill()

    def start_broker(self) -> None:
        conf = os.path.join(self.root, "broker.yaml")
        with open(conf, "w") as f:
            f.write(f"listeners:\n  default:\n    type: tcp\n    bind: 127.0.0.1:{MQTT_PORT}\n"
                    "plugins:\n  amqtt.plugins.authentication.AnonymousAuthPlugin:\n    allow_anonymous: true\n")
        self.broker = subprocess.Popen(["amqtt", "-c", conf], stdout=open(os.path.join(OUT, "broker.log"), "a"),
                                       stderr=subprocess.STDOUT)
        time.sleep(2)

    def stop_broker(self) -> None:
        self.broker.terminate(); self.broker.wait(10)

    def log(self) -> str:
        with open(os.path.join(self.root, "aidetektor.log"), encoding="utf-8", errors="replace") as f:
            return f.read()


def _mediamtx() -> str:
    exe = os.path.join(CACHE, "mediamtx")
    if not os.path.exists(exe):
        os.makedirs(CACHE, exist_ok=True)
        tgz = os.path.join(CACHE, "mediamtx.tgz")
        urllib.request.urlretrieve(MEDIAMTX, tgz)
        with tarfile.open(tgz) as t:
            t.extract("mediamtx", CACHE)
    return exe


@pytest.fixture(scope="session")
def world():
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    for p in (RTSP_PORT, MQTT_PORT, MCP_PORT):
        free(p)
    scn = os.path.join(CACHE, "scenes")
    os.makedirs(scn, exist_ok=True)
    for s in scenes.SCENES:
        scenes.make(scn, s, CACHE)
    root = tempfile.mkdtemp(prefix="aidet-")
    w = World(root, scn)
    mtx_conf = os.path.join(root, "mediamtx.yml")
    with open(mtx_conf, "w") as f:
        f.write(f"rtspAddress: :{RTSP_PORT}\nrtmp: no\nhls: no\nwebrtc: no\nsrt: no\napi: no\nmetrics: no\n"
                "rtspTransports: [tcp]\npaths:\n  all_others:\n")
    w.procs.append(subprocess.Popen([_mediamtx(), mtx_conf], stdout=open(os.path.join(OUT, "mediamtx.log"), "a"),
                                    stderr=subprocess.STDOUT))
    time.sleep(1)
    w.start_broker()
    w.mqtt = MqttLog()
    for cid, (_, scene) in CAMERAS.items():
        w.play(cid, scene)
    cfg = {"model": os.path.join(REPO, "models", "yolo11s_openvino_model"), "device": "CPU", "imgsz": 640,
           "perf_hint": "LATENCY", "infer_requests": 2,
           "mcp": {"host": "127.0.0.1", "port": MCP_PORT},
           "mqtt": {"host": "127.0.0.1", "port": MQTT_PORT, "prefix": PREFIX, "discovery": "homeassistant"},
           "snapshots": {"path": os.path.join(root, "snapshots"), "keep_days": 30},
           "defaults": {"username": "admin"},
           "cameras": {cid: {**s, "url": f"rtsp://127.0.0.1:{RTSP_PORT}/{cid}", "fps": 3, "hold_seconds": HOLD}
                       for cid, (s, _) in CAMERAS.items()}}
    with open(os.path.join(root, "config.yaml"), "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)
    with open(os.path.join(root, "secrets.json"), "w") as f:
        json.dump({"mcp_token": TOKEN, "camera_password": CAM_PASSWORD}, f)
    w.start_detector()
    wait_for(lambda: all(c.get("connected") for k, c in mcp_call("status")[0]["cameras"].items() if k != "ude"),
             60, 2, "the cameras are connected")
    try:
        yield w
    finally:
        w.stop_detector()
        for cam in list(w.pubs):
            w.play(cam, None)
        for p in w.procs:
            p.terminate()
        w.stop_broker()
        shutil.copy(os.path.join(root, "aidetektor.log"), os.path.join(OUT, "aidetektor.log"))


# ---------------- report (same form as hassnvr's) ----------------
RESULTS: list[dict] = []


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    out = yield
    rep = out.get_result()
    if rep.when == "call" or (rep.when == "setup" and rep.outcome != "passed"):
        doc = (item.function.__doc__ or item.name).strip().splitlines()[0]
        msg = str(rep.longrepr).strip().splitlines()[-1][:300] if rep.outcome != "passed" else ""
        RESULTS.append({"doc": doc, "outcome": rep.outcome, "msg": msg, "secs": round(rep.duration, 1)})


def pytest_sessionfinish(session, exitstatus):
    if not RESULTS:
        return
    import re
    def key(r):
        m = re.match(r"N([A-Z])(\d+)", r["doc"])
        return (m.group(1), int(m.group(2))) if m else ("Z", 0)
    RESULTS.sort(key=key)
    ver = ""
    try:
        ver = re.search(r'VERSION\s*=\s*"([^"]+)"', open(os.path.join(REPO, "aidetektor", "engine.py")).read()).group(1)
    except Exception:  # noqa: BLE001
        pass
    ok = sum(r["outcome"] == "passed" for r in RESULTS)
    lines = [f"# Acceptance test hassnvr-AIdetektor {ver} – result {time.strftime('%Y-%m-%d %H:%M')}", "",
             f"**{ok} of {len(RESULTS)} passed**", "", "| Test | Result | Time | Failure |", "|---|---|---|---|"]
    for r in RESULTS:
        lines.append(f"| {r['doc']} | {'✅' if r['outcome'] == 'passed' else '❌'} | {r['secs']} s | "
                     f"{r['msg'].replace('|', '/')} |")
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
