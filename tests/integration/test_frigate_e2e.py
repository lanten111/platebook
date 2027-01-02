"""End-to-end Frigate-mode test against the built Docker image.

Starts from a real Frigate MQTT event published to the CI Mosquitto broker;
PlateBook must consume it, read the go2rtc RTSP test stream and publish the
matched plate to Home Assistant discovery/state topics.
"""
import json
import os
import uuid
from urllib.parse import quote

import pytest

pytestmark = pytest.mark.integration

BASE_URL = (os.getenv("PLATEBOOK_LIVE_URL") or "").strip().rstrip("/")
if not BASE_URL:
    pytest.skip("PLATEBOOK_LIVE_URL is not set (frigate Docker integration skipped)",
                allow_module_level=True)

from _integration_utils import (  # noqa: E402
    MqttClient,
    TEST_PLATE,
    assert_event_clip_available,
    assert_mqtt_detection_published,
    assert_snapshot_available,
    ensure_registered_plate,
    get_json,
    wait_for,
    wait_for_event_finished,
    wait_for_identified_event,
)


def test_frigate_mqtt_event_is_processed_and_published():
    mqtt = MqttClient(topic="homeassistant/#").start()
    try:
        ensure_registered_plate(TEST_PLATE, vehicle_model="FrigateTest")

        def armed():
            status, data = get_json("/status")
            if status != 200 or not isinstance(data, dict):
                return False
            return data.get("mode") == "frigate" and data.get("running") and \
                "armed" in str(data.get("status") or "").lower()

        wait_for("Frigate MQTT receiver armed", armed, timeout=120, interval=1.0)
        mqtt.mark()

        event_id = "frigate-it-" + uuid.uuid4().hex[:10]
        after = {
            "id": event_id,
            "camera": "gate",
            "label": "car",
            "entered_zones": [],
            "current_zones": [],
        }
        payload = {
            "type": "new",
            "before": {**after, "entered_zones": [], "current_zones": []},
            "after": after,
        }
        mqtt.publish("frigate/events", json.dumps(payload), qos=1)

        row, plate_event = wait_for_identified_event(
            camera="gate", plate_number=TEST_PLATE, event_id=event_id,
        )
        assert row["event_id"] == event_id
        assert row.get("event_type") == "frigate", row
        assert plate_event.get("identified") == 1
        assert plate_event.get("number", "").upper() == TEST_PLATE
        assert float(plate_event.get("fuzzy_score") or 0) >= 0.9

        assert_snapshot_available(plate_event)
        assert_mqtt_detection_published(mqtt, plate_event, TEST_PLATE)
        wait_for_event_finished(event_id)
        assert_event_clip_available(event_id)

        status, metrics = get_json("/api/metrics/" + quote(event_id, safe=""))
        assert status == 200 and isinstance(metrics, dict), metrics
        assert metrics.get("event_type") == "frigate", metrics
        settings = metrics.get("settings") or {}
        assert settings.get("detection_mode") == "frigate", settings
        assert settings.get("frame_skip") == 5, settings
        assert float(settings.get("resize_factor") or 0) == 1.0, settings
        timings = metrics.get("timings") or {}
        assert timings.get("processed_every") == 5, timings
    finally:
        mqtt.stop()
