# Part 2 – smoke test on the NUC (after an update)

Run by Claude with the detector's MCP tools (`hassnvr-aidetektor`) and Home Assistant (ha-mcp, Omøvænget). Every item
must pass. If one fails, Claude fixes it, makes a new version and runs part 1 and this smoke test again, before
reporting the version as done.

| ID | Check | How | Expected |
|---|---|---|---|
| L-N1 | Version | `status` | `version` = `VERSION` in `aidetektor/engine.py` on main |
| L-N2 | The model runs on the graphics | `status` | `device` = GPU, `infer_ms_per_frame` > 0, `main_fps` > 0 |
| L-N3 | Cameras connected | `status` | all active cameras `connected`, except known offline ones (currently Vest .52) |
| L-N4 | MQTT | `status` | `mqtt.connected = true` |
| L-N5 | Entities in HA | ha-mcp `ha_search binary_sensor.hassnvr_aidetektor` | all exist and none is `unavailable` |
| L-N6 | hassnvr listens | hassnvr `api/status` | `events.connected`, the detector's sensors in `events.entities` |
| L-N7 | Picture | `snapshot` of one camera | a picture |
| L-N8 | Events | `recent_events limit=5` | answers (a list, possibly empty) |
| L-N9 | No errors | `logs contains=Traceback` | empty |
| L-N10 | The update worked | `job_status update` | last line without errors (only after `update`) |
