# hassnvr-AIdetektor

Lokal AI-detektor til [hassnvr](https://github.com/taugusti/hassnvr). Den kører på Windows-hosten (Intel NUC) og ikke i
Home Assistant-VM'en, så den kan bruge NUC'ens Intel-grafik via OpenVINO.

```
kameraer (substreams, RTSP) ──► YOLO11 (OpenVINO, GPU) ──► sporing + bevægelseskrav ──► MQTT ──► Home Assistant
                                                                       │                      binary_sensor.hassnvr_aidetektor_<kamera>_<gruppe>
                                                                       └─► billede af hændelsen i D:\nvr\aidetektor  (= /media/nvr/aidetektor i HA)
MCP-server (http://<nuc>:8765/mcp, Bearer-token) ──► status, indstillinger, billeder, test-detektion
```

* **Grupper:** `person`, `vehicle` (cykel, bil, motorcykel, bus, lastbil), `animal` (hund, hest, får, ko, bjørn), `small_animal` (kat).
  Rådyr findes ikke som klasse i COCO-modellen; de bliver typisk fanget som en af dyreklasserne eller misset.
* **Bevægelseskrav:** et objekt giver først hændelse, når det er set i `min_hits` billeder og har flyttet sig mere end
  `move_rel` × sin egen størrelse. Parkerede biler giver derfor ingen hændelse, men en parkeret bil der kører væk gør.
* **Hændelse slutter** `hold_seconds` efter sidste bevægelse.
* **Udelukkelseszoner:** polygoner i 0..1-koordinater; et objekt hvis fodpunkt (midt på boksens bund) ligger i en zone ignoreres.

## Installation (som administrator på NUC'en)

```powershell
irm https://raw.githubusercontent.com/taugusti/hassnvr-AIdetektor/main/scripts/install.ps1 -OutFile $env:TEMP\install.ps1
powershell -ExecutionPolicy Bypass -File $env:TEMP\install.ps1
powershell -ExecutionPolicy Bypass -File C:\hassnvr-aidetektor\scripts\setup-secrets.ps1   # kodeord til kameraer og MQTT
```

Kræver Python 3.12 i `C:\Program Files\Python312`. Install-scriptet bruges også til opdatering; `config.yaml` og
`secrets.json` røres ikke. Detektoren kører som planlagt opgave `hassnvr-aidetektor` (SYSTEM, ved opstart, genstartes ved fejl).

Filer i `C:\hassnvr-aidetektor`: `config.yaml` (indstillinger, kan ændres via MCP), `secrets.json` (kodeord + MCP-token,
kun SYSTEM/Administrators), `events.jsonl`, `aidetektor.log`.

## MCP

`http://10.99.98.213:8765/mcp` (streamable HTTP), header `Authorization: Bearer <mcp_token fra secrets.json>`.
Firewall: kun fra 10.99.98.0/24 (IoT) og 10.99.99.0/24 (hovednet). `GET /health` svarer `ok` uden token.

Værktøjer: `status`, `get_config`, `set_camera`, `remove_camera`, `recent_events`, `event_image`, `snapshot`,
`detect_now`, `set_global`, `logs`, `restart`.

## Ydelse

`venv\Scripts\python.exe scripts\bench.py --device GPU --model models/yolo11s_openvino_model`

## Licens

Modellerne i `models/` er Ultralytics YOLO11 (AGPL-3.0), eksporteret til OpenVINO FP16, 640×640.

Målt 21/12-2026 på NUC'en (i5-1240P, grafik i UHD-tilstand pga. ét RAM-modul, inkl. Python-forbehandling):

| Model | LATENCY | THROUGHPUT |
|---|---|---|
| yolo11s | 31 billeder/s | 38 billeder/s |
| yolo11n | 71 billeder/s | 87 billeder/s |

Standard: yolo11s, THROUGHPUT, 3 billeder/s pr. kamera (8 kameraer = 24 billeder/s).
OpenVINO's automatiske batching er slået fra på GPU – den ventede op til 1 s på at fylde en batch.

## Forbindelse fra Claude-desktopappen

`scripts/mcp-bridge.ps1` er en stdio↔HTTP-bro, der kun kræver Windows PowerShell. Token læses fra miljøvariablen
`AIDETEKTOR_TOKEN` eller `token.txt` ved siden af scriptet. I `claude_desktop_config.json`:

```json
"hassnvr-aidetektor": {
  "command": "powershell.exe",
  "args": ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", "C:\\Users\\<bruger>\\Documents\\hassnvr-aidetektor\\mcp-bridge.ps1"]
}
```

## Opdatering uden remote desktop

* MCP-værktøjet `update` henter den nyeste `install.ps1` og kører den som en separat Windows-opgave
  (`hassnvr-aidetektor-job-update`, SYSTEM). Log: `jobs\update.log`, se `job_status("update")`.
* **Auto-opdatering (slået fra som standard):** hvis slået til, hver dag kl. 04:30 sammenlignes `installed_commit.txt` med nyeste commit på `main`;
  er der en ny, opdateres der. Slås fra/til eller flyttes med MCP-værktøjet `auto_update`.
* `run_script(name)` kører et af detektorens egne scripts i `scripts\` (fx `export-megadetector`) på samme måde.

## MegaDetector (dyr)

`run_script("export-megadetector")` henter MegaDetector v6 fra zenodo og eksporterer til OpenVINO i `models\`.
Slå til med `set_global(wildlife_model="models/mdv6_yolov9c_640_openvino_model")` + `restart`, og
`set_camera(<kamera>, {"wildlife": true})` på de kameraer, hvor dyr er vigtige. `detect_image` tester et billede.
