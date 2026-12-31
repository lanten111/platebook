import os
import time
from datetime import datetime

from platebook.logger import setup_logger
from platebook.queries.queries import (
    insert_into_table,
    update_table,
    select_from_table_dict,
)
from platebook.timing_logger import append_timings
from flask import send_file, jsonify

logger = setup_logger(__name__)


def get_plate_events_by_event(config, event_id=None):
    if not event_id:
        return []
    return select_from_table_dict(
        config, table=config.plate_events_table_name,
        where="event_id = ?", params=(event_id,), return_list=True) or []


def get_plate_events_for_events(config, event_ids):
    """Plate events for a set of event ids (one query, page-sized lists)."""
    ids = [eid for eid in (event_ids or []) if eid]
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    return select_from_table_dict(
        config, table=config.plate_events_table_name,
        where=f"event_id IN ({placeholders})", params=ids, return_list=True) or []


def get_plate_event(config, plate_event_id=None):
    start_time = time.time()
    if plate_event_id:
        plate_events = select_from_table_dict(
            config, table=config.plate_events_table_name,
            where="plate_event_id = ?", params=(plate_event_id,))
        return plate_events
    plate_events = select_from_table_dict(
        config, table=config.plate_events_table_name, return_list=True)
    if not plate_events:
        return []
    append_timings("get_plate_event", time.time() - start_time)
    return plate_events


def get_plate_event_image(config, plate_event_id):

    image_path = os.path.join(config.snapshots_path, f"{plate_event_id}.jpg")
    if not os.path.exists(image_path):
        return jsonify({"error": "Image not found"}), 404
    from mimetypes import guess_type

    mimetype, _ = guess_type(image_path)
    return send_file(os.path.abspath(image_path), mimetype=mimetype)


def create_plate_event(
    config,
    plate_event_id,
    event_id=None,
    plate_id=None,
    detected_plate=None,
    fuzzy_score=None,
    confidence=None,
    direction=None,
    identified=None,
    mqtt_message_sent=None,
    status=None,
    detected_at=None,
    identified_at=None,
):

    start_time = time.time()
    now = datetime.now()
    columns = (
        "plate_event_id, event_id, plate_id, detected_plate, fuzzy_score, confidence, direction, "
        "identified, mqtt_message_sent, status, detected_at, identified_at, created_at, updated_at"
    )
    values = [
        plate_event_id,
        event_id,
        plate_id,
        detected_plate,
        fuzzy_score,
        confidence,
        direction,
        identified,
        mqtt_message_sent,
        status,
        detected_at,
        identified_at,
        now,
        now,
    ]
    insert_into_table(config, columns=columns, values=values, table=config.plate_events_table_name)
    append_timings("create_plate_event", time.time() - start_time)


def update_plate_event(
    config,
    plate_event_id,
    event_id=None,
    plate_id=None,
    detected_plate=None,
    fuzzy_score=None,
    confidence=None,
    direction=None,
    identified=None,
    mqtt_message_sent=None,
    status=None,
    detected_at=None,
    identified_at=None,
):
    start_time = time.time()

    # Map column names to values (excluding event_id)
    columns_values = {
        "event_id": event_id,
        "plate_id": plate_id,
        "detected_plate": detected_plate,
        "fuzzy_score": fuzzy_score,
        "updated_at": datetime.now(),
        "confidence": confidence,
        "direction": direction,
        "identified": identified,
        "mqtt_message_sent": mqtt_message_sent,
        "status": status,
        "detected_at": detected_at,
        "identified_at": identified_at,
    }

    set_columns = {k: v for k, v in columns_values.items() if v is not None}
    set_clause = ", ".join(f"{col} = ?" for col in set_columns.keys()) if set_columns else ""
    where_clause = "plate_event_id = ?"
    params = list(set_columns.values()) + [plate_event_id]
    update_table(
        config,
        set_clause=set_clause,
        where=where_clause,
        params=params,
        table=config.plate_events_table_name,
    )
    append_timings("update_plate_event", time.time() - start_time)
