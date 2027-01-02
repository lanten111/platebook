"""End-to-end continuous-mode test against the built Docker image.

Requires the CI stack (PlateBook container + go2rtc RTSP relay + Mosquitto)
and is skipped when PLATEBOOK_LIVE_URL is not set.
"""
import os

import pytest

pytestmark = pytest.mark.integration

BASE_URL = (os.getenv("PLATEBOOK_LIVE_URL") or "").strip().rstrip("/")
if not BASE_URL:
    pytest.skip("PLATEBOOK_LIVE_URL is not set (continuous Docker integration skipped)",
                allow_module_level=True)

from _integration_utils import (  # noqa: E402
    MqttClient,
    TEST_PLATE,
    assert_event_clip_available,
    assert_mqtt_detection_published,
    assert_snapshot_available,
    ensure_registered_plate,
    wait_for_event_finished,
    wait_for_identified_event,
)


def test_continuous_go2rtc_stream_emits_event_and_mqtt():
    mqtt = MqttClient(topic="homeassistant/#").start()
    try:
        ensure_registered_plate(TEST_PLATE, vehicle_model="ContinuousTest")
        row, plate_event = wait_for_identified_event(camera="gate", plate_number=TEST_PLATE)
        event_id = row["event_id"]

        assert row.get("camera_name") == "gate"
        assert row.get("event_type") == "continuous", row
        assert plate_event.get("identified") == 1
        assert plate_event.get("number", "").upper() == TEST_PLATE
        assert float(plate_event.get("fuzzy_score") or 0) >= 0.9

        assert_snapshot_available(plate_event)
        assert_mqtt_detection_published(mqtt, plate_event, TEST_PLATE)
        wait_for_event_finished(event_id)
        assert_event_clip_available(event_id)
    finally:
        mqtt.stop()
