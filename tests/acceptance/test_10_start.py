"""NA. Opstart, adgang og MQTT"""
import json
import urllib.error
import urllib.request

from conftest import MCP_PORT, PREFIX, TOKEN, CAMERAS, mcp_call, mcp_tools, wait_for


def test_na1(world):
    """NA1 /health svarer "ok" uden token"""
    assert urllib.request.urlopen(f"http://127.0.0.1:{MCP_PORT}/health", timeout=5).read() == b"ok"


def test_na2(world):
    """NA2 MCP uden token eller med forkert token afvises (401); med token svarer den"""
    for headers in ({}, {"Authorization": "Bearer forkert"}):
        req = urllib.request.Request(f"http://127.0.0.1:{MCP_PORT}/mcp", data=b"{}", headers=headers, method="POST")
        try:
            urllib.request.urlopen(req, timeout=5)
            raise AssertionError("ingen afvisning")
        except urllib.error.HTTPError as e:
            assert e.code == 401
    assert "status" in mcp_tools()


def test_na3(world):
    """NA3 Alle MCP-værktøjer findes"""
    want = {"status", "get_config", "set_camera", "remove_camera", "recent_events", "event_image", "snapshot",
            "detect_now", "detect_image", "set_global", "logs", "restart", "update", "auto_update", "run_script",
            "job_status"}
    assert want <= set(mcp_tools()), want - set(mcp_tools())


def test_na4(world):
    """NA4 status: version, model, enhed, inferenstid og kameraernes forbindelse (Ude er offline med fejl)"""
    st = mcp_call("status")[0]
    assert st["version"] and "yolo11s" in st["model"] and st["device"] == "CPU"
    wait_for(lambda: mcp_call("status")[0]["infer_ms_per_frame"] > 0, 30, what="inferens kører")
    cams = mcp_call("status")[0]["cameras"]
    assert all(cams[c]["connected"] for c in CAMERAS if c != "ude"), cams
    assert not cams["ude"]["connected"]


def test_na5(world):
    """NA5 MQTT: forbundet, "online", og Home Assistant-discovery for hvert kamera og hver gruppe"""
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
