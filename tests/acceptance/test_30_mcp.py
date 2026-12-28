"""NC. MCP-værktøjerne (som Claude bruger dem)"""
import base64
import json
import os
import time

import yaml

from conftest import CACHE, CAM_PASSWORD, PREFIX, RTSP_PORT, TOKEN, mcp_call, wait_for
from test_20_detection import events


def cfg_file(world):
    return yaml.safe_load(open(os.path.join(world.root, "config.yaml"), encoding="utf-8"))


def test_nc1(world):
    """NC1 get_config viser indstillingerne, men aldrig kodeord eller token"""
    c = mcp_call("get_config")[0]
    assert set(c["cameras"]) >= {"gang", "vej", "parkering", "zone", "ude"}
    raw = json.dumps(c) + json.dumps(mcp_call("status")[0])
    assert CAM_PASSWORD not in raw and TOKEN not in raw


def test_nc2(world):
    """NC2 set_camera afviser ukendte felter, ukendte grupper og et nyt kamera uden adresse"""
    assert mcp_call("set_camera", {"camera_id": "gang", "settings": {"foo": 1}})[0]["ok"] is False
    assert mcp_call("set_camera", {"camera_id": "gang", "settings": {"classes": ["drage"]}})[0]["ok"] is False
    assert mcp_call("set_camera", {"camera_id": "ny", "settings": {"name": "Ny"}})[0]["ok"] is False
    assert "ny" not in cfg_file(world)["cameras"]


def test_nc3(world):
    """NC3 set_camera opretter et kamera: det gemmes, forbindes, får MQTT-entiteter og giver hændelser"""
    world.play("ny", "person")
    t0 = time.time()
    r = mcp_call("set_camera", {"camera_id": "ny", "settings": {
        "name": "Ny", "url": f"rtsp://127.0.0.1:{RTSP_PORT}/ny", "classes": ["person"], "fps": 3,
        "hold_seconds": 5}})[0]
    assert r["ok"], r
    assert cfg_file(world)["cameras"]["ny"]["url"].endswith("/ny")
    wait_for(lambda: f"homeassistant/binary_sensor/{PREFIX}_ny_person/config" in world.mqtt.retained, 10,
             what="discovery")
    wait_for(lambda: mcp_call("status")[0]["cameras"]["ny"]["connected"], 30, what="forbundet")
    wait_for(lambda: events("ny", t0), 40, what="hændelse på det nye kamera")


def test_nc4(world):
    """NC4 set_camera ændrer et kamera med det samme (min_score 0.99 → ingen hændelse)"""
    assert mcp_call("set_camera", {"camera_id": "ny", "settings": {"min_score": 0.99}})[0]["ok"]
    assert cfg_file(world)["cameras"]["ny"]["min_score"] == 0.99
    world.play("ny", "empty"); time.sleep(4)
    t0 = time.time()
    world.play("ny", "person"); time.sleep(16)
    assert not events("ny", t0)


def test_nc5(world):
    """NC5 remove_camera fjerner kameraet fra indstillinger, status og Home Assistant (tom discovery)"""
    assert mcp_call("remove_camera", {"camera_id": "ny"})[0]["ok"]
    assert mcp_call("remove_camera", {"camera_id": "ny"})[0]["ok"] is False
    assert "ny" not in cfg_file(world)["cameras"] and "ny" not in mcp_call("status")[0]["cameras"]
    wait_for(lambda: world.mqtt.retained.get(f"homeassistant/binary_sensor/{PREFIX}_ny_person/config") == "", 10,
             what="discovery fjernet")
    world.play("ny", None)


def test_nc6(world):
    """NC6 recent_events: nyeste først, filtrering på kamera og antal"""
    evs = mcp_call("recent_events", {"limit": 50})[0]
    assert len(evs) >= 2 and evs == sorted(evs, key=lambda e: -e["ts"])
    assert {e["camera"] for e in mcp_call("recent_events", {"camera_id": "gang"})[0]} == {"gang"}
    assert len(mcp_call("recent_events", {"limit": 1})[0]) == 1


def test_nc7(world):
    """NC7 event_image giver billedet; ukendt id og forsøg på at læse filer udenfor giver en besked"""
    ev = mcp_call("recent_events", {"camera_id": "gang"})[0][0]
    _, imgs, _ = mcp_call("event_image", {"event_id": ev["id"], "width": 640})
    assert imgs and imgs[0].mimeType == "image/jpeg" and len(base64.b64decode(imgs[0].data)) > 5000
    assert mcp_call("event_image", {"event_id": "findes-ikke"})[0] == "intet billede for den hændelse"
    assert mcp_call("event_image", {"event_id": "replay:../../secrets.json"})[0] == "intet replay-billede med det navn"


def test_nc8(world):
    """NC8 snapshot giver kameraets nyeste billede i den ønskede bredde; offline kamera giver en besked"""
    import cv2
    import numpy as np
    _, imgs, _ = mcp_call("snapshot", {"camera_id": "parkering", "width": 480})
    img = cv2.imdecode(np.frombuffer(base64.b64decode(imgs[0].data), np.uint8), cv2.IMREAD_COLOR)
    assert img.shape[1] == 480
    assert "intet billede" in mcp_call("snapshot", {"camera_id": "ude"})[0]


def test_nc9(world):
    """NC9 detect_image på et uploadet billede (bus.jpg) finder bussen og personerne"""
    b64 = base64.b64encode(open(os.path.join(CACHE, "bus.jpg"), "rb").read()).decode()
    data, imgs, _ = mcp_call("detect_image", {"image_base64": b64, "min_score": 0.4})
    names = sorted(d["class"] for d in data["detections"])
    assert "bus" in names and names.count("person") >= 3 and imgs, names
    assert mcp_call("detect_image", {"image_base64": base64.b64encode(b"ikke et billede").decode()})[0] \
        == "kunne ikke læse billedet"
    assert "wildlife-modellen er ikke indlæst" in mcp_call("detect_image", {"image_base64": b64,
                                                                             "model": "wildlife"})[0]


def test_nc10(world):
    """NC10 set_global gemmer model/enhed og siger at genstart er nødvendig"""
    before = cfg_file(world)
    r = mcp_call("set_global", {"imgsz": 512})[0]
    assert r == {"ok": True, "restart_needed": True}
    assert cfg_file(world)["imgsz"] == 512
    mcp_call("set_global", {"imgsz": before["imgsz"]})
    assert cfg_file(world)["imgsz"] == before["imgsz"]


def test_nc11(world):
    """NC11 logs giver de nyeste linjer og kan filtrere"""
    txt = mcp_call("logs", {"lines": 500, "contains": "EVENT"})[0]
    assert "EVENT gang person" in txt and all("EVENT" in ln for ln in txt.strip().splitlines())
