import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import typing
from datetime import datetime

from fast_plate_ocr.inference.hub import OcrModel
from open_image_models.detection.core.hub import PlateDetectorModel
from flask import Flask, jsonify, render_template, request, abort, Response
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
from platebook.modes import normalize_debug_mode
from platebook.runtime import cancel
from platebook.runtime import progress
from modules.model_downloader import download_configured_models

from modules.services.event_service import (
    get_events,
    get_events_page,
    get_running_test_events,
    get_event_clip,
    delete_event,
    create_event,
    update_event,
)
from modules.services.plate_event_service import (
    get_plate_events_by_event,
    get_plate_events_for_events,
    get_plate_event_image,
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
SECRET_FIELDS = ("mqtt_password", "frigate_password", "mqtt_destination_password")
SECRET_MASK = "********"


def _debug_mode_kind(mode, default=None):
    return normalize_debug_mode(mode, default=default)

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

    # One plates lookup for the whole list (previously one query per plate
    # event, and every unmatched row fetched all plates via plate_id=None).
    all_plates = get_plates(config) or []
    if isinstance(all_plates, dict):
        all_plates = [all_plates]
    plates_by_id = {
        str(p.get("plate_id")): p for p in all_plates
        if isinstance(p, dict) and p.get("plate_id")
    }
    for plate_event in plate_events:
        plate_event["snapshot"] = f"http://{config.server_host}:{config.server_port}/plate-events/snapshot/{plate_event['plate_event_id']}"
        plate_event.pop("id", None)
        plate = plates_by_id.get(str(plate_event.get("plate_id")))
        if plate and plate_event.get("identified") == 1:
            plate_event["vehicle_brand"] = plate.get("vehicle_brand")
            plate_event["vehicle_model"] = plate.get("vehicle_model")
            plate_event["vehicle_owner"] = plate.get("vehicle_owner")
            plate_event["number"] = plate.get("number")
    if plate_events and len(plate_events) > 0:
        plate_events = sorted(plate_events, key=_sort_key, reverse=True)
        plate_events = _group_similar_reads(plate_events)
    return plate_events


def _sorted_plates():
    plates = get_plates(config) or []

    def _seen(value):
        if not value:
            return datetime.min
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(str(value), fmt)
            except ValueError:
                continue
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            return datetime.min

    return sorted(plates, key=lambda x: _seen(x.get("last_seen_at")), reverse=True)


def _prepare_events(limit=None, offset=0):
    """Load, enrich and sort a page of events; returns (rows, total)."""
    if limit is None:
        events = get_events(config)
        events = [e for e in events
                  if not str(e.get("event_id") or "").startswith("test-upload-")]
        total = len(events)
        page = events[offset:] if offset else events
    else:
        page, total = get_events_page(config, limit=limit, offset=offset or 0)

    def _created(value):
        if not value:
            return datetime.min
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(str(value), fmt)
            except ValueError:
                continue
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            return datetime.min

    page = sorted(page, key=lambda x: _created(x.get("created_at")), reverse=True)

    # map event_id -> registered plate numbers that matched it (for filtering)
    matched_plates = {}
    page_ids = [e.get("event_id") for e in page if e.get("event_id")]
    try:
        plates_by_id = {str(p["plate_id"]): str(p.get("number") or "").upper()
                        for p in (get_plates(config) or []) if p.get("plate_id")}
        for pe in get_plate_events_for_events(config, page_ids) or []:
            pid = str(pe.get("plate_id") or "")
            if pid and pe.get("event_id") and pid in plates_by_id:
                matched_plates.setdefault(pe["event_id"], set()).add(plates_by_id[pid])
    except Exception as e:
        logger.warning(f"Failed to build matched-plate map: {e}")

    # only load metrics for the page being rendered
    metrics_by_event = get_metrics_for_events(config, page_ids)

    for event in page:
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

    return page, total


def _events_page_args(default_limit=10):
    try:
        limit = min(max(int(request.args.get("limit", default_limit)), 1), 100)
    except (TypeError, ValueError):
        limit = default_limit
    try:
        offset = max(int(request.args.get("offset", 0)), 0)
    except (TypeError, ValueError):
        offset = 0
    return limit, offset


@app.route("/api/events", methods=["GET"])
def events_api():
    """Paginated event list for the Events view."""
    limit, offset = _events_page_args()
    rows, total = _prepare_events(limit=limit, offset=offset)
    return jsonify({"rows": rows, "total": total, "limit": limit, "offset": offset})


@app.route("/partials/events", methods=["GET"])
def get_events_partial():
    limit, offset = _events_page_args()
    rows, total = _prepare_events(limit=limit, offset=offset)
    return render_template("_events_card.html", rows=rows, total=total, limit=limit,
                           offset=offset, page=(offset // limit) + 1)


TAB_PATHS = {
    "/events": "events",
    "/plates": "plates",
    "/settings": "settings",
    "/benchmark": "test",
    "/logs": "logs",
}


@app.route("/", methods=["GET"])
@app.route("/events", methods=["GET"])
@app.route("/settings", methods=["GET"])
@app.route("/benchmark", methods=["GET"])
def index_page():
    rows, events_total = _prepare_events(limit=10)
    initial_tab = TAB_PATHS.get(request.path, "events")
    fast_alpr = getattr(config, "fast_alpr", None)
    from modules.version import APP_VERSION
    return render_template(
        "plates.html",
        version=APP_VERSION,
        rows=rows,
        total=events_total,
        limit=10,
        offset=0,
        page=1,
        events_total=events_total,
        events_page=1,
        initial_tab=initial_tab,
        setup=_setup_data(config),
        detector_models=PLATE_DETECTOR_MODELS,
        ocr_models=OCR_MODELS,
        vehicle_detector_models=VEHICLE_DETECTOR_MODELS,
        current_detector=getattr(fast_alpr, "plate_detector_model", None),
        current_ocr=getattr(fast_alpr, "ocr_model", None),
        current_vehicle_model=getattr(config, "continuous_vehicle_model", None),
        current_frame_skip=getattr(config, "frame_skip", None),
        current_resize_factor=getattr(config, "detection_resize_factor", None),
        current_timeout=getattr(config, "detection_timeout_in_sec", None),
        current_vehicle_confidence=getattr(config, "continuous_vehicle_confidence", 0.5),
        current_direction_growth=getattr(config, "continuous_direction_growth", 15),
        current_detection_mode=getattr(config, "detection_mode", "continuous") or "continuous",
        guest_expiry_hours=getattr(config, "guest_plate_expiry_hours", 24) or 24,
        guest_expiry_action=getattr(config, "guest_plate_expiry_action", "disable") or "disable",
    )


# shared with the continuous watcher (setup_needed)
from platebook.setup_check import setup_data as _setup_data


@app.route("/api/setup", methods=["GET"])
def setup_status_api():
    """Current first-run checklist state (used after settings saves)."""
    return jsonify(_setup_data(config))


def _debug_running_rows():
    """In-progress debug runs (events still marked processing) as list rows."""
    rows = []
    try:
        for e in get_running_test_events(config) or []:
            eid = str(e.get("event_id") or "")
            try:
                msg = json.loads(e.get("message") or "{}") or {}
            except (ValueError, TypeError):
                msg = {}
            rows.append({
                "event_id": eid,
                "detected_at": e.get("created_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f"),
                "event_type": "debug",
                "camera": e.get("camera_name") or "test-upload",
                "status": "running",
                "headroom": None,
                "ocr_model": None,
                "plate_detector_model": None,
                "settings": {"debug_mode": msg.get("debug_mode")},
                "event_processing": 1,
            })
    except Exception as exc:
        logger.warning(f"Could not list running debug events: {exc}")
    rows.sort(key=lambda r: r.get("detected_at") or "", reverse=True)
    return rows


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
    if event_type == "debug":
        running = _debug_running_rows()
        try:
            already = get_metrics_for_events(config, [r["event_id"] for r in running]) if running else {}
        except Exception:
            already = {}
        running = [r for r in running if r["event_id"] not in already]
        total = count_metrics(config, event_type) + len(running)
        rows = running[offset:offset + limit] if offset < len(running) else []
        need = limit - len(rows)
        if need > 0:
            rows += list_metrics(config, event_type, need, max(0, offset - len(running)))
        active_ids = {r["event_id"] for r in running}
        for row in rows:
            if row["event_id"] in active_ids:
                row["event_processing"] = 1
                row["status"] = "running"
    else:
        rows = list_metrics(config, event_type, limit, offset)
        total = count_metrics(config, event_type)
    return jsonify({
        "rows": rows,
        "total": total,
        "limit": limit,
        "offset": offset,
    })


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


@app.route("/plates", methods=["GET"])
def get_plates_api():
    if "text/html" in (request.headers.get("Accept") or ""):
        return index_page()
    plates = _sorted_plates()
    return jsonify(plates)


@app.route("/plates", methods=["POST"])
def create_plate_api():
    vehicle_brand = request.form.get("vehicle_brand")
    vehicle_model = request.form.get("vehicle_model")
    vehicle_owner = request.form.get("vehicle_owner")
    plate_number = request.form.get("number")
    enabled = request.form.get("enabled", 1)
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
            last_seen_at=None,
            is_guest=is_guest,
            expires_at=expires_at,
            clear_expires_at=(is_guest == 0),
        )
    )


@app.route("/plates/<plate_id>", methods=["DELETE"])
def delete_plates_api(plate_id):
    delete_plate(config, plate_id)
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


def _masked_config_dict():
    data = config_to_dict(config)
    pr = data.get("plate_recogniser") or {}
    for field in SECRET_FIELDS:
        if pr.get(field):
            pr[field] = SECRET_MASK
    return data


def _restore_masked_secrets(updates):
    """Keep existing passwords when the UI submits the mask placeholder."""
    if not isinstance(updates, dict):
        return
    pr = updates.get("plate_recogniser")
    containers = [updates] + ([pr] if isinstance(pr, dict) else [])
    for container in containers:
        for field in SECRET_FIELDS:
            if container.get(field) == SECRET_MASK:
                container[field] = getattr(config, field, None)


@app.route("/config", methods=["GET"])
def get_config_api():
    return jsonify(_masked_config_dict())


@app.route("/config", methods=["PUT"])
def update_config_api():
    global config
    data = request.get_json(silent=True) or {}
    _restore_masked_secrets(data)
    config = apply_config_updates(config, data)
    set_global_level(config.logger_level)
    try:
        save_yaml_config(config)
    except Exception as e:
        logger.error(f"Failed to persist config: {e}")
        return jsonify({"error": f"Failed to persist config: {str(e)}"}), 500
    return jsonify(_masked_config_dict())


@app.route("/partials/plates", methods=["GET"])
def get_plates_partial():
    return render_template("_plates_grid.html", plates=_sorted_plates())


@app.route("/partials/config", methods=["GET"])
def get_config_partial():
    return render_template(
        "_config_form.html",
        cfg=_masked_config_dict().get("plate_recogniser", {}),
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
    event_id = None
    event_created = False
    try:
        file.save(tmp.name)
        tmp.close()
        raw_mode = (request.form.get("debug_mode") or "").strip().lower()
        default_mode = "frigate" if str(getattr(config, "detection_mode", "continuous") or "").strip().lower() == "frigate" else "continuous"
        debug_mode = _debug_mode_kind(raw_mode, default=default_mode)
        if not debug_mode:
            return jsonify({"error": "Unknown debug mode"}), 400
        # New bench modes run the requested pipeline only; the legacy OCR-overlay
        # assessment override is not used for benchmark runs.
        debug_ocr = False
        requested_id = (request.form.get("event_id") or "").strip()
        if re.fullmatch(r"test-upload-\d{14}", requested_id):
            event_id = requested_id
        else:
            event_id = f"test-upload-{datetime.now().strftime('%Y%m%d%H%M%S')}"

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
        vehicle_confidence = None
        if request.form.get("vehicle_confidence"):
            try:
                vehicle_confidence = min(max(float(request.form["vehicle_confidence"]), 0.05), 1.0)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid vehicle confidence"}), 400
        direction_growth = None
        if request.form.get("direction_growth"):
            try:
                direction_growth = int(round(float(request.form["direction_growth"])))
                direction_growth = min(max(direction_growth, 1), 100)
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid direction size change"}), 400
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

        # Create the bench event and expose progress right away so the run
        # appears in Debug Runs (with its live progress) before processing ends.
        message = json.dumps({
            "type": "test", "camera": "test-upload", "id": event_id,
            "debug_ocr": bool(debug_ocr), "debug_mode": debug_mode,
        })
        try:
            create_event(config, event_id, 1, message)
            update_event(config, event_id, event_processing=1)
            event_created = True
        except Exception as exc:
            logger.warning(f"Could not create debug event row before run: {exc}")
        progress.register(event_id, 0)

        result = process_uploaded_video(
            config, tmp.name, event_id=event_id, event_precreated=True,
            debug_ocr=debug_ocr, debug_mode=debug_mode,
            frame_skip_override=frame_skip, resize_factor_override=resize_factor,
            fuzzy_override=fuzzy_match, timeout_override=timeout_sec,
            detector_model_override=detector_model, ocr_model_override=ocr_model,
            vehicle_model_override=vehicle_model,
            vehicle_confidence_override=vehicle_confidence,
            direction_growth_override=direction_growth,
        )
        return jsonify(result)
    except Exception as e:
        logger.error(f"Failed to process uploaded test video: {e}")
        if event_created and event_id:
            try:
                update_event(config, event_id, event_processing=2, finished_at=datetime.now())
            except Exception:
                pass
        return jsonify({"error": f"Failed to process video: {e}"}), 500
    finally:
        if event_id:
            try:
                progress.unregister(event_id)
            except Exception:
                pass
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
    """Live frame progress for the running debug upload (survives page reload)."""
    current = progress.current()
    return jsonify({"running": True, **current} if current else {"running": False})


@app.route("/status", methods=["GET"])
def get_status_api():
    return jsonify(get_detection_status())


@app.route("/logs", methods=["GET"])
def get_logs_api():
    if "text/html" in (request.headers.get("Accept") or ""):
        return index_page()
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
    debug_kind = _debug_mode_kind(debug_mode)
    if debug_mode and not debug_kind:
        return jsonify({"error": "Unknown debug mode"}), 400
    vehicle_model_override = None
    if debug_kind == "continuous":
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

    debug_ocr = bool(data.get("debug_ocr", False))
    vehicle_confidence = data.get("vehicle_confidence")
    if vehicle_confidence is not None:
        try:
            vehicle_confidence = min(max(float(vehicle_confidence), 0.05), 1.0)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid vehicle confidence"}), 400
    direction_growth = data.get("direction_growth")
    if direction_growth is not None:
        try:
            direction_growth = min(max(int(round(float(direction_growth))), 1), 100)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid direction size change"}), 400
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
            vehicle_confidence_override=vehicle_confidence,
            direction_growth_override=direction_growth,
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
