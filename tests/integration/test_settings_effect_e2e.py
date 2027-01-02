"""Settings-effect and metrics integration tests against the built Docker image.

All tests use the real ``PUT /config`` endpoint + ``POST /restart`` (the same
contract as the Settings page) and verify observable effects where possible:
event window cut, frame skip, resize factor, event retrigger block, motion
threshold / object filtering, MQTT discovery/manufacturer/reset/port/auth,
webhook destination, notification zone filtering, camera polygon zones,
guest-plate expiry actions, retention/keep-min cleanup, logging level,
server host/port and secrets masking. Metrics snapshots are checked for
settings whose effect is not directly observable in a single event.
"""
import json
import os
import sqlite3
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import pytest

pytestmark = pytest.mark.integration

BASE_URL = (os.getenv("PLATEBOOK_LIVE_URL") or "").strip().rstrip("/")
if not BASE_URL:
    pytest.skip("PLATEBOOK_LIVE_URL is not set (settings Docker integration skipped)",
                allow_module_level=True)

from _integration_utils import (  # noqa: E402
    MqttClient,
    TEST_PLATE,
    apply_settings_and_restart,
    assert_mqtt_detection_published,
    assert_snapshot_available,
    continuous_event_epoch_ms,
    ensure_registered_plate,
    existing_event_ids,
    get_config,
    get_json,
    parse_timestamp,
    post_json_form,
    request,
    restart_app,
    update_config,
    wait_for,
    wait_for_event_finished,
    wait_for_identified_event,
    wait_for_new_event,
    wait_for_webhook_payload,
    webhook_posts,
    webhook_reset,
)

CONFIG_DIR_ENV = os.getenv("PLATEBOOK_IT_CONFIG_DIR") or ""

BASE_SETTINGS = {
    "detection_mode": "continuous",
    "fuzzy_match": 0.9,
    "frigate_host": "frigate",
    "frigate_port": 5000,
    "frigate_auth_enabled": False,
    "frigate_username": "",
    "frigate_password": "",
    "frigate_mqtt_topic": "frigate",
    "mqtt_server": "mosquitto",
    "mqtt_port": 1883,
    "mqtt_auth_enabled": False,
    "mqtt_username": "",
    "mqtt_password": "",
    "discovery_topic": "homeassistant",
    "manufacturer": "PlateBook",
    "destination_type": "mqtt",
    "webhook_url": "",
    "mqtt_use_frigate": True,
    "mqtt_destination_server": "mosquitto",
    "mqtt_destination_port": 1883,
    "mqtt_destination_auth_enabled": False,
    "mqtt_destination_username": "",
    "mqtt_destination_password": "",
    "notification_zones": [],
    "server_host": "127.0.0.1",
    "server_port": 5556,
    "days_to_keep_media": 7,
    "keep_min_events": 50,
    "schedular_interval_in_minutes": 60,
    "log_max_mb": 10,
    "log_backups": 3,
    "logger_level": "INFO",
    "binary_sensor_reset_in_sec": 5,
    "detection_resize_factor": 1.0,
    "frame_skip": 5,
    "detection_timeout_in_sec": 60,
    "continuous_motion_threshold": 20,
    "continuous_event_window_sec": 8,
    "continuous_vehicle_model": "rf-detr-nano-384-coco",
    "continuous_retrigger_sec": 0,
    "continuous_vehicle_confidence": 0.3,
    "continuous_direction_growth": 15.0,
    "objects": ["car", "motorcycle", "bus", "truck"],
    "guest_plate_expiry_hours": 24,
    "guest_plate_expiry_action": "disable",
    "fast_alpr": {
        "plate_detector_model": "yolo-v9-t-640-license-plate-end2end",
        "ocr_model": "cct-s-v2-global-model",
    },
}

BASE_CAMERA = {
    "name": "gate",
    "rtsp_url": "rtsp://go2rtc:8554/plate_test",
    "video_file_name": None,
    "enabled": True,
    "zones": [],
    "polygons": [],
    "direction_invert": False,
}

GATE_POLYGONS = [{
    "name": "Gate",
    "points": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
}]


def _apply_base(overrides=None, camera_overrides=None, expected_mode="continuous"):
    updates = {**BASE_SETTINGS, **(overrides or {})}
    camera = {**BASE_CAMERA, **(camera_overrides or {})}
    return apply_settings_and_restart(
        updates, camera_patch=camera, expected_mode=expected_mode,
    )


def _event_rows():
    status, data = get_json("/api/events?limit=100&offset=0")
    assert status == 200 and isinstance(data, dict), data
    return data.get("rows", []) or []


def _events_after_epoch(epoch_ms):
    return [
        row for row in _event_rows()
        if (continuous_event_epoch_ms(row.get("event_id")) or 0) > epoch_ms
    ]


def test_event_window_change_restart_and_metrics_snapshot():
    overrides = {
        "continuous_event_window_sec": 2,
        "frame_skip": 4,
        "detection_resize_factor": 0.75,
        "continuous_vehicle_confidence": 0.3,
        "continuous_direction_growth": 25.0,
        "continuous_retrigger_sec": 30,
        "fuzzy_match": 0.92,
        "detection_timeout_in_sec": 45,
        "binary_sensor_reset_in_sec": 7,
        "schedular_interval_in_minutes": 90,
        "days_to_keep_media": 3,
    }
    old_ids, epoch, reloaded = _apply_base(overrides)
    for key, expected in overrides.items():
        assert reloaded["plate_recogniser"][key] == expected, key

    row = wait_for_new_event(exclude_event_ids=old_ids, min_event_epoch_ms=epoch,
                             camera="gate", timeout=120)
    event_id = row["event_id"]
    finished_row = wait_for_event_finished(event_id, timeout=90)
    duration = (
        parse_timestamp(finished_row["finished_at"])
        - parse_timestamp(finished_row["created_at"])
    ).total_seconds()
    window = overrides["continuous_event_window_sec"]
    assert 1.0 <= duration <= 4.5, (
        f"event window {window}s not applied — event lasted {duration:.2f}s"
    )

    status, metrics = get_json("/api/metrics/" + quote(event_id, safe=""))
    assert status == 200 and isinstance(metrics, dict), metrics
    assert metrics.get("event_type") == "continuous", metrics
    settings = metrics.get("settings") or {}
    expected_settings = {
        "continuous_event_window_sec": overrides["continuous_event_window_sec"],
        "frame_skip": overrides["frame_skip"],
        "continuous_vehicle_confidence": overrides["continuous_vehicle_confidence"],
        "continuous_direction_growth": overrides["continuous_direction_growth"],
        "continuous_retrigger_sec": overrides["continuous_retrigger_sec"],
        "continuous_motion_threshold": BASE_SETTINGS["continuous_motion_threshold"],
        "fuzzy_match": overrides["fuzzy_match"],
        "detection_timeout_in_sec": overrides["detection_timeout_in_sec"],
        "binary_sensor_reset_in_sec": overrides["binary_sensor_reset_in_sec"],
        "schedular_interval_in_minutes": overrides["schedular_interval_in_minutes"],
        "days_to_keep_media": overrides["days_to_keep_media"],
        "detection_mode": "continuous",
    }
    for key, expected in expected_settings.items():
        assert settings.get(key) == expected, (key, settings.get(key), expected)
    assert float(settings.get("resize_factor") or 0) == pytest.approx(
        overrides["detection_resize_factor"])

    timings = metrics.get("timings") or {}
    assert timings.get("processed_every") == overrides["frame_skip"], timings
    assert float(timings.get("resize_factor") or 0) == pytest.approx(
        overrides["detection_resize_factor"])  # timings
    assert timings.get("source_resolution") == "1280x720", timings
    assert timings.get("processing_resolution") == "960x540", timings
    frames_total = int(timings.get("frames_total") or 0)
    assert frames_total >= 1, timings
    assert int(timings.get("frames_processed") or 0) == frames_total // overrides["frame_skip"], timings
    # The event list embeds the same metrics snapshot used by Event Details.
    list_metrics = (finished_row.get("metrics") or {}).get("settings") or {}
    assert list_metrics.get("continuous_event_window_sec") == window, list_metrics


def test_mqtt_output_settings_effect_on_new_event():
    mqtt = MqttClient(topic="platebook_it_test/#").start()
    try:
        overrides = {
            "continuous_event_window_sec": 8,
            "continuous_retrigger_sec": 0,
            "mqtt_port": 1884,  # second Mosquitto listener proves the port setting
            "discovery_topic": "platebook_it_test",
            "manufacturer": "PlateBook Integration",
            "binary_sensor_reset_in_sec": 2,
            "logger_level": "DEBUG",
            "server_host": "localhost",
        }
        old_ids, epoch, _ = _apply_base(overrides)
        row, plate_event = wait_for_identified_event(
            camera="gate", plate_number=TEST_PLATE,
            exclude_event_ids=old_ids, min_event_epoch_ms=epoch, timeout=120,
        )
        assert plate_event["snapshot"].startswith("http://localhost:5556/plate-events/snapshot/")
        assert_snapshot_available(plate_event)
        assert_mqtt_detection_published(
            mqtt, plate_event, TEST_PLATE,
            base_topic="platebook_it_test",
            manufacturer="PlateBook Integration",
            reset_timeout=2,
        )
        status, logs = get_json("/logs?lines=3000&hide_access=true&level=DEBUG")
        assert status == 200 and isinstance(logs, dict), logs
        lines = logs.get("lines") or []
        assert any("[DEBUG]" in line for line in lines), "logger_level=DEBUG not applied"
    finally:
        mqtt.stop()


def test_mqtt_destination_auth_settings_effect():
    mqtt = MqttClient(
        topic="platebook_it_auth/#", host="127.0.0.1", port=1885,
        username="platebook", password="secret",
    ).start()
    try:
        overrides = {
            "continuous_event_window_sec": 8,
            "continuous_retrigger_sec": 0,
            "mqtt_use_frigate": False,
            "mqtt_destination_server": "mosquitto-auth",
            "mqtt_destination_port": 1885,
            "mqtt_destination_auth_enabled": True,
            "mqtt_destination_username": "platebook",
            "mqtt_destination_password": "secret",
            "discovery_topic": "platebook_it_auth",
            "manufacturer": "PlateBook DestAuth",
        }
        old_ids, epoch, reloaded = _apply_base(overrides)
        # Non-empty secret is masked on API reads.
        assert reloaded["plate_recogniser"]["mqtt_destination_password"] == "********"
        row, plate_event = wait_for_identified_event(
            camera="gate", plate_number=TEST_PLATE,
            exclude_event_ids=old_ids, min_event_epoch_ms=epoch, timeout=120,
        )
        assert_snapshot_available(plate_event)
        assert_mqtt_detection_published(
            mqtt, plate_event, TEST_PLATE,
            base_topic="platebook_it_auth", manufacturer="PlateBook DestAuth",
        )
    finally:
        mqtt.stop()


def test_webhook_destination_and_zone_filter_effect():
    # Phase 1: webhook destination, zone Gate polygon, notification zone Gate -> delivered
    overrides = {
        "destination_type": "webhook",
        "webhook_url": "http://webhook:8099/webhook",
        "notification_zones": ["Gate"],
        "continuous_event_window_sec": 8,
        "continuous_retrigger_sec": 0,
    }
    old_ids, epoch, _ = _apply_base(
        overrides, camera_overrides={"zones": ["Gate"], "polygons": GATE_POLYGONS},
    )
    webhook_reset()
    payload = wait_for_webhook_payload(
        plate_number=TEST_PLATE, exclude_event_ids=old_ids,
        min_event_epoch_ms=epoch, timeout=120,
    )
    event_id = payload["frigate_event_id"]
    assert payload.get("identified") is True, payload
    assert payload.get("vehicle_plate", "").upper() == TEST_PLATE, payload
    assert payload.get("camera_name") == "gate", payload
    assert "Gate" in str(payload.get("entered_zones") or ""), payload
    assert payload.get("vehicle_owner") == "CI", payload
    assert payload.get("vehicle_brand") == "Integration", payload
    assert float(payload.get("fuzzy_score") or 0) >= 0.9, payload
    image_path = payload.get("image_path") or ""
    assert image_path.startswith("http://127.0.0.1:5556/plate-events/snapshot/"), payload
    status, headers, body = request("GET", image_path)
    assert status == 200 and "image" in headers.get("Content-Type", "").lower()
    assert body.startswith(b"\xff\xd8")
    status, pe_list = get_json("/plate-events/" + quote(event_id, safe=""))
    assert status == 200 and pe_list
    assert any(pe.get("identified") == 1 and pe.get("status") == "published" for pe in pe_list), pe_list

    # Phase 2: non-matching notification zone -> detected/identified but zone_filtered, no webhook
    overrides_blocked = {**overrides, "notification_zones": ["Other"]}
    old_ids, epoch, _ = _apply_base(
        overrides_blocked, camera_overrides={"zones": ["Gate"], "polygons": GATE_POLYGONS},
    )
    webhook_reset()
    row, plate_event = wait_for_identified_event(
        camera="gate", plate_number=TEST_PLATE,
        exclude_event_ids=old_ids, min_event_epoch_ms=epoch, timeout=120,
    )
    blocked_event_id = row["event_id"]
    assert plate_event.get("status") == "zone_filtered", plate_event
    assert not plate_event.get("mqtt_message_sent"), plate_event
    time.sleep(2)
    assert not any(p.get("frigate_event_id") == blocked_event_id for p in webhook_posts()), (
        "zone_filtered event must not be POSTed to the webhook"
    )


def test_motion_threshold_and_objects_filter_events():
    # High motion threshold -> no event at all
    old_ids, epoch, _ = _apply_base({
        "continuous_motion_threshold": 10000,
        "continuous_event_window_sec": 4,
        "continuous_retrigger_sec": 0,
    })
    time.sleep(8)
    assert not _events_after_epoch(epoch), (
        "continuous_motion_threshold=10000 should suppress motion-triggered events"
    )

    # objects without "car" -> vehicle gate rejects the car, no event
    old_ids, epoch, _ = _apply_base({
        "continuous_motion_threshold": 20,
        "objects": ["bus"],
        "continuous_event_window_sec": 4,
        "continuous_retrigger_sec": 0,
    })
    time.sleep(8)
    assert not _events_after_epoch(epoch), (
        "objects=['bus'] should reject the car-only test stream"
    )

    # camera enabled=false -> watcher stands by, no events
    old_ids, epoch, _ = _apply_base({}, camera_overrides={"enabled": False})
    time.sleep(5)
    assert not _events_after_epoch(epoch), (
        "disabled camera must not produce events"
    )


def test_continuous_retrigger_sec_blocks_next_event():
    overrides = {
        "continuous_event_window_sec": 4,
        "continuous_retrigger_sec": 12,
        "frame_skip": 4,
        "detection_resize_factor": 1.0,
        "continuous_vehicle_confidence": 0.3,
        "continuous_motion_threshold": 20,
        "objects": ["car", "motorcycle", "bus", "truck"],
    }
    old_ids, epoch, _ = _apply_base(overrides)
    row1, _ = wait_for_identified_event(
        camera="gate", plate_number=TEST_PLATE,
        exclude_event_ids=old_ids, min_event_epoch_ms=epoch, timeout=120,
    )
    event1_id = row1["event_id"]
    event1_created = parse_timestamp(row1["created_at"])
    finished1 = wait_for_event_finished(event1_id, timeout=90)
    assert finished1.get("finished_at")
    baseline_ids = existing_event_ids()
    # Retrigger is 12s from the trigger; the 4s window leaves ~8s of block.
    time.sleep(6)
    assert existing_event_ids() == baseline_ids, (
        "continuous_retrigger_sec=12 should block a second event after the first one"
    )
    row2 = wait_for_new_event(
        exclude_event_ids=baseline_ids, camera="gate", timeout=30,
    )
    event2_created = parse_timestamp(row2["created_at"])
    gap = (event2_created - event1_created).total_seconds()
    assert 9.0 <= gap <= 30.0, f"retrigger gap {gap:.2f}s for configured 12s"


def test_guest_plate_expiry_settings_and_cleanup_on_restart():
    overrides = {
        "guest_plate_expiry_hours": 3,
        "guest_plate_expiry_action": "disable",
    }
    _apply_base(overrides, camera_overrides={"enabled": False})

    # Default guest expiry uses guest_plate_expiry_hours
    number = "GT" + uuid.uuid4().hex[:7].upper()
    status, created, body = post_json_form("/plates", {
        "number": number, "vehicle_brand": "Guest", "vehicle_model": "Car",
        "vehicle_owner": "Visitor", "enabled": "1", "is_guest": "1",
    })
    assert status == 200, body[:300]
    default_plate_id = created["plate_id"]
    expires_at = parse_timestamp(created["expires_at"])
    created_at = parse_timestamp(created["created_at"])
    hours = (expires_at - created_at).total_seconds() / 3600.0
    assert 2.75 <= hours <= 3.25, (created["expires_at"], hours)
    status, _, _ = request("DELETE", "/plates/" + default_plate_id)
    assert status == 200

    # Expired guest with action=disable is retained but disabled on startup cleanup
    number_disable = "GD" + uuid.uuid4().hex[:7].upper()
    status, created_disable, body = post_json_form("/plates", {
        "number": number_disable, "vehicle_brand": "Guest", "vehicle_model": "Car",
        "vehicle_owner": "Visitor", "enabled": "1", "is_guest": "1",
        "expiry_hours": "0.0006",
    })
    assert status == 200, body[:300]
    disable_id = created_disable["plate_id"]
    time.sleep(2.5)
    restart_app(expected_mode="continuous")
    status, plates = get_json("/plates")
    assert status == 200
    found = next((p for p in plates if p.get("plate_id") == disable_id), None)
    assert found is not None, "disable action should retain the expired guest plate"
    assert int(found.get("enabled") or 0) == 0, found
    status, _, _ = request("DELETE", "/plates/" + disable_id)
    assert status == 200

    # Action=delete removes the expired guest plate on startup cleanup
    overrides_delete = {**overrides, "guest_plate_expiry_action": "delete"}
    _apply_base(overrides_delete, camera_overrides={"enabled": False})
    number_delete = "GE" + uuid.uuid4().hex[:7].upper()
    status, created_delete, body = post_json_form("/plates", {
        "number": number_delete, "vehicle_brand": "Guest", "vehicle_model": "Car",
        "vehicle_owner": "Visitor", "enabled": "1", "is_guest": "1",
        "expiry_hours": "0.0006",
    })
    assert status == 200, body[:300]
    delete_id = created_delete["plate_id"]
    time.sleep(2.5)
    restart_app(expected_mode="continuous")
    status, plates = get_json("/plates")
    assert status == 200
    assert not any(p.get("plate_id") == delete_id for p in plates), (
        "delete action should remove the expired guest plate"
    )


def test_model_selection_settings_restart_and_metrics():
    overrides = {
        "continuous_event_window_sec": 3,
        "frame_skip": 5,
        "detection_resize_factor": 1.0,
        "continuous_vehicle_confidence": 0.3,
        "continuous_retrigger_sec": 0,
        "continuous_vehicle_model": "rf-detr-small-512-coco",
        "fast_alpr": {
            "plate_detector_model": "yolo-v9-t-384-license-plate-end2end",
            "ocr_model": "cct-xs-v2-global-model",
        },
    }
    old_ids, epoch, reloaded = _apply_base(overrides)
    pr = reloaded["plate_recogniser"]
    assert pr["continuous_vehicle_model"] == "rf-detr-small-512-coco"
    assert pr["fast_alpr"] == overrides["fast_alpr"]
    row = wait_for_new_event(
        exclude_event_ids=old_ids, min_event_epoch_ms=epoch,
        camera="gate", timeout=240,
    )
    event_id = row["event_id"]
    wait_for_event_finished(event_id, timeout=120)
    status, metrics = get_json("/api/metrics/" + quote(event_id, safe=""))
    assert status == 200 and isinstance(metrics, dict), metrics
    models = metrics.get("models") or {}
    assert models.get("plate_detector_model") == "yolo-v9-t-384-license-plate-end2end", models
    assert models.get("ocr_model") == "cct-xs-v2-global-model", models
    assert models.get("vehicle_model") == "rf-detr-small-512-coco", models


def test_retention_and_keep_min_events_settings_effect():
    if not CONFIG_DIR_ENV:
        pytest.skip("PLATEBOOK_IT_CONFIG_DIR is not set (retention DB seeding skipped)")
    config_dir = Path(CONFIG_DIR_ENV)
    assert config_dir.is_dir(), config_dir

    _apply_base({}, camera_overrides={"enabled": False})
    # Clear any live events first so the seeded rows are the complete set.
    for _ in range(10):
        status, data = get_json("/api/events?limit=100&offset=0")
        assert status == 200
        rows = data.get("rows") or []
        if not rows:
            break
        for row in rows:
            request("DELETE", "/events/" + quote(row["event_id"], safe=""))
        time.sleep(0.2)
    status, data = get_json("/api/events?limit=100&offset=0")
    assert status == 200 and not (data.get("rows") or []), data

    now = datetime.now()
    old_base = now - timedelta(days=10)
    fmt = "%Y-%m-%d %H:%M:%S.%f"
    run_id = uuid.uuid4().hex[:6]
    seeded_events = [f"old-event-{run_id}-{i}" for i in range(5)]
    seeded_plate_events = [f"old-pe-{run_id}-{i}" for i in range(5)]
    db = sqlite3.connect(config_dir / "platebook.db")
    try:
        for i, event_id in enumerate(seeded_events):
            ts = (old_base + timedelta(minutes=i)).strftime(fmt)
            db.execute(
                "INSERT INTO events (event_id, message, camera_name, finished_at, "
                "event_processing, plate_found, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (event_id, json.dumps({"type": "continuous", "camera": "gate"}),
                 "gate", ts, 2, 0, ts, ts),
            )
            pe_id = seeded_plate_events[i]
            db.execute(
                "INSERT INTO plate_events (plate_event_id, event_id, plate_id, "
                "detected_plate, fuzzy_score, confidence, direction, identified, "
                "mqtt_message_sent, status, detected_at, identified_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (pe_id, event_id, None, "OLD000", None, "90%", None, 0, 0,
                 "unmatched", ts, None, ts, ts),
            )
            snaps = config_dir / "snapshots"
            clips = config_dir / "clips"
            snaps.mkdir(exist_ok=True)
            clips.mkdir(exist_ok=True)
            (snaps / f"{pe_id}.jpg").write_bytes(b"\xff\xd8old\xff\xd9")
            (clips / f"{event_id}.mp4").write_bytes(b"fake-old-clip")
        db.commit()
    finally:
        db.close()
    mdb = sqlite3.connect(config_dir / "metrics.db")
    try:
        for i, event_id in enumerate(seeded_events):
            ts = (old_base + timedelta(minutes=i)).strftime(fmt)
            mdb.execute(
                "INSERT OR REPLACE INTO event_metrics (event_id, detected_at, event_type, "
                "mode, camera, status, headroom, plate_detector_model, ocr_model, "
                "vehicle_model, settings, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (event_id, ts, "continuous", "continuous", "gate", "ok", 1.0,
                 "detector", "ocr", "vehicle", json.dumps({}),
                 json.dumps({"timings": {}, "assessment": {}, "extra": {}})),
            )
        mdb.commit()
    finally:
        mdb.close()

    # Restart triggers the startup cleanup with the new retention settings.
    _apply_base({
        "days_to_keep_media": 1,
        "keep_min_events": 2,
    }, camera_overrides={"enabled": False})

    rows = _event_rows()
    remaining_ids = {row["event_id"] for row in rows}
    expected_kept = set(seeded_events[-2:])
    assert remaining_ids == expected_kept, (
        f"expected newest 2 protected events {expected_kept}, got {remaining_ids}"
    )
    for i, event_id in enumerate(seeded_events):
        pe_id = seeded_plate_events[i]
        clip = config_dir / "clips" / f"{event_id}.mp4"
        snap = config_dir / "snapshots" / f"{pe_id}.jpg"
        if i >= 3:
            assert clip.exists(), f"protected clip missing: {clip}"
            assert snap.exists(), f"protected snapshot missing: {snap}"
            status, detail = get_json("/api/metrics/" + event_id)
            assert status == 200, (event_id, detail)
            status, pe_list = get_json("/plate-events/" + event_id)
            assert status == 200 and pe_list, (event_id, pe_list)
        else:
            assert not clip.exists(), f"aged clip still present: {clip}"
            assert not snap.exists(), f"aged snapshot still present: {snap}"
            status, _ = get_json("/api/metrics/" + event_id)
            assert status == 404, f"aged metrics still present for {event_id}"
            status, pe_list = get_json("/plate-events/" + event_id)
            assert status == 200 and not pe_list, (event_id, pe_list)
    # Leave the protected seeded events; later settings tests keep them via
    # keep_min_events and the server-port test uses their snapshot URLs.


def test_secret_masking_and_remaining_config_fields_roundtrip():
    overrides = {
        "frigate_host": "frigate-it",
        "frigate_port": 5001,
        "frigate_auth_enabled": True,
        "frigate_username": "friguser",
        "frigate_password": "frigsecret",
        "frigate_mqtt_topic": "frigate_custom",
        "mqtt_username": "mquser",
        "mqtt_password": "mqsecret",
        "mqtt_auth_enabled": False,
        "mqtt_destination_username": "duser",
        "mqtt_destination_password": "dsecret",
        "mqtt_destination_auth_enabled": False,
        "mqtt_destination_server": "mosquitto",
        "mqtt_destination_port": 1884,
        "log_max_mb": 20,
        "log_backups": 4,
        "logger_level": "WARNING",
        "guest_plate_expiry_hours": 12,
        "guest_plate_expiry_action": "delete",
        "schedular_interval_in_minutes": 90,
        "days_to_keep_media": 4,
        "keep_min_events": 7,
        "binary_sensor_reset_in_sec": 9,
        "server_host": "127.0.0.1",
        "server_port": 5556,
    }
    _, _, reloaded = _apply_base(
        overrides, camera_overrides={"enabled": False},
    )
    pr = reloaded["plate_recogniser"]
    for key, expected in overrides.items():
        if key in ("frigate_password", "mqtt_password", "mqtt_destination_password"):
            assert pr.get(key) == "********", (key, pr.get(key))
        else:
            assert pr.get(key) == expected, (key, pr.get(key), expected)

    # The masked config HTML must not leak secrets.
    status, headers, body = request("GET", "/partials/config", headers={"Accept": "text/html"})
    assert status == 200 and "text/html" in headers.get("Content-Type", "")
    html = body.decode("utf-8", "replace")
    for secret in ("frigsecret", "mqsecret", "dsecret"):
        assert secret not in html, f"secret leaked in /partials/config: {secret}"

    if CONFIG_DIR_ENV:
        import yaml
        saved_path = Path(CONFIG_DIR_ENV) / "config.yml"
        saved = yaml.safe_load(saved_path.read_text())
        saved_pr = saved["plate_recogniser"]
        assert saved_pr["frigate_password"] == "frigsecret"
        assert saved_pr["mqtt_password"] == "mqsecret"
        assert saved_pr["mqtt_destination_password"] == "dsecret"

        # Submitting the masked values back (like the Settings page Save)
        # must preserve the real secrets on disk, not store the mask.
        masked_cfg = get_config()
        status, _, body = request("PUT", "/config", json_body=masked_cfg)
        assert status == 200, body[:300]
        saved = yaml.safe_load(saved_path.read_text())
        saved_pr = saved["plate_recogniser"]
        assert saved_pr["frigate_password"] == "frigsecret"
        assert saved_pr["mqtt_password"] == "mqsecret"
        assert saved_pr["mqtt_destination_password"] == "dsecret"

    # Camera fields round-trip: name, rtsp_url, enabled, zones, polygons,
    # direction_invert.
    cfg_now = get_config()
    original_cameras = json.loads(json.dumps(cfg_now["plate_recogniser"]["cameras"]))
    extra_camera = {
        "name": "extra_cam",
        "rtsp_url": "rtsp://127.0.0.1:8554/extra",
        "video_file_name": "",
        "enabled": False,
        "zones": ["Driveway"],
        "polygons": [{
            "name": "Driveway",
            "points": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
        }],
        "direction_invert": True,
    }
    cfg_now["plate_recogniser"]["cameras"].append(extra_camera)
    status, _, body = request("PUT", "/config", json_body=cfg_now)
    assert status == 200, body[:300]
    saved_cams = get_config()["plate_recogniser"]["cameras"]
    saved_extra = next((c for c in saved_cams if c.get("name") == "extra_cam"), None)
    assert saved_extra is not None, saved_cams
    assert saved_extra["rtsp_url"] == extra_camera["rtsp_url"]
    assert saved_extra["enabled"] is False
    assert saved_extra["zones"] == ["Driveway"]
    assert saved_extra["polygons"] == extra_camera["polygons"]
    assert saved_extra["direction_invert"] is True
    cfg_restore = get_config()
    cfg_restore["plate_recogniser"]["cameras"] = original_cameras
    status, _, body = request("PUT", "/config", json_body=cfg_restore)
    assert status == 200, body[:300]
    restored_cams = get_config()["plate_recogniser"]["cameras"]
    assert [c["name"] for c in restored_cams] == [c["name"] for c in original_cameras]

    # Model choices and MQTT auth flag round-trip through the API (no restart
    # so the test doesn't need to download extra models).
    model_updates = {
        "fast_alpr": {
            "plate_detector_model": "yolo-v9-t-384-license-plate-end2end",
            "ocr_model": "cct-xs-v2-global-model",
        },
        "continuous_vehicle_model": "rf-detr-small-512-coco",
        "mqtt_auth_enabled": True,
        "mqtt_username": "mquser2",
        "mqtt_password": "mqsecret2",
        "mqtt_port": 1884,
    }
    updated = update_config(model_updates)
    pr2 = updated["plate_recogniser"]
    assert pr2["fast_alpr"] == model_updates["fast_alpr"], pr2.get("fast_alpr")
    assert pr2["continuous_vehicle_model"] == "rf-detr-small-512-coco"
    assert pr2["mqtt_auth_enabled"] is True
    assert pr2["mqtt_username"] == "mquser2"
    assert pr2["mqtt_password"] == "********"
    assert pr2["mqtt_port"] == 1884
    # Restore baseline values (the next test restarts with them).
    update_config(BASE_SETTINGS)


def test_frigate_clip_http_auth_settings_effect():
    if not CONFIG_DIR_ENV:
        pytest.skip("PLATEBOOK_IT_CONFIG_DIR is not set (frigate clip test skipped)")
    config_dir = Path(CONFIG_DIR_ENV)
    _apply_base({}, camera_overrides={"enabled": False})
    event_id = "frigate-clip-auth-" + uuid.uuid4().hex[:10]
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
    db = sqlite3.connect(config_dir / "platebook.db")
    try:
        db.execute(
            "INSERT INTO events (event_id, message, camera_name, finished_at, "
            "event_processing, plate_found, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (event_id, json.dumps({"type": "frigate", "camera": "gate"}),
             "gate", ts, 2, 0, ts, ts),
        )
        db.commit()
    finally:
        db.close()
    clip_url = "/events/clip/" + quote(event_id, safe="")
    try:
        # Wrong Frigate credentials with auth enabled -> upstream 401 -> 404.
        update_config({
            **BASE_SETTINGS,
            "frigate_host": "webhook",
            "frigate_port": 8099,
            "frigate_auth_enabled": True,
            "frigate_username": "friger",
            "frigate_password": "wrong",
        })
        status, _, _ = request("GET", clip_url)
        assert status == 404, "wrong Frigate credentials should fail clip fetch"

        # Correct host/port/credentials -> mock Frigate login + clip -> 200.
        update_config({
            **BASE_SETTINGS,
            "frigate_host": "webhook",
            "frigate_port": 8099,
            "frigate_auth_enabled": True,
            "frigate_username": "friger",
            "frigate_password": "frigsecret",
        })
        status, headers, body = request("GET", clip_url)
        assert status == 200, (status, body[:200])
        assert "video" in headers.get("Content-Type", "").lower()
        assert b"mock-frigate-clip-frame" in body
    finally:
        request("DELETE", "/events/" + quote(event_id, safe=""))
        update_config(BASE_SETTINGS)


def test_server_port_setting_moves_listener_and_snapshot_urls():
    cfg = get_config()
    pr = cfg["plate_recogniser"]
    pr.update({**BASE_SETTINGS, "server_port": 5555, "server_host": "localhost"})
    pr["cameras"][0].update({**BASE_CAMERA, "enabled": False})
    status, _, body = request("PUT", "/config", json_body=cfg)
    assert status == 200, body[:300]
    status, _, body = request("POST", "/restart")
    assert status == 200, body[:300]

    new_base = "http://127.0.0.1:5555"

    def new_listener_ready():
        try:
            st, _, raw = request("GET", new_base + "/status", timeout=5)
            if st != 200:
                return None
            data = json.loads(raw.decode("utf-8"))
            if data.get("running") and data.get("mode") == "continuous":
                return data
        except Exception:
            return None
        return None

    wait_for("PlateBook listener on server_port=5555", new_listener_ready,
             timeout=120, interval=1.0)
    status, _, raw = request("GET", new_base + "/config")
    assert status == 200
    new_cfg = json.loads(raw.decode("utf-8"))
    assert new_cfg["plate_recogniser"]["server_port"] == 5555
    assert new_cfg["plate_recogniser"]["server_host"] == "localhost"

    status, _, raw = request("GET", new_base + "/api/events?limit=100&offset=0")
    assert status == 200
    events = json.loads(raw.decode("utf-8")).get("rows") or []
    found_snapshot = None
    for row in events:
        status, _, raw = request(
            "GET", new_base + "/plate-events/" + quote(row["event_id"], safe=""))
        if status != 200:
            continue
        for pe in json.loads(raw.decode("utf-8")):
            snap = pe.get("snapshot")
            if snap:
                found_snapshot = snap
                break
        if found_snapshot:
            break
    assert found_snapshot, "expected at least one existing plate-event snapshot"
    assert found_snapshot.startswith("http://localhost:5555/plate-events/snapshot/"), found_snapshot
    status, headers, body = request("GET", found_snapshot)
    assert status == 200 and "image" in headers.get("Content-Type", "").lower()
    assert body.startswith(b"\xff\xd8")
