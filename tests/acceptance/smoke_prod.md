# Del 2 – røgtest på NUC'en (efter opdatering)

Køres af Claude med detektorens MCP-værktøjer (`hassnvr-aidetektor`) og Home Assistant (ha-mcp, Omøvænget).

| ID | Tjek | Hvordan | Forventet |
|---|---|---|---|
| L-N1 | Version | `status` | `version` = `VERSION` i `aidetektor/engine.py` på main |
| L-N2 | Model kører på grafikken | `status` | `device` = GPU, `infer_ms_per_frame` > 0, `main_fps` > 0 |
| L-N3 | Kameraer forbundet | `status` | alle aktive kameraer `connected`, undtagen kendte offline (p.t. Vest .52) |
| L-N4 | MQTT | `status` | `mqtt.connected = true` |
| L-N5 | Entiteter i HA | ha-mcp `ha_search binary_sensor.hassnvr_aidetektor` | alle findes og er ikke `unavailable` |
| L-N6 | hassnvr lytter | hassnvr `api/status` | `events.connected`, detektorens sensorer i `events.entities` |
| L-N7 | Billede | `snapshot` af ét kamera | et billede |
| L-N8 | Hændelser | `recent_events limit=5` | svarer (liste, evt. tom) |
| L-N9 | Ingen fejl | `logs contains=Traceback` | tom |
| L-N10 | Opdatering virkede | `job_status update` | sidste linje uden fejl (kun efter `update`) |
