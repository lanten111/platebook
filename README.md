# PlateBook

PlateBook is a license plate recognition system that processes RTSP streams (or Frigate events) with [Fast-ALPR](https://pypi.org/project/fast-alpr/), stores detections in SQLite, and publishes results over MQTT for Home Assistant.

Version: **1.0.0**

## Why I built it

I wrote this for myself first. I wanted plate recognition that worked reliably with my setup, but Frigate's plate recognition did not work well for me. So I started with a small Python script to process my own camera feeds, and it gradually turned into this. I am putting it out there in case anyone else finds a use for it.

## Modes

- **Frigate mode** (default): subscribes to Frigate events over MQTT and processes only while an event is active. Zones come from Frigate event metadata.
- **Continuous mode**: for setups **without Frigate**. It watches RTSP cameras directly, gated by motion and a vehicle detector — no Frigate required. Configure `continuous_*` settings in Settings. If you run Frigate, prefer Frigate mode.

> **Warning:** Continuous mode keeps decoding your cameras and runs the vehicle detector, which uses a noticeable amount of CPU — especially with more than one camera. It is best used with **one camera** on a **low-resolution stream** (for example a substream at 720p or lower). If you already run Frigate, use Frigate mode unless you specifically need the standalone setup.

## Features

### Current

- [x] Frigate mode — subscribe to Frigate events, publish recognised plates to MQTT
- [x] Continuous mode — watch RTSP cameras directly without Frigate, gated by motion and vehicle detection
- [x] Registered plates — manage owners, brands and models from the web UI
- [x] Guest plates — temporary registrations that disable or delete themselves when they expire
- [x] Polygon zones (continuous mode) — draw detection, trigger and entry/exit zones on a still frame
- [x] Detection destination — publish to MQTT or POST to a webhook
- [x] Replay with plate overlays burned onto saved clips
- [x] Benchmark screen — per-run timing graphs, models and settings snapshots
- [x] MQTT integration for Home Assistant
- [x] Retention cleanup for events, plate events, metrics and media
- [x] Local/LAN web UI — Events, Registered Plates, Settings, Debugging and Logs

### Next up

- [ ] **Security: reject plates held by a person** — require a detected vehicle to overlap the plate box before accepting a read
- [ ] **Security: reject fake plates** — minimum OCR confidence gate plus plate text validation (charset, length, repeated characters)
- [ ] Flag duplicate reads across events to detect spoofing attempts
- [ ] Suspend vehicle detection while plate detection is running, then resume
- [ ] Optional authentication for the web UI

## Security

> PlateBook is a local/LAN-only tool. There is **no authentication, HTTPS or user management**, so anyone on your network can open the UI, read plate history or trigger runs. Do not expose it to the public internet.

Plate recognition on its own can be spoofed. These are known risks and what the project does (or does not yet) protect against.

### Plate held by a person

A person can physically hold a plate in front of the camera without a vehicle nearby, and PlateBook will happily read it. There is currently **no check** that a detected plate overlaps a real vehicle.

**Mitigation options:**
- Only trigger automations for **registered plates** — unregistered reads are still logged but never published.
- Place cameras so plates cannot be presented without a vehicle in frame.
- Review suspicious events manually before acting on them.

### Fake / spoofed plate

A plate can be copied, printed or displayed on a screen. Current validation is based on OCR confidence and fuzzy matching only, so a convincing fake plate text can still pass.

**Mitigation options:**
- Tune `fuzzy_match` higher to demand stronger matches.
- Treat published MQTT events as advisory, not authoritative — confirm physically before opening gates or doors.
- Review replay footage for each critical event.

Both risks are tracked under **Features → Next up** as planned checks.

## Credits

PlateBook stands on the shoulders of these projects:

- [Fast-ALPR](https://pypi.org/project/fast-alpr/) — plate detection and OCR, the core of the application
- [Frigate](https://frigate.video/) — event source and zone definitions in Frigate mode
- [OpenCV](https://opencv.org/) — video processing, motion detection and replay overlays
- [ONNX Runtime](https://onnxruntime.ai/) — model inference
- [Eclipse Paho](https://eclipse.dev/paho/) — MQTT messaging
- [Flask](https://flask.palletsprojects.com/) — web UI and API
- [HTMX](https://htmx.org/) and [Alpine.js](https://alpinejs.dev/) — frontend interactions
- [Home Assistant](https://www.home-assistant.io/) — the MQTT consumer this was built for

This is my first Python project and it is still evolving. Feedback and contributions are welcome.

## Project layout

- `main.py` — entrypoint; starts the API, Frigate receiver or continuous watcher depending on `detection_mode`.
- `modules/api/` — Flask server, templates and static assets for the web UI.
- `modules/detection/` — the shared plate-recognition pipeline.
- `modules/continuous/` — RTSP watcher, motion gate and vehicle gate.
- `modules/frigate/` — Frigate MQTT event handling.
- `modules/mqtt/` — MQTT receiver (Frigate events) and sender (Home Assistant entities).
- `modules/services/` — event, plate-event and registered-plate services.
- `modules/replay/` — overlay burning for saved replays.
- `modules/benchmark/` — debug clip benchmarking.
- `platebook/` — shared core: schemas, queries, metrics store, runtime timing/memory helpers and video utilities.
- `tests/` — pytest suite.

## How it works

1. Frames are captured from the configured RTSP stream, or from a Frigate event clip.
2. Each processed frame is passed through Fast-ALPR to locate and read license plates.
3. If a plate is registered and allowed by the configured zones, a message is published to MQTT with confidence, plate details and zone information.
4. Results, clips and snapshots are stored under `config/` and shown in the web UI.
5. Registered plates (owner, brand, model) are managed from the web UI.
6. Per-event benchmark metrics are stored in `config/metrics.db` and shown on Events/Debugging screens.

## Debugging screen

![Debugging screen](docs/screenshots/debug.png)

The Debugging screen lets you benchmark a clip and inspect what the pipeline actually did.

### Run Debug toolbar (bottom)

- Choose a video file.
- Pick the mode: **License plate recognition** or **Car detection**.
- Tune the run: frame skip, resize factor, detector, OCR model and vehicle detector model.
- Press **Run**. Live logs appear while the clip is processing.
- These settings apply to that run and are stored in its benchmark record, so the results always show what the run actually used.

### Left panel

- **Debug Runs**: history of previous runs. Click one to load its results.
- **Detected Plates**: plates found in the selected run. Click a plate to preview its snapshot on the right.

### Middle panel

- **Benchmark**: what the run used and how fast it was.
  - Models — plate detector, OCR and vehicle detector used by that run.
  - Settings Snapshot — frame skip, resize factor, fuzzy match, timeout, mode, overlays, camera limits.
  - Response times — realtime budget, measured processing time, decode time, predict time, plate detector and OCR times.
  - Graphs — per-stage bars against the realtime budget.
  - Recognition Quality — OCR accuracy, matched registered plates, distinct reads and frame counts.
- A badge shows whether the run was faster than realtime, for example `1.3x realtime`.

### Right panel

- **Replay** — the processed clip.
- Below the replay, the selected detected plate is shown as a snapshot preview.

Runs are stored in `metrics.db`, so benchmark history survives restarts.

## Events screen

![Events screen](docs/screenshots/events.png)

- **Left column**: chronological event list with camera, zone and a plate badge. Filter by all events, events with plates, registered plates or a specific plate.
- **Middle column**: event details — models used, settings snapshot, event metadata (including travel direction) and the detected plates for that event. Clicking a plate selects it.
- **Right column**: replay video and a snapshot preview of the selected plate.
- The status badge at the top shows whether detection is currently running.

Continuous events are named `continuous-<camera>-<timestamp>`; Frigate events keep their Frigate event IDs.

## Registered Plates screen

![Registered Plates screen](docs/screenshots/registered-plates.png)

- Shows every registered plate with owner, brand, model and last-seen time.
- Use **Register New Plate** to add one, **Edit** to change it, or **Delete** to remove it.
- The toggle enables or disables a plate — only enabled plates are published to MQTT.
- Fuzzy matching is used when a detection is compared against this list, so small OCR differences can still match a registered plate.

### Guest plates

Guest plates are temporary registrations for visitors:

- Tick **Guest** when registering a plate and choose how many hours it stays valid.
- Toggling a guest plate back **on** asks for a fresh duration and restarts the countdown — without it, the old (already expired) window would be re-applied and the plate disabled again immediately. A guest whose window is still valid keeps its remaining time when enabled.
- While valid, a guest plate behaves like any other: fuzzy matching, MQTT/webhook notifications and vehicle details all apply.
- When its expiry time passes, the scheduler **disables** it (default) or **deletes** it — configured with `guest_plate_expiry_action`.
- Guest plates show a *Guest* badge and their **Expires** timestamp in the grid.

| Setting | Default | Description |
| --- | ---: | --- |
| `guest_plate_expiry_hours` | `24` | Default validity in hours for new guest plates. |
| `guest_plate_expiry_action` | `disable` | What happens at expiry: `disable` keeps the record but stops notifications, `delete` removes it. |

## Live Logs screen

- Streams the application log with colour-coded levels.
- Filter by `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`.
- Pause/resume the stream with the toolbar button.
- The same output is available over HTTP at `/logs`.

## MQTT integration

Results are published as Home Assistant discovery entities under `discovery_topic` (default `homeassistant`):

- **Binary sensor** — `Detected`; auto-resets to off after `binary_sensor_reset_in_sec`.
- **Sensors** — one per field: detected plate, registered plate, confidence, fuzzy score, camera name, zone/direction metadata, owner, brand, model and timestamps.
- **Camera** — a snapshot entity (`snapshot`) fed from the saved plate image.

Only results for **enabled registered plates** are published. Test/debug runs never publish, even though they use the real pipeline.

Alternatively, set **Detection destination** to `webhook` and the same payload is POSTed as JSON to your `webhook_url` instead of MQTT (see [Detection destination](#detection-destination)).

## Settings reference

These are the settings exposed in the web UI under **Settings**; they are saved to `config.yml`. Internal paths, table names and other advanced keys are not shown here.

### Detection

| Setting | Default | Description |
| --- | ---: | --- |
| `detection_mode` | `frigate` | `frigate` (recommended, lower CPU) or `continuous`. |
| `frame_skip` | `5` | Process every Nth frame. Higher values reduce CPU but can miss fast plates. |
| `detection_resize_factor` | `1.0` | Frame scale before detection. **Recommended: 1.0** — reducing resolution makes inference cheaper but adds CPU-heavy resizing work, so it is often slower overall on CPU. Benchmark before lowering it. |
| `detection_timeout_in_sec` | `120` | Maximum time spent on a single event. |
| `fuzzy_match` | `0.9` | Minimum OCR match score used to accept a plate read. |
| `objects` | `car`, `motorcycle`, `bus` | Object classes to recognise. |

### Continuous mode

| Setting | Default | Description |
| --- | ---: | --- |
| `continuous_motion_threshold` | `150` | Changed pixels on a 160x90 motion frame needed to arm detection. Keep it just above the camera's noise floor; higher is less sensitive. |
| `continuous_vehicle_confidence` | `0.5` | Minimum detector confidence to confirm motion was a vehicle. Lower it (e.g. `0.3`) when cars drive by unconfirmed. |
| `continuous_vehicle_model` | `rf-detr-nano-384-coco` | Vehicle detector used for confirmation. |
| `continuous_event_window_sec` | `30` | MAXIMUM episode length. The episode also ends early when the vehicle model stops seeing the car (e.g. it left the frame). The next trigger starts a new event. |
| `continuous_retrigger_sec` | `60` | After an identified plate, this camera won't start a new episode for this long (stops a parked car from spamming events). The same car parked in the same spot stays filtered afterwards. |

### Frigate and MQTT

| Setting | Default | Description |
| --- | ---: | --- |
| `frigate_host` / `frigate_port` | `localhost` / `5000` | Frigate server. |
| `frigate_mqtt_topic` | `frigate` | Topic Frigate publishes events to. |
| `mqtt_server` / `mqtt_port` | `localhost` / `1883` | Broker used to publish results. |
| `mqtt_auth_enabled` | `false` | Enable MQTT username/password. |
| `frigate_auth_enabled` | `false` | Enable when Frigate or a reverse proxy requires auth. |
| `discovery_topic` | `homeassistant` | Base topic for trigger results. |

### Detection destination

Matched plates are dispatched to exactly one destination:

| Setting | Default | Description |
| --- | ---: | --- |
| `destination_type` | `mqtt` | `mqtt` or `webhook`. |
| `webhook_url` | — | HTTP(S) endpoint that receives a JSON POST of the detection payload when `webhook` is selected. |
| `mqtt_use_frigate` | `true` | Publish through the same broker Frigate uses. |
| `mqtt_destination_server` / `mqtt_destination_port` | `localhost` / `1883` | Separate broker used when `mqtt_use_frigate` is off. |
| `mqtt_destination_auth_enabled` | `false` | Enable credentials for the destination broker. |
| `mqtt_destination_username` / `mqtt_destination_password` | — | Credentials for the destination broker. |

Notes:

- The MQTT message and the webhook JSON body carry the same fields: detected/matched plate, confidence, fuzzy score, direction, zones, timestamps and the Home Assistant device context.
- Only matched, **enabled** plates are dispatched — unknown plates never trigger a notification.
- The webhook POST times out after 5 seconds and failures are logged, never retried.

### Cameras

![Settings screen](docs/screenshots/settings.png)

Each camera entry supports:

| Field | Description |
| --- | --- |
| `name` | Camera name; must match Frigate in Frigate mode. |
| `rtsp_url` | Stream used by this camera in continuous mode. Prefer an RTSP relay such as go2rtc over a direct camera stream. |
| `enabled` | Enable or disable the camera. |
| `zones` | In Frigate mode: Frigate zone names to monitor (empty means whole frame). In continuous mode: the detection area — polygon zones drawn here filter what gets detected. |
| `first_zone` / `last_zone` | Travel-direction markers. Zones run from the house outwards: `first_zone` is the zone at the gate, `last_zone` the one at the street. |

### Polygon zones (continuous mode)

In continuous mode, zones are polygons you draw on a still frame of the camera.
Each zone is just a **named polygon** — what it does comes from which camera
field references its name:

| Referenced in | Zone function |
| --- | --- |
| `zones` | Detection area — vehicles and plate reads whose box anchor falls outside these polygons are ignored. |
| `first_zone` | Gate-side marker (house end) for travel direction. |
| `last_zone` | Street-side marker for travel direction. |

A zone referenced by no field is inert.

Drawing a zone:

1. Set the **Detection mode** to *Continuous*.
2. In **Settings → Cameras**, press **Add zone** next to the field you want to wire. The editor opens on a still frame — click to add points, drag to move them, right-click to remove (3+ points needed).
3. The name is fixed when adding (`Zone 1`, `Trigger zone`, `First zone`, `Last zone`) and written into the field for you. Press **Edit zone** later to retype the name — renaming updates the field automatically, and **Delete** removes the polygon and clears the field.
4. Save the configuration. Polygons are stored per camera and survive restarts.

Behaviour:

- Vehicle detections and plate reads are filtered by the box **anchor** (bottom-centre of the bounding box) sitting inside the include zones.
- Every crossing of a named polygon is recorded per event in a zone sequence.
- Travel direction in continuous mode comes from the order of the `first_zone`/`last_zone` crossings in that sequence — see [Direction detection](#direction-detection).

### Direction detection

Zones run **from the house outwards** — the first zone is at the gate, the last
zone at the street. Direction is derived from the camera's first/last zones:

| Field | Description |
| --- | --- |
| `first_zone` | Zone at the gate — where an arriving vehicle ends up (house end). |
| `last_zone` | Zone at the street — where an arriving vehicle comes from. |

How it resolves:

- Continuous mode: the crossing **order** decides — street (`last_zone`) crossed before gate (`first_zone`) → `entering`; the reverse → `exiting`.
- Frigate mode: the street zone (`last_zone`) in the event's entered zones → `entering`; the gate zone (`first_zone`) → `exiting`.
- Only the street zone seen → `entering`; only the gate zone seen → `exiting`.
- both zones configured but neither entered → `unknown`
- neither zone configured → no direction is stored or published

Setup:

1. In Frigate, create the zones you want to use for direction.
2. In **Settings → Cameras**, set `first_zone` and `last_zone` to those exact zone names (case-sensitive).
3. The resolved direction is stored on the plate event, shown in **Event Details → Direction**, and published to Home Assistant as a sensor.

Direction source per mode:

- **Frigate mode** — direction comes from Frigate's `entered_zones` compared against `first_zone`/`last_zone`.
- **Continuous mode** — Frigate zone metadata does not exist, so direction comes from the order of polygon crossings: the camera's `first_zone`/`last_zone` polygons (see [Polygon zones](#polygon-zones-continuous-mode)) are matched against the sequence of zones a vehicle was seen in.

### Retention, logging and server

| Setting | Default | Description |
| --- | ---: | --- |
| `days_to_keep_media` | `7` | Delete events, plate events, metrics and media older than this. |
| `schedular_interval_in_minutes` | `60` | Minutes between cleanup runs. |
| `server_port` | `5556` | Web UI/API port. |
| `logger_level` | `INFO` | Log verbosity. Applies immediately. |
| `log_file_path` | `plate_recogniser.log` | Log file location (inside the config dir). The log viewer reads it, so history survives restarts. |
| `log_max_mb` | `10` | Rotate the log file when it grows past this size (MB). `0` = keep appending forever. |
| `log_backups` | `3` | How many rotated log files to keep on disk. |
| `log_timings` | `false` | Write processing timings to the timing log. |
| `binary_sensor_reset_in_sec` | `30` | Seconds before Home Assistant binary sensors reset. |

### Models

| Setting | Default | Description |
| --- | --- | --- |
| `fast_alpr.plate_detector_model` | `yolo-v9-t-640-license-plate-end2end` | Locates plates in frames. |
| `fast_alpr.ocr_model` | `cct-s-v2-global-model` | Reads plate characters. |
| `continuous_vehicle_model` | `rf-detr-nano-384-coco` | Vehicle detector for continuous mode. |

## Docker installation

### Prerequisites

- Docker with Compose v2
- An RTSP camera stream
- An MQTT broker (for Home Assistant publishing)
- Frigate only if you want to use Frigate mode

### 1. Create the Compose file

Create `docker-compose.yml` (location is up to you) with the content below:

```yaml
services:
  platebook:
    image: ghcr.io/lanten111/platebook:1.0.0
    container_name: platebook
    ports:
      - "5556:5556"
    volumes:
      - /docker/platebook/config:/config
      - plate_models:/root/.cache
    restart: unless-stopped
volumes:
  plate_models:
```

### 2. Prepare the config directory

The Compose file mounts `/docker/platebook/config` into the container at `/config`. Create that directory on the host:

```sh
sudo mkdir -p /docker/platebook/config
sudo chown -R "$USER:$USER" /docker/platebook/config
```

PlateBook creates `config.yml` inside it on first start. You do not need to copy or hand-edit the file — open the web UI and use **Settings** to configure Frigate/MQTT, cameras, zones, detection mode and retention.

> **Warning (Frigate mode):** Camera names and zones must exist in Frigate and match exactly, including casing. If PlateBook is not already matching them, events will be ignored. The `rtsp_url` must also point to the same camera you configured in Frigate, otherwise the processed stream will not correspond to Frigate's event.
>
> **Recommended:** Avoid pointing PlateBook at a direct camera RTSP stream, especially in Frigate mode. Cameras limit simultaneous connections, and a second consumer can interfere with Frigate or stall your stream. Use an RTSP relay such as Frigate's built-in **go2rtc** and give PlateBook its own relay URL.

Zones are names that must match Frigate zone names in Frigate mode. If no zones are configured, the whole frame is processed.

### 3. Start the container

The provided Compose file uses the published image:

```sh
cd .docker
docker compose up -d
```

To build locally instead, add a `build` section to the service:

```yaml
build:
  context: ..
  dockerfile: .docker/Dockerfile
```

then run:

```sh
docker compose up -d --build
```

### 4. Open the UI

```text
http://<docker-host>:5556
```

The UI exposes Events, Registered Plates, Settings, Debugging and Logs. Settings changes that need a restart are marked with a red asterisk once changed.

### 5. Verify and troubleshoot

```sh
docker logs -f platebook
docker compose restart
```

The log endpoint is also available at `http://<docker-host>:5556/logs`.

### 6. Persistence and upgrades

The config volume holds `platebook.db`, `metrics.db`, clips, snapshots and replay overlays — back it up before upgrades. The named `plate_models` volume persists downloaded models at `/root/.cache`, so startup preload only downloads each model once.

To upgrade:

```sh
git pull
cd .docker
docker compose pull
docker compose up -d
```

## Model downloads

The app downloads the configured plate detector, OCR and vehicle detector models at startup, so detection never waits on a download. Use **Download models now** in Settings to refresh them manually.

CUDA/GPU support is currently disabled; inference runs on CPU.
