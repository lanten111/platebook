import json
import os
import shutil
import sys
import tempfile
import threading
import time
import typing
from datetime import datetime, timedelta

from fast_plate_ocr.inference.hub import OcrModel
from open_image_models.detection.core.hub import PlateDetectorModel
from flask import Flask, send_file, jsonify, render_template, request, abort, Response
from werkzeug.serving import make_server

from modules.configuration.settings import get_yaml_config, config_to_dict, save_yaml_config, apply_config_updates
from modules.camera.frames import CameraFrameProvider
from modules.status.detection import get_detection_status
from platebook.video.helpers import similar_plate_text
from platebook.logger import setup_logger, get_recent_logs, set_global_level
from platebook.metrics.store import (
    PAGE_SIZE,
    count_metrics,
    get_metrics_for_events,
    list_metrics,
)
from modules.benchmark.video import is_allowed_file, process_uploaded_video
from platebook.runtime import cancel
from platebook.runtime import progress
from modules.model_downloader import download_configured_models

from modules.services.event_service import get_events, get_event_clip, delete_event
from modules.services.plate_event_service import (
    get_plate_events_by_event,
    get_plate_event_image,
    get_plate_event,
)
from modules.services.plates_service import (
    create_plate,
    get_plates,
    update_plate,
    delete_plate,
    guest_expiry_for_update,
)

PLATE_DETECTOR_MODELS = list(typing.get_args(PlateDetectorModel))
OCR_MODELS = list(typing.get_args(OcrModel))
VEHICLE_OBJECTS = ["car", "motorcycle", "bus", "truck", "van", "taxi", "bicycle", "license_plate"]
VEHICLE_DETECTOR_MODELS = ["rf-detr-nano-384-coco", "rf-detr-small-512-coco", "rf-detr-medium-576-coco", "rf-detr-large-704-coco"]
DEBUG_MODES = ["alpr", "car"]

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024

logger = setup_logger(__name__)

config = get_yaml_config()
http_server = None


def _group_similar_reads(plate_events):
    """Collapse similar unknown OCR variants into one representative card (best read)."""
    def _score(pe):
        try:
            return float(str(pe.get("confidence") or "0").rstrip("%"))
        except (TypeError, ValueError):
            return 0.0

    identified = [pe for pe in plate_events if pe.get("identified") == 1]
    unknown = sorted((pe for pe in plate_events if pe.get("identified") != 1), key=_score, reverse=True)

    representatives = list(identified)
    for pe in unknown:
        text = pe.get("detected_plate") or ""
        target = next(
            (r for r in representatives
             if text and r.get("detected_plate") and similar_plate_text(text, r["detected_plate"])),
            None,
        )
        if target is None:
            representatives.append(pe)
        else:
            target.setdefault("similar_reads", []).append([text, pe.get("confidence")])
    return sorted(representatives, key=_score, reverse=True)


def _prepare_plate_events(plate_events):
    if not plate_events:
        plate_events = []

    def _sort_key(x):
        try:
            conf = float(str(x.get("confidence") or "0").rstrip("%") or 0)
        except (TypeError, ValueError):
            conf = 0.0
        try:
            created = datetime.strptime(x["created_at"], "%Y-%m-%d %H:%M:%S.%f")
        except (TypeError, ValueError):
            created = datetime.min
        return (conf, created)

    for plate_event in plate_events:
        plate_event["snapshot"] = f"http://{config.server_host}:{config.server_port}/plate-events/snapshot/{plate_event['plate_event_id']}"
        plate_event.pop("id", None)
        plate = get_plates(config, plate_event.get("plate_id"))
        if isinstance(plate, list):
            plate = plate[0] if plate else None
        if plate and plate_event["identified"] == 1:
            plate_event["vehicle_brand"] = plate.get("vehicle_brand")
            plate_event["vehicle_model"] = plate.get("vehicle_model")
            plate_event["vehicle_owner"] = plate.get("vehicle_owner")
            plate_event["number"] = plate.get("number")
    if plate_events and len(plate_events) > 0:
        plate_events = sorted(plate_events, key=_sort_key, reverse=True)
        plate_events = _group_similar_reads(plate_events)
    return plate_events


def _sorted_plates():
    plates = get_plates(config)
    return sorted(
        plates,
        key=lambda x: (datetime.strptime(x["last_seen_at"], "%Y-%m-%d %H:%M:%S.%f") if x.get("last_seen_at") else datetime.min),
        reverse=True,
    )


def _prepare_events():
    """Load, enrich and sort the events shown in the Events view."""
    events = get_events(config)

    # synthetic benchmark uploads stay out of the Events view; flow-test
    # (test-trigger) events are real end-to-end runs and remain listed
    events = [e for e in events
              if not str(e.get("event_id") or "").startswith("test-upload-")]

    # map event_id -> registered plate numbers that matched it (for filtering)
    matched_plates = {}
    try:
        plates_by_id = {p["plate_id"]: str(p.get("number") or "").upper()
                        for p in get_plates(config) if p.get("plate_id")}
        for pe in get_plate_event(config) or []:
            pid = pe.get("plate_id")
            if pid and pe.get("event_id") and pid in plates_by_id:
                matched_plates.setdefault(pe["event_id"], set()).add(plates_by_id[pid])
    except Exception as e:
        logger.warning(f"Failed to build matched-plate map: {e}")

    metrics_by_event = get_metrics_for_events(config, [e.get("event_id") for e in events])

    for event in events:
        if event.get("detect_event_id"):
            event["clip"] = f"http://{config.server_host}:{config.server_port}/clip/{event['detect_event_id']}"
        event["matched_plates"] = sorted(matched_plates.get(event.get("event_id"), set()))
        event_metrics = metrics_by_event.get(event.get("event_id"))
        event["metrics"] = event_metrics
        event_type = (event_metrics or {}).get("event_type")
        if not event_type:
            event_id = str(event.get("event_id") or "")
            try:
                msg_type = (json.loads(event.get("message") or "{}") or {}).get("type")
            except (ValueError, TypeError):
                msg_type = None
            event_type = ("debug" if event_id.startswith("test-upload-")
                          else msg_type if msg_type in ("continuous", "frigate")
                          else "continuous" if event_id.startswith("continuous-") else "frigate")
        event["event_type"] = event_type
        # surface the trigger chain (continuous events store it in the message)
        try:
            msg = json.loads(event.get("message") or "{}") or {}
            if msg.get("trigger"):
                event["trigger"] = msg["trigger"]
        except (ValueError, TypeError):
            pass
        event.pop("id", None)
        event.pop("message", None)

    return sorted(
        events,
        key=lambda x: datetime.strptime(x["created_at"], "%Y-%m-%d %H:%M:%S.%f"),
        reverse=True,
    )


@app.route("/partials/events", methods=["GET"])
def get_events_partial():
    return render_template("_events_card.html", rows=_prepare_events())


def _setup_steps(config, mode=None):
    """First-run checklist steps for one detection mode.

    A fresh config points Frigate/MQTT at 'localhost' and has no cameras,
    so the landing page shows exactly what still needs configuring. Each
    step carries the Settings tab it links to.
    """
    def configured(value):
        text = str(value or "").strip().lower()
        return bool(text) and text not in ("localhost", "127.0.0.1", "none")

    mode = str(mode or getattr(config, "detection_mode", "continuous") or "continuous").strip().lower()
    # Any camera with an RTSP URL counts as configured, enabled or not —
    # the user can flip the enabled toggle once the rest of setup is done.
    has_camera = any(
        getattr(cam, "rtsp_url", None)
        for cam in (getattr(config, "cameras", None) or [])
    )
    try:
        has_plates = bool(get_plates(config))
    except Exception:
        has_plates = False
    plate_step = {
        "title": "Register a plate",
        "detail": "Add new plates → get alerts for your own car",
        "done": has_plates,
        "tab": "plates",
        "settingsTab": None,
        "required": False,
    }
    camera_step = {
        "title": "Camera stream",
        "detail": "Settings → Cameras → camera with an RTSP URL",
        "done": has_camera,
        "tab": "settings",
        "settingsTab": "cameras",
        "required": True,
    }
    mqtt_step = {
        "title": "Destination" if mode == "continuous" else "MQTT broker",
        "detail": "Settings → Connections → Detection Destination → MQTT Host",
        "done": configured(getattr(config, "mqtt_server", None)),
        "tab": "settings",
        "settingsTab": "connections",
        "required": True,
    }
    if mode == "continuous":
        steps = [camera_step]
        if str(getattr(config, "destination_type", "mqtt") or "mqtt").strip().lower() == "mqtt":
            steps.append(mqtt_step)
        steps.append(plate_step)
        return steps
    return [
        {
            "title": "Frigate host",
            "detail": "Settings → Connections → Frigate Host",
            "done": configured(getattr(config, "frigate_host", None)),
            "tab": "settings",
            "settingsTab": "connections",
            "required": True,
        },
        camera_step,
        {**mqtt_step, "detail": "Settings → Connections → Frigate MQTT Host"},
        plate_step,
    ]


def _setup_data(config):
    """Setup state for both modes so switching mode updates the checklist
    immediately without a reload."""
    mode = str(getattr(config, "detection_mode", "continuous") or "continuous").strip().lower()
    if mode not in ("frigate", "continuous"):
        mode = "continuous"
    modes = {m: _setup_steps(config, m) for m in ("frigate", "continuous")}
    return {
        "mode": mode,
        "modes": modes,
        "needsSetup": any(not s["done"] for s in modes[mode]),
    }


@app.route("/", methods=["GET"])
def get_events_api():
    events = _prepare_events()
    fast_alpr = getattr(config, "fast_alpr", None)
    from modules.version import APP_VERSION
    return render_template(
        "plates.html",
        version=APP_VERSION,
        rows=events,
        setup=_setup_data(config),
        detector_models=PLATE_DETECTOR_MODELS,
        ocr_models=OCR_MODELS,
        vehicle_detector_models=VEHICLE_DETECTOR_MODELS,
        current_detector=getattr(fast_alpr, "plate_detector_model", None),
        current_ocr=getattr(fast_alpr, "ocr_model", None),
        current_vehicle_model=getattr(config, "continuous_vehicle_model", None),
        guest_expiry_hours=getattr(config, "guest_plate_expiry_hours", 24) or 24,
        guest_expiry_action=getattr(config, "guest_plate_expiry_action", "disable") or "disable",
    )


@app.route("/api/setup", methods=["GET"])
def setup_status_api():
    """Current first-run checklist state (used after settings saves)."""
    return jsonify(_setup_data(config))


@app.route("/api/metrics", methods=["GET"])
def metrics_list_api():
    event_type = request.args.get("event_type") or None
    try:
        limit = min(max(int(request.args.get("limit", PAGE_SIZE)), 1), 200)
    except (TypeError, ValueError):
        limit = PAGE_SIZE
    try:
        offset = max(int(request.args.get("offset", 0)), 0)
    except (TypeError, ValueError):
        offset = 0
    return jsonify({
        "rows": list_metrics(config, event_type, limit, offset),
        "total": count_metrics(config, event_type),
        "limit": limit,
        "offset": offset,
    })


_system_cpu_last = {"usage_us": None, "wall_us": None}


_SYS_CPU_LAST = {"usage_us": None, "wall_us": None}


@app.after_request
def _no_cache_html(response):
    """HTML must always revalidate: after a deploy the browser must pick up
    the new markup instead of serving a stale page from cache."""
    if response.mimetype == "text/html":
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


def _cgroup_cores(root="/sys/fs/cgroup"):
    """Effective CPU cores: the cgroup quota when one is set, else all host cores."""
    try:
        with open(os.path.join(root, "cpu.max")) as fh:
            quota, period = fh.read().split()[:2]
        if quota != "max":
            return max(1, round(int(quota) / int(period)))
    except (OSError, ValueError, IndexError):
        pass
    try:
        quota = int(open(os.path.join(root, "cpu", "cpu.cfs_quota_us")).read())
        period = int(open(os.path.join(root, "cpu", "cpu.cfs_period_us")).read())
        if quota > 0:
            return max(1, round(quota / period))
    except (OSError, ValueError):
        pass
    return os.cpu_count() or 1


def _read_cgroup_cpu(root="/sys/fs/cgroup"):
    """Cumulative CPU consumption in µs from the container's cgroup, or None
    when this process is not containerized."""
    try:
        with open(os.path.join(root, "cpu.stat")) as fh:
            for line in fh:
                if line.startswith("usage_usec"):
                    return int(line.split()[1]), _cgroup_cores(root)
    except (OSError, ValueError, IndexError):
        pass
    try:  # cgroup v1
        with open(os.path.join(root, "cpu", "cpuacct.usage")) as fh:
            return int(fh.read()) // 1000, _cgroup_cores(root)
    except (OSError, ValueError):
        pass
    return None


def _read_cgroup_mem(root="/sys/fs/cgroup"):
    """(used_bytes, limit_bytes_or_None) from the container's cgroup, or None."""
    try:  # cgroup v2
        used = int(open(os.path.join(root, "memory.current")).read())
        limit = open(os.path.join(root, "memory.max")).read().strip()
        return used, (None if limit == "max" else int(limit))
    except (OSError, ValueError):
        pass
    try:  # cgroup v1
        used = int(open(os.path.join(root, "memory", "memory.usage_in_bytes")).read())
        limit = int(open(os.path.join(root, "memory", "memory.limit_in_bytes")).read())
        return used, (limit if limit < (1 << 50) else None)
    except (OSError, ValueError):
        pass
    return None


def _read_cpu_times():
    """Host jiffy counters from /proc/stat: (total, idle)."""
    with open("/proc/stat") as fh:
        parts = fh.readline().split()[1:]
    vals = [int(p) for p in parts]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    return sum(vals), idle


def _read_mem_kb():
    """Host (total_kb, available_kb) from /proc/meminfo."""
    mem = {}
    with open("/proc/meminfo") as fh:
        for line in fh:
            key, _, rest = line.partition(":")
            if key in ("MemTotal", "MemAvailable"):
                mem[key] = int(rest.strip().split()[0])
                if len(mem) == 2:
                    break
    return mem.get("MemTotal"), mem.get("MemAvailable")


@app.route("/api/system/stats", methods=["GET"])
def system_stats_api():
    """Container CPU + RAM (cgroups) for the status bar; falls back to host
    /proc when not containerized. CPU% is the delta since the previous call —
    the UI polls, so the first response carries no value yet."""
    try:
        scope = "host"
        cpu_pct = None
        cpu = _read_cgroup_cpu()
        wall_us = time.monotonic() * 1e6
        if cpu is not None:
            usage_us, cores = cpu
            last = _SYS_CPU_LAST
            if last["usage_us"] is not None and usage_us > last["usage_us"] and wall_us > last["wall_us"]:
                cpu_pct = round(100.0 * (usage_us - last["usage_us"]) / ((wall_us - last["wall_us"]) * cores))
            last.update(usage_us=usage_us, wall_us=wall_us)
            scope = "container"
        else:  # not containerized: host CPU via jiffy delta
            total, idle = _read_cpu_times()
            prev = _SYS_CPU_LAST.get("host")
            if prev and total > prev[0]:
                cpu_pct = round(100.0 * (1.0 - (idle - prev[1]) / (total - prev[0])))
            _SYS_CPU_LAST["host"] = (total, idle)

        ram = None
        mem = _read_cgroup_mem()
        if mem is not None:
            used, total = mem
            scope = "container"
            if total is None:  # unlimited container: measure against host RAM
                host_total, _ = _read_mem_kb()
                if host_total:
                    total = host_total * 1024
        else:
            mem_total, mem_avail = _read_mem_kb()
            if mem_total and mem_avail is not None:
                used, total = (mem_total - mem_avail) * 1024, mem_total * 1024
            else:
                used, total = None, None
        if used is not None:
            ram = {
                "pct": round(100.0 * used / total) if total else None,
                "used_mb": used // (1024 * 1024),
                "total_mb": (total // (1024 * 1024)) if total else None,
            }
        return jsonify({"scope": scope, "cpu_pct": cpu_pct, "ram": ram})
    except Exception as exc:
        logger.warning("system stats unavailable: %s", exc)
        return jsonify({"scope": "host", "cpu_pct": None, "ram": None})


@app.route("/api/metrics/<event_id>", methods=["GET"])
def metrics_detail_api(event_id):
    data = get_metrics_for_events(config, [event_id]).get(event_id)
    if not data:
        return jsonify({"error": "No metrics for this event"}), 404
    return jsonify(data)


@app.route("/plate-events/<event_id>", methods=["GET"])
def get_plate_events_api(event_id):
    plate_events = _prepare_plate_events(get_plate_events_by_event(config, event_id))
    return jsonify(plate_events)


@app.route("/events/clip/<event_id>", methods=["GET"])
def serve_clip_api(event_id):
    return get_event_clip(config, event_id)


@app.route("/plate-events/snapshot/<plate_event_id>", methods=["GET"])
def serve_image_api(plate_event_id):
    return get_plate_event_image(config, plate_event_id)


@app.route("/debug/car-snapshot/<event_id>/<int:frame>", methods=["GET"])
def serve_car_snapshot_api(event_id, frame):
    if not event_id.startswith("test-upload-") or "/" in event_id or ".." in event_id:
        abort(400)
    path = os.path.join(config.snapshots_path, f"{event_id}-car-{frame}.jpg")
    if not os.path.isfile(path):
        abort(404)
    return send_file(path, mimetype="image/jpeg")


@app.route("/plates", methods=["GET"])
def get_plates_api():
    plates = _sorted_plates()
    return jsonify(plates)


@app.route("/plates", methods=["POST"])
def create_plate_api():
    vehicle_brand = request.form.get("vehicle_brand")
    vehicle_model = request.form.get("vehicle_model")
    vehicle_owner = request.form.get("vehicle_owner")
    plate_number = request.form.get("number")
    enabled = request.form.get("enabled", 1)
    access_level = request.form.get("access_level", None)
    is_guest = request.form.get("is_guest", 0)
    expiry_hours = request.form.get("expiry_hours", None)
    return jsonify(
        create_plate(
            config,
            vehicle_brand,
            vehicle_model,
            vehicle_owner,
            plate_number,
            enabled=enabled,
            access_level=access_level,
            is_guest=is_guest,
            guest_expiry_hours=expiry_hours,
        )
    )


@app.route("/plates/<plate_id>", methods=["PUT"])
def update_plate_api(plate_id):
    vehicle_brand = request.form.get("vehicle_brand", None)
    vehicle_model = request.form.get("vehicle_model", None)
    vehicle_owner = request.form.get("vehicle_owner", None)
    plate_number = request.form.get("number", None)
    enabled = request.form.get("enabled", None)
    access_level = request.form.get("access_level", None)
    is_guest_raw = request.form.get("is_guest", None)
    is_guest = None if is_guest_raw is None else (
        1 if str(is_guest_raw).strip().lower() in ("1", "true", "yes", "on") else 0
    )
    expiry_hours = request.form.get("expiry_hours", None)
    enabling = enabled is not None and str(enabled).strip().lower() in ("1", "true", "yes", "on")
    expires_at = None
    if is_guest == 1 or (is_guest is None and enabling):
        existing = get_plates(config, plate_id)
        if isinstance(existing, list):
            existing = existing[0] if existing else {}
        expires_at = guest_expiry_for_update(
            config, existing,
            expiry_hours=expiry_hours, is_guest=is_guest, enabling=enabling,
        )
    return jsonify(
        update_plate(
            config,
            plate_id,
            vehicle_brand=vehicle_brand,
            vehicle_model=vehicle_model,
            vehicle_owner=vehicle_owner,
            plate_number=plate_number,
            enabled=enabled,
            access_level=access_level,
            last_seen_at=None,
            is_guest=is_guest,
            expires_at=expires_at,
        )
    )


@app.route("/plates/<plate_id>", methods=["DELETE"])
def delete_plates_api(plate_id):
    plates = delete_plate(config, plate_id)
    return jsonify(f"Plate {plate_id} deleted successfully.")


@app.route("/events/<event_id>", methods=["DELETE"])
def delete_event_api(event_id):
    try:
        delete_event(config, event_id)
        return jsonify(f"Event {event_id} deleted successfully.")
    except Exception as e:
        logger.error(f"Failed to delete event {event_id}: {e}")
        return jsonify({"error": f"Failed to delete event: {e}"}), 500


def _preview_camera(camera_name):
    for camera in config.cameras or []:
        if camera.name == camera_name:
            if not camera.rtsp_url and not camera.video_file_name:
                abort(404, description="Camera has no stream source")
            return camera
    abort(404, description="Unknown camera")


@app.route("/cameras/<camera_name>/frame-info", methods=["GET"])
def camera_frame_info_api(camera_name):
    camera = _preview_camera(camera_name)
    provider = CameraFrameProvider.get(config, camera)
    _, width, height = provider.latest()
    return jsonify({"name": camera.name, "width": width, "height": height})


@app.route("/cameras/<camera_name>/frame.jpg", methods=["GET"])
def camera_frame_api(camera_name):
    camera = _preview_camera(camera_name)
    provider = CameraFrameProvider.get(config, camera)
    provider.acquire()
    try:
        deadline = time.monotonic() + 5
        jpeg = None
        while time.monotonic() < deadline:
            jpeg, _, _ = provider.latest()
            if jpeg is not None:
                break
            time.sleep(0.1)
        if jpeg is None:
            abort(503, description="Camera frame not available")
        return Response(jpeg, mimetype="image/jpeg")
    finally:
        provider.release()


@app.route("/cameras/<camera_name>/stream.mjpg", methods=["GET"])
def camera_stream_api(camera_name):
    camera = _preview_camera(camera_name)
    provider = CameraFrameProvider.get(config, camera)
    provider.acquire()

    def generate():
        try:
            while True:
                jpeg, _, _ = provider.latest()
                if jpeg is not None:
                    yield (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: " + str(len(jpeg)).encode("ascii") + b"\r\n"
                        b"\r\n" + jpeg + b"\r\n"
                    )
                time.sleep(1.0 / 5)
        finally:
            provider.release()

    return Response(
        generate(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"},
    )


@app.route("/config", methods=["GET"])
def get_config_api():
    return jsonify(config_to_dict(config))


@app.route("/config", methods=["PUT"])
def update_config_api():
    global config
    data = request.get_json(silent=True) or {}
    config = apply_config_updates(config, data)
    set_global_level(config.logger_level)
    try:
        save_yaml_config(config)
    except Exception as e:
        logger.error(f"Failed to persist config: {e}")
        return jsonify({"error": f"Failed to persist config: {str(e)}"}), 500
    return jsonify(config_to_dict(config))


@app.route("/plate", methods=["GET"])
def get_plate_api(plate_id):
    plates = get_plates(config, plate_id)
    return jsonify(plates)


@app.route("/partials/plate-events/<event_id>", methods=["GET"])
def get_plate_events_partial(event_id):
    plate_events = _prepare_plate_events(get_plate_events_by_event(config, event_id))
    return render_template("_plate_items.html", plates=plate_events)


@app.route("/partials/plates", methods=["GET"])
def get_plates_partial():
    return render_template("_plates_grid.html", plates=_sorted_plates())


@app.route("/partials/debug-plates/<event_id>", methods=["GET"])
def get_debug_plates_partial(event_id):
    plate_events = _prepare_plate_events(get_plate_events_by_event(config, event_id))
    return render_template("_debug_plates.html", plates=plate_events)


@app.route("/partials/config", methods=["GET"])
def get_config_partial():
    return render_template(
        "_config_form.html",
        cfg=config_to_dict(config).get("plate_recogniser", {}),
        detector_models=PLATE_DETECTOR_MODELS,
        ocr_models=OCR_MODELS,
        vehicle_objects=VEHICLE_OBJECTS,
        vehicle_detector_models=VEHICLE_DETECTOR_MODELS,
    )


@app.route("/test-video", methods=["POST"])
def upload_test_video_api():
    file = request.files.get("video")
    if not file or not file.filename:
        return jsonify({"error": "No video file provided"}), 400
    if not is_allowed_file(file.filename):
        return jsonify({"error": "Unsupported video format. Use mp4, avi, mkv, mov or webm."}), 400
    suffix = os.path.splitext(file.filename)[1].lower()
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    try:
        file.save(tmp.name)
        tmp.close()
        debug_mode = (request.form.get("debug_mode") or "alpr").strip().lower()
        if debug_mode not in DEBUG_MODES:
            return jsonify({"error": "Unknown debug mode"}), 400
        debug_ocr = debug_mode != "car"

        frame_skip = None
        if request.form.get("frame_skip"):
            try:
                frame_skip = max(int(request.form["frame_skip"]), 1)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid frame skip"}), 400
        resize_factor = None
        if request.form.get("resize_factor"):
            try:
                resize_factor = min(max(float(request.form["resize_factor"]), 0.1), 1.0)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid resize factor"}), 400
        fuzzy_match = request.form.get("fuzzy_match") or None
        timeout_sec = request.form.get("timeout_sec") or None
        detector_model = (request.form.get("detector_model") or "").strip() or None
        ocr_model = (request.form.get("ocr_model") or "").strip() or None
        vehicle_model = (request.form.get("vehicle_model") or "").strip() or None
        if detector_model and detector_model not in PLATE_DETECTOR_MODELS:
            return jsonify({"error": "Unknown plate detector model"}), 400
        if ocr_model and ocr_model not in OCR_MODELS:
            return jsonify({"error": "Unknown OCR model"}), 400
        if vehicle_model and vehicle_model not in VEHICLE_DETECTOR_MODELS:
            return jsonify({"error": "Unknown vehicle detector model"}), 400

        result = process_uploaded_video(
            config, tmp.name, debug_ocr=debug_ocr, debug_mode=debug_mode,
            frame_skip_override=frame_skip, resize_factor_override=resize_factor,
            fuzzy_override=fuzzy_match, timeout_override=timeout_sec,
            detector_model_override=detector_model, ocr_model_override=ocr_model,
            vehicle_model_override=vehicle_model,
        )
        return jsonify(result)
    except Exception as e:
        logger.error(f"Failed to process uploaded test video: {e}")
        return jsonify({"error": f"Failed to process video: {e}"}), 500
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


@app.route("/test-video/cancel", methods=["POST"])
def cancel_test_video_api():
    """Ask the currently running debug upload to stop; it returns partial results."""
    cancelled = cancel.cancel_all(prefixes=("test-upload", "continuous-"))
    if not cancelled:
        return jsonify({"cancelled": [], "message": "No debug run is currently processing."})
    logger.info(f"Cancel requested for debug run(s): {', '.join(cancelled)}")
    return jsonify({"cancelled": cancelled})


@app.route("/test-video/progress", methods=["GET"])
def test_video_progress_api():
    """Live frame progress for the running debug upload."""
    return jsonify(progress.current() or {})


@app.route("/status", methods=["GET"])
def get_status_api():
    return jsonify(get_detection_status())


@app.route("/logs", methods=["GET"])
def get_logs_api():
    count = request.args.get("lines", 300, type=int)
    count = min(max(count, 1), 2000)
    level = (request.args.get("level") or "").upper()
    hide_access = (request.args.get("hide_access", "false", type=str).lower() in ("1", "true", "yes"))
    lines = get_recent_logs(count, hide_access=hide_access)
    if level:
        lines = [line for line in lines if f"[{level}]" in line]
    return jsonify({"lines": lines})


@app.route("/test-video/rerun", methods=["POST"])
def rerun_test_video_api():
    data = request.get_json(silent=True) or {}
    event_id = data.get("event_id") or ""
    if not event_id.startswith("test-upload-") or "/" in event_id or "\\" in event_id or ".." in event_id:
        return jsonify({"error": "Invalid event id"}), 400
    frame_skip = data.get("frame_skip")
    resize_factor = data.get("resize_factor")
    detector_model = (data.get("detector_model") or "").strip() or None
    ocr_model = (data.get("ocr_model") or "").strip() or None
    vehicle_model = (data.get("vehicle_model") or "").strip() or None
    debug_mode = (data.get("debug_mode") or "").strip().lower() or None
    if frame_skip is not None:
        try:
            frame_skip = max(int(frame_skip), 1)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid frame skip"}), 400
    if resize_factor is not None:
        try:
            resize_factor = min(max(float(resize_factor), 0.1), 1.0)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid resize factor"}), 400
    if detector_model and detector_model not in PLATE_DETECTOR_MODELS:
        return jsonify({"error": "Unknown plate detector model"}), 400
    if ocr_model and ocr_model not in OCR_MODELS:
        return jsonify({"error": "Unknown OCR model"}), 400
    if debug_mode and debug_mode not in DEBUG_MODES:
        return jsonify({"error": "Unknown debug mode"}), 400
    vehicle_model_override = None
    if debug_mode == "car":
        vehicle_model_override = vehicle_model
        if vehicle_model_override and vehicle_model_override not in VEHICLE_DETECTOR_MODELS:
            return jsonify({"error": "Unknown vehicle detector model"}), 400
    # Prefer the ORIGINAL upload (test_stream_dir) — clips_path/*.mp4 is the
    # pipeline's downscaled recorder output and re-reading it would compound
    # the resolution on every rerun.
    test_stream_dir = getattr(config, "test_stream_dir", "") or ""
    candidates = [
        os.path.join(test_stream_dir, f"{event_id}.mp4") if test_stream_dir else "",
        os.path.join(test_stream_dir, f"{event_id}.webm") if test_stream_dir else "",
        os.path.join(config.clips_path, f"{event_id}.mp4"),
        os.path.join(config.clips_path, f"{event_id}.webm"),
    ]
    source_clip = next((p for p in candidates if p and os.path.exists(p)), None)
    if not source_clip:
        return jsonify({"error": "Original clip not found for this benchmark run"}), 404

    debug_ocr = debug_mode != "car"
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".mp4")
    try:
        shutil.copyfile(source_clip, tmp.name)
        result = process_uploaded_video(
            config, tmp.name,
            frame_skip_override=frame_skip,
            resize_factor_override=resize_factor,
            detector_model_override=detector_model,
            ocr_model_override=ocr_model,
            debug_ocr=debug_ocr,
            debug_mode=debug_mode,
            vehicle_model_override=vehicle_model_override,
        )
        return jsonify(result)
    except Exception as e:
        logger.error(f"Failed to re-run benchmark for {event_id}: {e}")
        return jsonify({"error": f"Failed to re-run benchmark: {e}"}), 500
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


@app.route("/models/preload", methods=["POST"])
def preload_models_api():
    """Download the configured models into the shared cache on demand.

    Uses the same download helpers as the startup hook, so re-running this
    after changing models in the UI avoids any download during detection.
    """
    data = request.get_json(silent=True) or {}
    force = str(data.get("force", False)).strip().lower() in ("true", "1", "yes", "on")
    try:
        results = download_configured_models(config, force=force)
    except Exception as e:
        logger.error(f"Model pre-download failed: {e}")
        return jsonify({"ok": False, "error": str(e), "results": []}), 500
    return jsonify({
        "ok": all(result["status"] == "ok" for result in results),
        "results": [
            {
                "kind": result["kind"],
                "model": result["model"],
                "status": result["status"],
                "paths": result["paths"],
                "error": result["error"],
            }
            for result in results
        ],
    })


@app.route("/restart", methods=["POST"])
def restart_app_api():
    """Restart this process in place (no external orchestration needed)."""
    logger.info("Restart requested from the Settings page")

    def _exec():
        global http_server
        if http_server is not None:
            try:
                http_server.shutdown()
                http_server.server_close()
            except Exception:
                pass
        # Re-exec the original entry point (main.py in production, the preview
        # launcher locally) so startup env/stubs and port stay intact.
        os.execv(sys.executable, [sys.executable] + list(sys.argv))

    threading.Timer(0.3, _exec).start()
    return jsonify({"status": "restarting"})


def start_flask_app(startup_config):
    global config, http_server
    config = startup_config
    logger.info("Starting the Flask API in a separate thread...")
    app.config["config"] = config  # Set once
    http_server = make_server("0.0.0.0", int(config.server_port or 5556), app, threaded=True)
    http_server.serve_forever()
