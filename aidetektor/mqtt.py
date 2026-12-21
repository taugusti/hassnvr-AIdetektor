"""Publishes detections to Home Assistant as MQTT-discovered binary_sensors.

binary_sensor.<prefix>_<camera>_<group>  (group = person / vehicle / animal)
hassnvr uses these entities as event sources.
"""
from __future__ import annotations

import json
import logging
import threading

import paho.mqtt.client as mqtt

LOG = logging.getLogger("mqtt")
GROUP_NAMES = {"person": "person", "vehicle": "køretøj", "animal": "dyr", "small_animal": "kat"}
DEVICE_CLASS = {"person": "occupancy", "vehicle": "motion", "animal": "motion", "small_animal": "motion"}


class Mqtt:
    def __init__(self, cfg: dict, user: str, password: str):
        self.cfg = cfg
        self.prefix = cfg.get("prefix", "hassnvr_aidetektor")
        self.disc = cfg.get("discovery", "homeassistant")
        self.avail = f"{self.prefix}/status"
        self.connected = False
        self.error = ""
        self.state: dict[tuple[str, str], bool] = {}
        self._entities: list[tuple[str, str, str]] = []
        self._lock = threading.Lock()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.prefix)
        if user:
            self.client.username_pw_set(user, password)
        self.client.will_set(self.avail, "offline", retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect

    def start(self) -> None:
        if not self.cfg.get("host"):
            self.error = "ingen MQTT-host"
            return
        self.client.connect_async(self.cfg["host"], int(self.cfg.get("port", 1883)), keepalive=30)
        self.client.loop_start()

    def stop(self) -> None:
        try:
            self.client.publish(self.avail, "offline", retain=True)
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    def _on_connect(self, client, userdata, flags, rc, props=None):
        if rc != 0:
            self.connected, self.error = False, f"forbindelse afvist: {rc}"
            LOG.error("MQTT connect refused: %s", rc)
            return
        self.connected, self.error = True, ""
        LOG.info("MQTT connected")
        client.publish(self.avail, "online", retain=True)
        with self._lock:
            for e in self._entities:
                self._publish_discovery(*e)
            for (cid, group), on in self.state.items():
                client.publish(self._topic(cid, group), "ON" if on else "OFF", retain=True)

    def _on_disconnect(self, client, userdata, flags, rc, props=None):
        self.connected = False
        if rc != 0:
            self.error = f"afbrudt: {rc}"

    def _topic(self, cid: str, group: str) -> str:
        return f"{self.prefix}/{cid}/{group}"

    def object_id(self, cid: str, group: str) -> str:
        return f"{self.prefix}_{cid}_{group}"

    def set_entities(self, cams: dict[str, str], groups: dict[str, list[str]]) -> None:
        """cams: id -> display name; groups: id -> groups to expose. Removes old entities."""
        wanted = [(cid, cams[cid], g) for cid in cams for g in groups.get(cid, [])]
        with self._lock:
            old = {(c, g) for c, _, g in self._entities}
            new = {(c, g) for c, _, g in wanted}
            for c, g in old - new:
                self.client.publish(f"{self.disc}/binary_sensor/{self.object_id(c, g)}/config", "", retain=True)
            self._entities = wanted
            if self.connected:
                for e in wanted:
                    self._publish_discovery(*e)

    def _publish_discovery(self, cid: str, cname: str, group: str) -> None:
        oid = self.object_id(cid, group)
        payload = {
            "name": f"{cname} AI {GROUP_NAMES.get(group, group)}",
            "unique_id": oid,
            "default_entity_id": f"binary_sensor.{oid}",
            "state_topic": self._topic(cid, group),
            "json_attributes_topic": self._topic(cid, group) + "/attr",
            "availability_topic": self.avail,
            "device_class": DEVICE_CLASS.get(group, "motion"),
            "device": {"identifiers": [self.prefix], "name": "hassnvr AI-detektor",
                       "manufacturer": "taugusti", "model": "hassnvr-aidetektor"},
        }
        self.client.publish(f"{self.disc}/binary_sensor/{oid}/config", json.dumps(payload), retain=True)
        self.client.publish(self._topic(cid, group),
                            "ON" if self.state.get((cid, group)) else "OFF", retain=True)

    def set_state(self, cid: str, group: str, on: bool, attrs: dict | None = None) -> None:
        with self._lock:
            changed = self.state.get((cid, group)) != on
            self.state[(cid, group)] = on
        if attrs is not None:
            self.client.publish(self._topic(cid, group) + "/attr", json.dumps(attrs, ensure_ascii=False), retain=True)
        if changed:
            self.client.publish(self._topic(cid, group), "ON" if on else "OFF", retain=True)
