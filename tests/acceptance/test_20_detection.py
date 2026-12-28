"""NB. Detektering: rigtige billeder, rigtig model"""
import json
import os
import time

from conftest import HOLD, PREFIX, CAM_PASSWORD, mcp_call, wait_for


def detect_now(cam, min_score=0.4):
    data = mcp_call("detect_now", {"camera_id": cam, "min_score": min_score})[0]
    return data["detections"]


def events(cam, t0):
    return [e for e in mcp_call("recent_events", {"camera_id": cam, "limit": 50})[0] if e["ts"] >= t0]


def test_nb1(world):
    """NB1 En person der går gennem billedet giver én person-hændelse; MQTT går ON og igen OFF efter hold_seconds"""
    t0 = time.time()
    world.play("gang", "person")
    ev = wait_for(lambda: events("gang", t0), 20, what="person-hændelse")[0]
    assert ev["group"] == "person" and ev["class"] == "person" and ev["score"] >= 0.45, ev
    wait_for(lambda: world.mqtt.state("gang", "person") == "ON", 5, what="MQTT ON")
    a = world.mqtt.attrs("gang", "person")
    assert a["event_id"] == ev["id"] and a["image"] and a["count"] >= 1, a
    # the person is out of the picture after 12 s; OFF comes hold_seconds after the last movement
    on = [t for t, _, p in world.mqtt.since(t0, f"{PREFIX}/gang/person") if p == "ON"][0]
    off = wait_for(lambda: [t for t, _, p in world.mqtt.since(on, f"{PREFIX}/gang/person") if p == "OFF"], 30,
                   what="MQTT OFF")[0]
    assert HOLD <= off - on <= 12 + HOLD + 4, off - on
    world.play("gang", "empty")
    time.sleep(3)
    assert len([e for e in events("gang", t0) if e["group"] == "person"]) == 1, "mere end én hændelse for ét besøg"
    world.nb1 = ev


def test_nb2(world):
    """NB2 Holdende bus og stillestående personer findes af modellen, men giver ingen hændelse"""
    dets = detect_now("parkering")
    names = sorted(d["class"] for d in dets)
    assert "bus" in names and names.count("person") >= 3, names
    t0 = time.time() - 60
    assert not events("parkering", t0), "hændelse for noget der holder stille"
    assert world.mqtt.state("parkering", "person") == "OFF" and world.mqtt.state("parkering", "vehicle") == "OFF"


def test_nb3(world):
    """NB3 Tomt billede giver hverken detektioner eller hændelser"""
    world.play("gang", "empty"); time.sleep(4)
    assert detect_now("gang", 0.3) == []


def test_nb4(world):
    """NB4 En bus der kører forbi giver en køretøjs-hændelse på et kamera der kun ser efter køretøjer"""
    t0 = time.time()
    world.play("vej", "bus")
    ev = wait_for(lambda: events("vej", t0), 20, what="køretøj")[0]
    assert ev["group"] == "vehicle" and ev["class"] in ("bus", "truck", "car"), ev
    assert all(e["group"] == "vehicle" for e in events("vej", t0)), "andre grupper end kameraets"
    wait_for(lambda: world.mqtt.state("vej", "vehicle") == "ON", 5, what="MQTT ON")
    world.nb4_t0 = t0


def test_nb5(world):
    """NB5 Kun kameraets grupper: personerne i bussen giver ingen hændelse på et kamera uden "person" """
    t0 = getattr(world, "nb4_t0", None)
    assert t0, "kræver NB4"
    time.sleep(8)
    assert not [e for e in events("vej", t0) if e["group"] != "vehicle"]
    assert f"{PREFIX}/vej/person" not in world.mqtt.retained
    world.play("vej", "empty")


def test_nb6(world):
    """NB6 Udelukkelseszone: en person der kun går inde i zonen giver ingen hændelse"""
    t0 = time.time()
    time.sleep(15)
    assert detect_now("zone"), "personen ses ikke"
    assert not events("zone", t0 - 60)
    assert world.mqtt.state("zone", "person") == "OFF"
    det = detect_now("zone")[0]
    assert det["passes_filter"] is False


def test_nb7(world):
    """NB7 Hændelsesbilledet gemmes (med kasser) i billedmappen, og hændelsen står i events.jsonl"""
    ev = getattr(world, "nb1", None)
    assert ev, "kræver NB1"
    assert os.path.exists(ev["image"]) and os.path.getsize(ev["image"]) > 10000
    assert ev["image_rel"].startswith("gang/") and ev["image"].startswith(os.path.join(world.root, "snapshots"))
    lines = [json.loads(x) for x in open(os.path.join(world.root, "events.jsonl"), encoding="utf-8")]
    assert any(x["id"] == ev["id"] for x in lines)


def test_nb8(world):
    """NB8 Et kamera der går offline vises som ikke forbundet, og det forbinder selv igen når det er tilbage"""
    world.play("gang", None)
    wait_for(lambda: not mcp_call("status")[0]["cameras"]["gang"]["connected"], 40, what="offline")
    world.play("gang", "empty")
    wait_for(lambda: mcp_call("status")[0]["cameras"]["gang"]["connected"], 150, 3, "forbundet igen")


def test_nb9(world):
    """NB9 Kodeordet til kameraerne står aldrig i loggen"""
    assert CAM_PASSWORD not in world.log()
