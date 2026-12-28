# hassnvr-AIdetektor – accepttest (specifikation)

Accepttest for AI-detektoren på NUC'en (YOLO/OpenVINO → sporing → MQTT til Home Assistant, plus MCP-serveren som
Claude bruger). Hvert punkt har et ID (fx **NB1**), som går igen i testkoden og i rapporten. Bogstavet N skiller dem
fra hassnvr's egne punkter (A–L i hassnvr-repoets `tests/acceptance/SPEC.md`).

**Regler** (samme som for hassnvr)
- Køres før hver ny version af detektoren (del 1, lokalt) og efter hver opdatering på NUC'en (del 2, røgtest).
- Ny eller ændret funktion ⇒ nye/rettede punkter her **og** i testkoden i samme version.
- **[auto]** testes automatisk, **[manuel]** tjekkes af en person/Claude på NUC'en, **[planlagt]** ikke lavet endnu.

## Sådan køres testen

```
tests/acceptance/run.sh          # del 1, ca. 2 min (Linux; første gang hentes mediamtx og testbillederne)
```
Rapport: `tests/acceptance/out/report.md` (+ detektorens log). Del 2: `tests/acceptance/smoke_prod.md`.

## Testmiljø (del 1)

| Del | I testen |
|---|---|
| Detektoren | Den rigtige (`python -m aidetektor`) med den rigtige model (yolo11s, OpenVINO) – men på **CPU** i stedet for NUC'ens grafik |
| Kameraer | RTSP-server (mediamtx) med testvideoer i realtid. Videoerne er lavet af rigtige fotos (Ultralytics' eksempelbilleder `bus.jpg`/`zidane.jpg` fra PyPI): en person og en bus klippes ud og flyttes hen over en baggrund |
| Home Assistant | En MQTT-broker (amqtt); testen læser alle beskeder, som Home Assistant ville modtage dem |
| Claude | En MCP-klient med Bearer-token, ligesom Claude-appen bruger detektoren |

Testkameraer (hold_seconds 5 s i testen, ellers standardindstillinger):

| Kamera | Grupper | Ser fra start |
|---|---|---|
| gang | person, animal | tomt billede (testen sender en person igennem) |
| vej | vehicle | tomt billede (testen sender en bus forbi) |
| parkering | person, vehicle | holdende bus med stillestående personer – hele tiden |
| zone | person | en person der går frem og tilbage i venstre side, som er udelukkelseszone |
| ude | person | intet – kameraet er offline |

## Del 1 – lokal accepttest

### NA. Opstart, adgang og MQTT
- **NA1** [auto] `/health` svarer "ok" uden token.
- **NA2** [auto] MCP uden token eller med forkert token afvises (401); med token svarer den.
- **NA3** [auto] Alle MCP-værktøjer findes.
- **NA4** [auto] `status`: version, model, enhed, inferenstid; kameraerne forbundet, Ude offline.
- **NA5** [auto] MQTT forbundet, "online", og Home Assistant-discovery for hvert kamera og hver gruppe med det rigtige
  entitets-id `binary_sensor.hassnvr_aidetektor_<kamera>_<gruppe>`.

### NB. Detektering
- **NB1** [auto] En person der går gennem billedet giver én person-hændelse (ikke flere for samme besøg); MQTT går ON
  med hændelsens id og billede i attributterne og OFF igen hold_seconds efter sidste bevægelse.
- **NB2** [auto] Holdende bus og stillestående personer findes af modellen, men giver ingen hændelse.
- **NB3** [auto] Tomt billede giver hverken detektioner eller hændelser.
- **NB4** [auto] En bus der kører forbi giver en køretøjs-hændelse.
- **NB5** [auto] Kun kameraets egne grupper: personerne i bussen giver ingen hændelse på et kamera der kun ser efter
  køretøjer.
- **NB6** [auto] Udelukkelseszone: en person der kun går inde i zonen ses af modellen, men giver ingen hændelse.
- **NB7** [auto] Hændelsesbilledet gemmes med kasser i billedmappen (`D:\nvr\aidetektor` = `/media/nvr/aidetektor`),
  og hændelsen står i `events.jsonl`.
- **NB8** [auto] Et kamera der går offline vises som ikke forbundet og forbinder selv igen, når det er tilbage.
- **NB9** [auto] Kameraernes kodeord står aldrig i loggen.
- **NB10** [manuel] Dyr: MegaDetector (wildlife) og spor-billedet ("først/nu") – kræver rigtige dyrebilleder/model.

### NC. MCP-værktøjerne
- **NC1** [auto] `get_config` viser indstillingerne, aldrig kodeord eller token (heller ikke `status`).
- **NC2** [auto] `set_camera` afviser ukendte felter, ukendte grupper og et nyt kamera uden adresse.
- **NC3** [auto] `set_camera` opretter et kamera: gemmes i config.yaml, forbindes, får MQTT-entiteter og giver hændelser.
- **NC4** [auto] `set_camera` ændrer et kamera med det samme (min_score 0.99 ⇒ ingen hændelse).
- **NC5** [auto] `remove_camera` fjerner kameraet fra indstillinger, status og Home Assistant (tom discovery).
- **NC6** [auto] `recent_events`: nyeste først, filtrering på kamera og antal.
- **NC7** [auto] `event_image` giver billedet; ukendt id og forsøg på at læse filer udenfor billedmappen giver en besked.
- **NC8** [auto] `snapshot` giver det nyeste billede i den ønskede bredde; offline kamera giver en besked.
- **NC9** [auto] `detect_image` på et uploadet billede finder bussen og personerne; ugyldigt billede og manglende
  wildlife-model giver en besked.
- **NC10** [auto] `set_global` gemmer og siger, at genstart er nødvendig.
- **NC11** [auto] `logs` giver de nyeste linjer og kan filtrere.
- **NC12** [manuel] `restart`, `update`, `auto_update`, `run_script`, `job_status` – bruger Windows' planlagte opgaver
  og kan kun prøves på NUC'en (røgtest L-N4).

### ND. Robusthed
- **ND1** [auto] Genstartes MQTT-brokeren (fx når Home Assistant genstarter), forbinder detektoren selv igen og
  genudgiver status og alle entiteter.
- **ND2** [auto] Genstart af detektoren: Home Assistant får "offline" imens, og hændelserne er der stadig bagefter.
- **ND3** [auto] Ingen Python-fejl (Traceback) i detektorens log.

### Samspil med hassnvr
Detektorens sensorer er almindelige HA-sensorer for hassnvr. Det dækkes i hassnvr's test: G1 (sensor ⇒ hændelse med
billede), K12 (sensor "unavailable", fx når NUC'en er slukket ⇒ ingen hændelse, optagelsen fortsætter).

## Del 2 – røgtest på NUC'en
Se `smoke_prod.md`.

## Ændringslog for testen
- 2026-12-28: første version (NA–ND), detektor 0.6.2.
