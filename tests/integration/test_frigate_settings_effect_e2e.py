"""Frigate-mode settings-effect integration tests against the built image.

Covers Frigate MQTT topic, MQTT authentication, discovery topic/manufacturer,
binary reset, object filtering, notification zone filtering, detection
timeout and fuzzy-match disable.
"""
import json
import os
import time
import uuid
from urllib.parse import quote

import pytest

pytestmark = pytest.mark.integration

BASE_URL = (os.getenv("PLATEBOOK_LIVE_URL") or "").strip().rstrip("/")
if not BASE_URL:
    pytest.skip("PLATEBOOK_LIVE_URL is not set (frigate settings integration skipped)",
                allow_module_level=True)

from _integration_utils import (  # noqa: E402
    MqttClient,
    TEST_PLATE,
    apply_settings_and_restart,
    assert_mqtt_detection_published,
    assert_snapshot_available,
    ensure_registered_plate,
    get_config,
    get_json,
    parse_timestamp,
    request,
    wait_for,
    wait_for_event_finished,
    wait_for_identified_event,
)

BASE_SETTINGS = {
    "detection_mode": "frigate",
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
    "continuous_event_window_sec": 20,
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


def _apply_frigate(overrides=None):
    updates = {**BASE_SETTINGS, **(overrides or {})}
    old_ids, epoch, reloaded = apply_settings_and_restart(
        updates, camera_patch=dict(BASE_CAMERA), expected_mode="frigate",
    )

    def armed():
        status, data = get_json("/status")
        if status != 200 or not isinstance(data, dict):
            return False
        return data.get("mode") == "frigate" and data.get("running") and \
            "armed" in str(data.get("status") or "").lower()

    wait_for("Frigate MQTT receiver armed", armed, timeout=60, interval=0.5)
    return old_ids, epoch, reloaded


def _frigate_event(event_id, entered_zones=None, camera="gate", label="car"):
    after = {
        "id": event_id,
        "camera": camera,
        "label": label,
        "entered_zones": list(entered_zones or []),
        "current_zones": list(entered_zones or []),
    }
    return {"type": "new", "before": dict(after), "after": after}


def test_frigate_mqtt_topic_auth_discovery_manufacturer_reset():
    mqtt = MqttClient(
        topic="frigate_it_results/#", host="127.0.0.1", port=1885,
        username="platebook", password="secret",
    ).start()
    try:
        overrides = {
            "frigate_mqtt_topic": "frigate_it_events",
            "mqtt_server": "mosquitto-auth",
            "mqtt_port": 1885,
            "mqtt_auth_enabled": True,
            "mqtt_username": "platebook",
            "mqtt_password": "secret",
            "discovery_topic": "frigate_it_results",
            "manufacturer": "PlateBook Frigate",
            "binary_sensor_reset_in_sec": 2,
        }
        old_ids, epoch, reloaded = _apply_frigate(overrides)
        pr = reloaded["plate_recogniser"]
        assert pr["mqtt_password"] == "********"
        assert pr["mqtt_server"] == "mosquitto-auth"
        assert pr["mqtt_port"] == 1885

        mqtt.mark()
        event_id = "frigate-settings-" + uuid.uuid4().hex[:10]
        mqtt.publish("frigate_it_events/events", json.dumps(_frigate_event(event_id)), qos=1)
        row, plate_event = wait_for_identified_event(
            camera="gate", plate_number=TEST_PLATE, event_id=event_id, timeout=120,
        )
        assert row["event_id"] == event_id
        assert row.get("event_type") == "frigate", row
        assert_snapshot_available(plate_event)
        assert_mqtt_detection_published(
            mqtt, plate_event, TEST_PLATE,
            base_topic="frigate_it_results",
            manufacturer="PlateBook Frigate",
            reset_timeout=2,
        )
        finished = wait_for_event_finished(event_id, timeout=90)
        assert finished.get("finished_at")
        status, metrics = get_json("/api/metrics/" + quote(event_id, safe=""))
        assert status == 200 and isinstance(metrics, dict), metrics
        settings = metrics.get("settings") or {}
        assert settings.get("detection_mode") == "frigate", settings
        assert settings.get("frame_skip") == 5, settings
        assert settings.get("binary_sensor_reset_in_sec") == 2, settings
        assert settings.get("detection_timeout_in_sec") == 60, settings
        assert float(settings.get("fuzzy_match") or 0) == pytest.approx(0.9)
        timings = metrics.get("timings") or {}
        assert timings.get("processed_every") == 5, timings
    finally:
        mqtt.stop()


def test_frigate_objects_filter_and_notification_zones():
    # Phase 1: objects=["bus"] -> car event ignored before event row creation
    _apply_frigate({
        "frigate_mqtt_topic": "frigate_it_events",
        "objects": ["bus"],
    })
    pub = MqttClient(host="127.0.0.1", port=1883).start()
    try:
        ignored_id = "frigate-objects-" + uuid.uuid4().hex[:10]
        pub.publish("frigate_it_events/events", json.dumps(_frigate_event(ignored_id)), qos=1)
        time.sleep(3)
        status, data = get_json("/api/events?limit=100&offset=0")
        assert status == 200
        assert not any(row.get("event_id") == ignored_id for row in data.get("rows") or []), (
            "Frigate event with object label not in objects must be ignored"
        )
    finally:
        pub.stop()

    # Phase 2: notification_zones=["Gate"] filters mismatched events and allows matching ones
    old_ids, epoch, _ = _apply_frigate({
        "frigate_mqtt_topic": "frigate_it_events",
        "discovery_topic": "frigate_zone_results",
        "manufacturer": "PlateBook ZoneIT",
        "notification_zones": ["Gate"],
        "objects": ["car", "motorcycle", "bus", "truck"],
    })
    mqtt = MqttClient(topic="frigate_zone_results/#").start()
    pub = MqttClient(host="127.0.0.1", port=1883).start()
    try:
        mqtt.mark()
        blocked_id = "frigate-zone-blocked-" + uuid.uuid4().hex[:10]
        pub.publish(
            "frigate_it_events/events",
            json.dumps(_frigate_event(blocked_id, entered_zones=[])), qos=1,
        )
        row, pe = wait_for_identified_event(
            camera="gate", plate_number=TEST_PLATE, event_id=blocked_id, timeout=120,
        )
        assert pe.get("status") == "zone_filtered", pe
        assert not pe.get("mqtt_message_sent"), pe
        time.sleep(1.5)
        assert not mqtt.messages_for(
            "frigate_zone_results/sensor/vehicle_data/vehicle_plate/state"
        ), "zone_filtered Frigate event must not publish MQTT"
        wait_for_event_finished(blocked_id, timeout=90)

        mqtt.mark()
        allowed_id = "frigate-zone-allowed-" + uuid.uuid4().hex[:10]
        pub.publish(
            "frigate_it_events/events",
            json.dumps(_frigate_event(allowed_id, entered_zones=["Gate"])), qos=1,
        )
        row2, pe2 = wait_for_identified_event(
            camera="gate", plate_number=TEST_PLATE, event_id=allowed_id, timeout=120,
        )
        assert pe2.get("status") == "published", pe2
        assert_snapshot_available(pe2)
        assert_mqtt_detection_published(
            mqtt, pe2, TEST_PLATE, base_topic="frigate_zone_results",
            manufacturer="PlateBook ZoneIT",
        )
        assert row2.get("event_id") == allowed_id
    finally:
        pub.stop()
        mqtt.stop()


def test_frigate_detection_timeout_and_fuzzy_match_zero():
    old_ids, epoch, _ = _apply_frigate({
        "frigate_mqtt_topic": "frigate_it_events",
        "detection_timeout_in_sec": 3,
        "fuzzy_match": 0,
        "frame_skip": 5,
        "detection_resize_factor": 1.0,
    })
    pub = MqttClient(host="127.0.0.1", port=1883).start()
    try:
        event_id = "frigate-timeout-" + uuid.uuid4().hex[:10]
        pub.publish("frigate_it_events/events", json.dumps(_frigate_event(event_id)), qos=1)
        finished = wait_for_event_finished(event_id, timeout=30)
        duration = (
            parse_timestamp(finished["finished_at"])
            - parse_timestamp(finished["created_at"])
        ).total_seconds()
        assert 1.5 <= duration <= 10.0, (
            f"detection_timeout_in_sec=3 but event ran {duration:.2f}s"
        )
        status, pe_list = get_json("/plate-events/" + quote(event_id, safe=""))
        assert status == 200
        assert all(pe.get("identified") != 1 for pe in pe_list or []), pe_list
        status, metrics = get_json("/api/metrics/" + quote(event_id, safe=""))
        assert status == 200 and isinstance(metrics, dict), metrics
        settings = metrics.get("settings") or {}
        assert settings.get("detection_timeout_in_sec") == 3, settings
        assert float(settings.get("fuzzy_match") or 0) == pytest.approx(0.0)
        assert metrics.get("event_type") == "frigate", metrics
    finally:
        pub.stop()
