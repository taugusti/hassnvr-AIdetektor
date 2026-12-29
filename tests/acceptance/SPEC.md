# hassnvr-AIdetektor – acceptance test (specification)

Acceptance test for the AI detector on the NUC (YOLO/OpenVINO → tracking → MQTT to Home Assistant, plus the MCP server
that Claude uses). Every item has an ID (e.g. **NB1**) that also appears in the test code and the report. The letter N
separates them from hassnvr's own items (A–N in the hassnvr repo's `tests/acceptance/SPEC.md`; note that hassnvr's
N1–N6 are something else – the cameras' clocks).

**Rules** (same as for hassnvr)
- Run before every new version of the detector (part 1, locally) and after every update on the NUC (part 2, smoke
  test).
- Claude iterates by itself: a failing test or smoke test is fixed and run again until everything passes, before the
  version is reported as done. A test is never weakened to make it pass.
- New or changed function ⇒ new/changed items here **and** in the test code in the same version.
- **[auto]** tested automatically, **[manual]** checked by a person/Claude on the NUC, **[planned]** not made yet.

## How to run it

```
tests/acceptance/run.sh          # part 1, about 2 min (Linux; the first time it fetches mediamtx and the test photos)
```
Report: `tests/acceptance/out/report.md` (+ the detector's log). Part 2: `tests/acceptance/smoke_prod.md`.

## Test environment (part 1)

| Part | In the test |
|---|---|
| The detector | The real one (`python -m aidetektor`) with the real model (yolo11s, OpenVINO) – but on the **CPU** instead of the NUC's graphics |
| Cameras | An RTSP server (mediamtx) with test videos in real time. The videos are made from real photos (Ultralytics' sample pictures `bus.jpg`/`zidane.jpg` from PyPI): a person and a bus are cut out and moved across a background |
| Home Assistant | An MQTT broker (amqtt); the test reads every message as Home Assistant would receive it |
| Claude | An MCP client with a Bearer token, like the Claude app uses the detector |

Test cameras (hold_seconds 5 s in the test, otherwise default settings):

| Camera | Groups | Sees from the start |
|---|---|---|
| gang | person, animal | an empty picture (the test sends a person through) |
| vej | vehicle | an empty picture (the test sends a bus past) |
| parkering | person, vehicle | a parked bus with people standing still – all the time |
| zone | person | a person walking back and forth on the left side, which is an exclusion zone |
| ude | person | nothing – the camera is offline |

## Part 1 – local acceptance test

### NA. Start-up, access and MQTT
- **NA1** [auto] `/health` answers "ok" without a token.
- **NA2** [auto] MCP without a token or with a wrong token is refused (401); with the token it answers.
- **NA3** [auto] All MCP tools exist.
- **NA4** [auto] `status`: version, model, device, inference time; the cameras are connected, Ude is offline.
- **NA5** [auto] MQTT connected, "online", and Home Assistant discovery for every camera and every group with the right
  entity id `binary_sensor.hassnvr_aidetektor_<camera>_<group>`.

### NB. Detection
- **NB1** [auto] A person walking through the picture gives one person event (not several for the same visit); MQTT
  goes ON with the event's id and picture in the attributes and OFF again hold_seconds after the last movement.
- **NB2** [auto] A parked bus and people standing still are found by the model but give no event.
- **NB3** [auto] An empty picture gives neither detections nor events.
- **NB4** [auto] A bus driving past gives a vehicle event.
- **NB5** [auto] Only the camera's own groups: the people in the bus give no event on a camera that only looks for
  vehicles.
- **NB6** [auto] Exclusion zone: a person who only walks inside the zone is seen by the model but gives no event.
- **NB7** [auto] The event picture is saved with boxes in the picture folder (`D:\nvr\aidetektor` =
  `/media/nvr/aidetektor`), and the event is written to `events.jsonl`.
- **NB8** [auto] A camera that goes offline is shown as not connected and reconnects by itself when it is back.
- **NB9** [auto] The cameras' password never appears in the log.
- **NB10** [manual] Animals: MegaDetector (wildlife) and the track picture ("first/now") – needs real animal pictures
  and the model.

### NC. The MCP tools
- **NC1** [auto] `get_config` shows the settings, never passwords or the token (nor does `status`).
- **NC2** [auto] `set_camera` refuses unknown fields, unknown groups and a new camera without an address.
- **NC3** [auto] `set_camera` creates a camera: it is saved in config.yaml, connected, gets MQTT entities and gives
  events.
- **NC4** [auto] `set_camera` changes a camera at once (min_score 0.99 ⇒ no event).
- **NC5** [auto] `remove_camera` removes the camera from the settings, status and Home Assistant (empty discovery).
- **NC6** [auto] `recent_events`: newest first, filtering by camera and number.
- **NC7** [auto] `event_image` gives the picture; an unknown id and attempts to read files outside the picture folder
  give a message.
- **NC8** [auto] `snapshot` gives the newest picture in the width asked for; an offline camera gives a message.
- **NC9** [auto] `detect_image` on an uploaded picture finds the bus and the people; an invalid picture and a missing
  wildlife model give a message.
- **NC10** [auto] `set_global` saves and says that a restart is needed.
- **NC11** [auto] `logs` gives the newest lines and can filter.
- **NC12** [manual] `restart`, `update`, `auto_update`, `run_script`, `job_status` – use Windows' scheduled tasks and can
  only be tried on the NUC (smoke test L-N10).

### ND. Robustness
- **ND1** [auto] If the MQTT broker restarts (e.g. when Home Assistant restarts), the detector reconnects by itself and
  publishes its status and all entities again.
- **ND2** [auto] Restarting the detector: Home Assistant gets "offline" meanwhile, and the events are still there
  afterwards.
- **ND3** [auto] No Python errors (Traceback) in the detector's log.

### Together with hassnvr
The detector's sensors are ordinary HA sensors for hassnvr. This is covered in hassnvr's test: G1 (sensor ⇒ event with
picture), K12 (sensor "unavailable", e.g. when the NUC is off ⇒ no event, recording goes on).

## Part 2 – smoke test on the NUC
See `smoke_prod.md`.

## Change log of the test
- 2026-12-28: first version (NA–ND), detector 0.6.2.
- 2026-12-29: the spec, smoke test and test descriptions are in English; rule that Claude iterates until all pass.
