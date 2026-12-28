"""ND. Robusthed (kører til sidst)"""
import json
import time

from conftest import PREFIX, CAMERAS, mcp_call, wait_for


def test_nd1(world):
    """ND1 Genstartes MQTT-brokeren (fx Home Assistant genstarter), forbinder detektoren selv igen og genudgiver alt"""
    world.stop_broker()
    wait_for(lambda: not mcp_call("status")[0]["mqtt"]["connected"], 30, what="afbrudt")
    t0 = time.time()
    world.start_broker()
    wait_for(lambda: mcp_call("status")[0]["mqtt"]["connected"], 90, 2, "forbundet igen")
    wait_for(lambda: world.mqtt.since(t0, f"{PREFIX}/status"), 30, what="online igen")
    topics = {tp for _, tp, _ in world.mqtt.since(t0)}
    for cid, (s, _) in CAMERAS.items():
        for g in s["classes"]:
            assert f"homeassistant/binary_sensor/{PREFIX}_{cid}_{g}/config" in topics, (cid, g)


def test_nd2(world):
    """ND2 Genstart af detektoren: "offline" i HA imens, og hændelserne er der stadig bagefter"""
    before = [e["id"] for e in mcp_call("recent_events", {"limit": 200})[0]]
    t0 = time.time()
    world.stop_detector()
    wait_for(lambda: [p for _, _, p in world.mqtt.since(t0, f"{PREFIX}/status") if p == "offline"], 20,
             what="offline")
    world.start_detector()
    wait_for(lambda: [p for _, _, p in world.mqtt.since(t0, f"{PREFIX}/status") if p == "online"], 30, what="online")
    after = [e["id"] for e in mcp_call("recent_events", {"limit": 200})[0]]
    assert before and set(before) <= set(after)


def test_nd3(world):
    """ND3 Ingen Python-fejl (Traceback) i detektorens log"""
    log = world.log()
    assert "Traceback" not in log, log[log.index("Traceback") - 300: log.index("Traceback") + 1500]
