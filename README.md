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
- [x] Replay with plate overlays burned onto saved clips
- [x] Benchmark screen — per-run timing graphs, models and settings snapshots
- [x] MQTT integration for Home Assistant
- [x] Retention cleanup for events, plate events, metrics and media
- [x] Local/LAN web UI — Events, Registered Plates, Settings, Debugging and Logs

### Next up

- [ ] **Security: reject plates held by a person** — require a detected vehicle to overlap the plate box before accepting a read
- [ ] **Security: reject fake plates** — minimum OCR confidence gate plus plate text validation (charset, length, repeated characters)
- [ ] Flag duplicate reads across events to detect spoofing attempts
- [ ] Zone polygons for continuous mode (ROI-based motion and vehicle filtering)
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

- **Left column**: chronological event list with camera, zone and a plate badge. Filter by all events, events with plates, registered plates or a specific plate.
- **Middle column**: event details — models used, settings snapshot, event metadata and the detected plates for that event. Clicking a plate selects it.
- **Right column**: replay video and a snapshot preview of the selected plate.
- The status badge at the top shows whether detection is currently running.

Continuous events are named `continuous-<camera>-<timestamp>`; Frigate events keep their Frigate event IDs.

## Registered Plates screen

- Shows every registered plate with owner, brand, model and last-seen time.
- Use **Register New Plate** to add one, **Edit** to change it, or **Delete** to remove it.
- The toggle enables or disables a plate — only enabled plates are published to MQTT.
- Fuzzy matching is used when a detection is compared against this list, so small OCR differences can still match a registered plate.

## Live Logs screen

- Streams the application log with colour-coded levels.
- Filter by `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`.
- Pause/resume the stream with the toolbar button.
- The same output is available over HTTP at `/logs`.

## MQTT integration

Results are published as Home Assistant discovery entities under `discovery_topic` (default `homeassistant`):

- **Binary sensors** — `Detected` and `Trigger Zone Reached`; `Detected` auto-resets to off after `binary_sensor_reset_in_sec`.
- **Sensors** — one per field: detected plate, registered plate, confidence, fuzzy score, camera name, zone/direction metadata, owner, brand, model and timestamps.
- **Camera** — a snapshot entity (`snapshot`) fed from the saved plate image.

Only results for **enabled registered plates** are published. Test/debug runs never publish, even though they use the real pipeline.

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
| `overlay_replays` | `true` | Burn plate overlays onto saved replays after detection. |
| `preload_models` | `true` | Download models at startup. Cached models are skipped. |

### Continuous mode

| Setting | Default | Description |
| --- | ---: | --- |
| `continuous_motion_threshold` | `500` | Changed pixels on a 160x90 motion frame needed to trigger. Higher is less sensitive. |
| `continuous_inactivity_sec` | `3` | How recent motion must be to start a new event. |
| `continuous_event_window_sec` | `30` | Motion within this window of the last movement is one event. |
| `continuous_cooldown_sec` | `5` | Minimum time between events on the same camera. |
| `continuous_max_cameras` | `3` | Camera streams watched in parallel. Use fewer on CPU. |
| `continuous_vehicle_model` | `rf-detr-nano-384-coco` | Vehicle detector used for confirmation. |
| `continuous_sweep_interval_sec` | `0` | Optional parked-car sweep; `0` disables it. |

### Frigate and MQTT

| Setting | Default | Description |
| --- | ---: | --- |
| `frigate_host` / `frigate_port` | `localhost` / `5000` | Frigate server. |
| `frigate_mqtt_topic` | `frigate` | Topic Frigate publishes events to. |
| `mqtt_server` / `mqtt_port` | `localhost` / `1883` | Broker used to publish results. |
| `mqtt_auth_enabled` | `false` | Enable MQTT username/password. |
| `frigate_auth_enabled` | `false` | Enable when Frigate or a reverse proxy requires auth. |
| `discovery_topic` | `homeassistant` | Base topic for trigger results. |

### Cameras

Each camera entry supports:

| Field | Description |
| --- | --- |
| `name` | Camera name; must match Frigate in Frigate mode. |
| `rtsp_url` | Stream used by this camera in continuous mode. Prefer an RTSP relay such as go2rtc over a direct camera stream. |
| `enabled` | Enable or disable the camera. |
| `zones` | Frigate zone names to monitor; empty means whole frame. |
| `trigger_zones` | Zones that drive a Home Assistant binary sensor. |
| `first_zone` / `last_zone` | Entry/exit zones used for travel direction. |

### Retention, logging and server

| Setting | Default | Description |
| --- | ---: | --- |
| `days_to_keep_media` | `7` | Delete events, plate events, metrics and media older than this. |
| `schedular_interval_in_minutes` | `60` | Minutes between cleanup runs. |
| `server_port` | `5556` | Web UI/API port. |
| `logger_level` | `INFO` | Log verbosity. |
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

## Publishing images to GitHub Container Registry

The flow is: **feature branch → pre-release image; merge to `main` → release image**. The version is always read from the project (`modules/version.py`).

### 1. Work on a feature branch

Pushing to any `feature/**` branch publishes a pre-release image (`.github/workflows/docker-prerelease.yml`):

- `ghcr.io/lanten111/platebook:<version>-<branch>` (for example `1.0.0-branch-name`)
- `ghcr.io/lanten111/platebook:prerelease`

It never touches `:latest`, so stable users are unaffected.

### 2. Merge to `main` for a release

Merging to `main` triggers the release workflow (`.github/workflows/docker-publish.yml`), which publishes:

- `ghcr.io/lanten111/platebook:<version>` (from `modules/version.py`)
- `ghcr.io/lanten111/platebook:latest`

Before merging, bump the version in `modules/version.py` so the release image is tagged correctly.

Optionally, exact version tags (`v1.0.0`) also trigger the stable workflow and publish `:<version>` + `:latest`.

### Tests

Pushes to `main`, `release/**` branches and pull requests run the test suite and build the image without publishing (`.github/workflows/docker-build.yml`).

### Manual push from the repository root

```sh
echo "<GITHUB_PAT>" | docker login ghcr.io -u lanten111 --password-stdin
docker build -f .docker/Dockerfile -t ghcr.io/lanten111/platebook:1.0.0 .
docker push ghcr.io/lanten111/platebook:1.0.0
docker tag ghcr.io/lanten111/platebook:1.0.0 ghcr.io/lanten111/platebook:latest
docker push ghcr.io/lanten111/platebook:latest
```

The token needs the `write:packages` and `workflow` scopes.

## Model downloads

By default (`preload_models: true`) the app downloads the configured plate detector, OCR and vehicle detector models at startup, so detection never waits on a download. You can disable this in Settings and trigger a manual prefetch with **Download models now**.

CUDA/GPU support is currently disabled; inference runs on CPU.
