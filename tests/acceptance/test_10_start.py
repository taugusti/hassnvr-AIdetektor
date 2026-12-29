"""NA. Start-up, access and MQTT"""
import json
import urllib.error
import urllib.request

from conftest import MCP_PORT, PREFIX, TOKEN, CAMERAS, mcp_call, mcp_tools, wait_for


def test_na1(world):
    """NA1 /health answers "ok" without a token"""
    assert urllib.request.urlopen(f"http://127.0.0.1:{MCP_PORT}/health", timeout=5).read() == b"ok"


def test_na2(world):
    """NA2 MCP without a token or with a wrong token is refused (401); with the token it answers"""
    for headers in ({}, {"Authorization": "Bearer forkert"}):
        req = urllib.request.Request(f"http://127.0.0.1:{MCP_PORT}/mcp", data=b"{}", headers=headers, method="POST")
        try:
            urllib.request.urlopen(req, timeout=5)
            raise AssertionError("not refused")
        except urllib.error.HTTPError as e:
            assert e.code == 401
    assert "status" in mcp_tools()


def test_na3(world):
    """NA3 All MCP tools exist"""
    want = {"status", "get_config", "set_camera", "remove_camera", "recent_events", "event_image", "snapshot",
            "detect_now", "detect_image", "set_global", "logs", "restart", "update", "auto_update", "run_script",
            "job_status"}
    assert want <= set(mcp_tools()), want - set(mcp_tools())


def test_na4(world):
    """NA4 status: version, model, device, inference time and the cameras' connection (Ude is offline)"""
    st = mcp_call("status")[0]
    assert st["version"] and "yolo11s" in st["model"] and st["device"] == "CPU"
    wait_for(lambda: mcp_call("status")[0]["infer_ms_per_frame"] > 0, 30, what="inference running")
    cams = mcp_call("status")[0]["cameras"]
    assert all(cams[c]["connected"] for c in CAMERAS if c != "ude"), cams
    assert not cams["ude"]["connected"]


def test_na5(world):
    """NA5 MQTT: connected, "online", and Home Assistant discovery for every camera and every group"""
    assert mcp_call("status")[0]["mqtt"]["connected"]
    assert world.mqtt.last(f"{PREFIX}/status") == "online"
    for cid, (s, _) in CAMERAS.items():
        for g in s["classes"]:
            oid = f"{PREFIX}_{cid}_{g}"
            cfg = json.loads(world.mqtt.retained[f"homeassistant/binary_sensor/{oid}/config"])
            assert cfg["default_entity_id"] == f"binary_sensor.{oid}"
            assert cfg["state_topic"] == f"{PREFIX}/{cid}/{g}"
            assert cfg["availability_topic"] == f"{PREFIX}/status"
            assert world.mqtt.retained.get(f"{PREFIX}/{cid}/{g}") in ("ON", "OFF")
