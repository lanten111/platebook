import glob
import json
import os
import time
from datetime import datetime, timedelta

import requests
from platebook.logger import setup_logger
from platebook.queries.queries import (
    count_rows,
    delete_from_table,
    insert_into_table,
    select_from_table,
    update_table,
    update_table_conditional,
    select_from_table_dict,
)
from platebook.metrics.store import delete_event_metrics
from platebook.timing_logger import append_timings
from flask import send_file, abort, Response

logger = setup_logger(__name__)

_frigate_token_cache = {"token": None, "ts": 0.0}


def delete_event(config, event_id):
    """Delete one event with its plate events, metrics and media files."""
    plate_events = select_from_table_dict(
        config,
        where="event_id = ?",
        params=(event_id,),
        table=config.plate_events_table_name,
        return_list=True,
    ) or []

    # plate rows + their snapshots
    for pe in plate_events:
        delete_from_table(
            config,
            where="plate_event_id = ?",
            params=(pe.get("plate_event_id"),),
            table=config.plate_events_table_name,
        )
        snapshot = os.path.join(config.snapshots_path, f"{pe.get('plate_event_id')}.jpg")
        if os.path.isfile(snapshot):
            try:
                os.remove(snapshot)
            except OSError as e:
                logger.warning(f"Failed to remove snapshot {snapshot}: {e}")
    # benchmark/continuous car snapshots tied to the event id
    snapshots_dir = getattr(config, "snapshots_path", "") or ""
    if snapshots_dir and os.path.isdir(snapshots_dir):
        for snapshot in glob.glob(os.path.join(snapshots_dir, f"{event_id}-car-*.jpg")):
            try:
                os.remove(snapshot)
            except OSError as e:
                logger.warning(f"Failed to remove snapshot {snapshot}: {e}")

    # event row itself
    delete_from_table(
        config,
        where="event_id = ?",
        params=(event_id,),
        table=config.events_table_name,
    )

    # metrics row
    delete_event_metrics(config, event_id)

    # media: clip, overlay track, original test-stream upload
    for directory in (config.clips_path, os.path.join(config.clips_path, "overlays"),
                      getattr(config, "test_stream_dir", "") or ""):
        if not directory or not os.path.isdir(directory):
            continue
        for ext in (".mp4", ".webm", ".json", ".jpg", ".mp4.temp", ".temp"):
            path = os.path.join(directory, f"{event_id}{ext}")
            if os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError as e:
                    logger.warning(f"Failed to remove media {path}: {e}")



def _get_frigate_token(config, username, password):
    """Login to Frigate's built-in auth (/api/login) and cache the JWT."""
    now = time.time()
    if _frigate_token_cache["token"] and now - _frigate_token_cache["ts"] < 300:
        return _frigate_token_cache["token"]
    try:
        login = requests.post(
            f"{config.frigate_url.rstrip('/')}/api/login",
            json={"username": username, "password": password},
            timeout=10,
        )
        if login.ok:
            token = (login.json() or {}).get("token")
            if token:
                _frigate_token_cache["token"] = token
                _frigate_token_cache["ts"] = now
                return token
    except requests.RequestException as e:
        logger.warning(f"Frigate login failed: {e}")
    return None


def _frigate_request(config, url, stream=False, timeout=10):
    """GET a Frigate URL with authentication when configured.

    Supports Frigate's built-in auth (JWT via /api/login, sent as
    Authorization: Bearer) and reverse-proxy HTTP Basic auth as a fallback.
    """
    auth_on = getattr(config, "frigate_auth_enabled", False)
    username = getattr(config, "frigate_username", None)
    password = getattr(config, "frigate_password", None)
    if not auth_on or not (username and password):
        return requests.get(url, stream=stream, timeout=timeout)

    token = _get_frigate_token(config, username, password)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    resp = requests.get(url, stream=stream, timeout=timeout, headers=headers)
    if resp.status_code in (401, 403):
        # maybe a reverse proxy with Basic auth instead of Frigate's JWT
        resp = requests.get(url, stream=stream, timeout=timeout, auth=(username, password))
    return resp


def get_events(config):

    events = select_from_table_dict(config, table=config.events_table_name, return_list=True)
    if not events:
        return []
    return events


def get_events_page(config, limit=10, offset=0):
    """One SQL-paginated Events page plus total count (excludes synthetic
    test-upload benchmark rows). Newest first."""
    where = "event_id NOT LIKE ?"
    params = ("test-upload-%",)
    rows = select_from_table_dict(
        config, table=config.events_table_name, where=where, params=params,
        return_list=True, order_by="created_at DESC", limit=limit, offset=offset,
    ) or []
    total = count_rows(config, config.events_table_name, where=where, params=params)
    return rows, total


def get_running_test_events(config):
    """Benchmark events still marked in processing."""
    return select_from_table_dict(
        config, table=config.events_table_name,
        where="event_id LIKE ? AND event_processing = 1",
        params=("test-upload-%",), return_list=True,
    ) or []


def get_event(config, event_id):
    start_time = time.time()
    event = select_from_table(
        config, where="event_id = ?", params=(event_id,),
        table=config.events_table_name)
    append_timings("get_event", time.time() - start_time)
    return event


def get_event_clip(config, event_id):
    mp4_path = os.path.abspath(os.path.join(config.clips_path, f"{event_id}.mp4"))
    webm_path = mp4_path.rsplit(".", 1)[0] + ".webm"

    # prefer the per-event overlay replay (burned OCR coordinates) when present
    for overlay_name in (f"{event_id}.webm", f"{event_id}.mp4"):
        overlay_path = os.path.abspath(os.path.join(config.clips_path, "overlays", overlay_name))
        if os.path.exists(overlay_path):
            mimetype = "video/webm" if overlay_path.endswith(".webm") else "video/mp4"
            return send_file(
                overlay_path,
                mimetype=mimetype,
                as_attachment=False,
                conditional=True,
                max_age=0,
            )

    # Browsers cannot play the mp4v codec OpenCV writes, so prefer the
    # browser-compatible webm version when it exists (created by the replay
    # encoder or the test-video upload).
    if os.path.exists(webm_path):
        return send_file(
            webm_path,
            mimetype="video/webm",
            as_attachment=False,
            conditional=True,
            max_age=0,
        )

    if os.path.exists(mp4_path):
        with open(mp4_path, "rb") as f:
            header = f.read(12)
        if b"ftyp" not in header:
            logger.warning(f"Corrupted video file detected for event_id {event_id} — removing it")
            try:
                os.remove(mp4_path)
            except OSError as exc:
                logger.warning(f"Could not remove corrupted clip {mp4_path}: {exc}")
        else:
            return send_file(
                mp4_path,
                mimetype="video/mp4",
                as_attachment=False,
                conditional=True,
                max_age=0,
            )

    # No locally stored clip: stream Frigate's own recording for this event —
    # but only for frigate-mode events. Continuous events are recorded by
    # PlateBook itself and never exist in Frigate, so don't make the browser
    # wait on a guaranteed-miss upstream call.
    event_type = None
    try:
        event = get_event(config, event_id)
        if event:
            try:
                event_type = (json.loads(event.get("message") or "{}") or {}).get("type")
            except (ValueError, TypeError):
                event_type = None
    except Exception as exc:
        logger.debug(f"Could not look up event type for clip fallback of {event_id}: {exc}")
    if event_type == "continuous":
        abort(404)

    frigate_url = getattr(config, "frigate_url", None)
    if frigate_url:
        try:
            upstream = _frigate_request(
                config,
                f"{frigate_url.rstrip('/')}/api/events/{event_id}/clip",
                stream=True,
                timeout=10,
            )
            if upstream.ok:
                return Response(
                    upstream.iter_content(chunk_size=64 * 1024),
                    content_type="video/mp4",
                )
            logger.warning(f"Frigate clip for event {event_id} not available: HTTP {upstream.status_code}")
        except requests.RequestException as e:
            logger.warning(f"Failed to fetch Frigate clip for event {event_id}: {e}")

    abort(404)


def create_event(config, event_id, vehicle_in_detection_zone, message):
    start_time = time.time()
    now = datetime.now()
    columns = "event_id, vehicle_in_detection_zone, event_processing, message, created_at, updated_at"
    values = [event_id, vehicle_in_detection_zone, 0, message, now, now]
    insert_into_table(config, columns=columns, values=values, table=config.events_table_name)
    append_timings("create_event", time.time() - start_time)
    return get_event(config, event_id)


def finish_stale_events(config, older_than_sec=None):
    """Close events left in processing by a crash or a stalled worker."""
    timeout = getattr(config, "detection_timeout_in_sec", 120) or 120
    window = getattr(config, "continuous_event_window_sec", 30) or 30
    stale_after = int(older_than_sec or (max(timeout, window) + 60))
    cutoff = datetime.now() - timedelta(seconds=stale_after)
    changed = update_table_conditional(
        config,
        set_clause="event_processing = 2, finished_at = ?",
        where="event_processing = 1 AND created_at < ?",
        params=[datetime.now(), cutoff],
        table=config.events_table_name,
    )
    if changed:
        logger.info(f"Closed {changed} stale processing event(s)")
    return changed


def claim_event(config, event_id):
    """Atomically claim an event for processing (event_processing 0 → 1).

    Returns True only for the single caller that performed the transition.
    Safe across threads and across multiple app instances sharing the DB.
    """
    return update_table_conditional(
        config,
        set_clause="event_processing = 1",
        where="event_id = ? AND event_processing = 0",
        params=[event_id],
        table=config.events_table_name,
    ) == 1


def update_event(
    config,
    event_id=None,
    camera_name=None,
    finished_at=None,
    event_processing=None,
    vehicle_in_detection_zone=None,
    zone=None,
    direction=None,
    plate_found=None,
    message=None,
):
    logger.debug(f"Updating event {event_id} with camera_name={camera_name} at {datetime.now()} ")
    start_time = time.time()
    # Map column names to values (excluding event_id)
    columns_values = {
        "camera_name": camera_name,
        "finished_at": finished_at,
        "event_processing": event_processing,
        "vehicle_in_detection_zone": vehicle_in_detection_zone,
        "updated_at": datetime.now(),
        "zone": zone,
        "direction": direction,
        "plate_found": plate_found,
        "message": message,
    }

    set_columns = {k: v for k, v in columns_values.items() if v is not None}
    set_clause = ", ".join(f"{col} = ?" for col in set_columns.keys()) if set_columns else ""
    where_clause = "event_id = ?"
    params = list(set_columns.values()) + [event_id]
    update_table(
        config,
        set_clause=set_clause,
        where=where_clause,
        params=params,
        table=config.events_table_name,
    )
    append_timings("update_event", time.time() - start_time)
