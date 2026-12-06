import json
import threading
import time
from datetime import datetime

from platebook.logger import setup_logger
from platebook.timing_logger import append_timings

logger = setup_logger(__name__)


def send_mqtt_message(
    config,
    frigate_event_id,
    mqtt_client,
    camera_name=None,
    matched_plate=None,
    detected_plate=None,
    fuzzy_score=None,
    direction=None,
    identified=None,
    confidence=None,
    is_trigger_zone_reached=None,
    trigger_zones=None,
    entered_zones=None,
    image_path=None,
    detected_at=None,
    identified_at=None,
):
    # test/debug runs process the real pipeline with no MQTT client — never publish
    if mqtt_client is None:
        logger.info(f"[{frigate_event_id}] test run — MQTT message skipped for plate {detected_plate}")
        return

    start_time = time.time()

    vehicle_data = {
        "trigger_zone_reached": (bool(is_trigger_zone_reached) if is_trigger_zone_reached is not None else None),
        "identified": bool(identified) if identified is not None else None,
        "detected": True,
        "fuzzy_score": fuzzy_score if fuzzy_score is not None else None,
        "detected_plate": (detected_plate.upper() if detected_plate is not None else None),
        "vehicle_plate": matched_plate["number"] if matched_plate is not None else None,
        "entered_zones": ", ".join(entered_zones or []),
        "trigger_zones": ", ".join(trigger_zones or []),
        "frigate_event_id": frigate_event_id if frigate_event_id is not None else None,
        "camera_name": camera_name if camera_name is not None else None,
        "confidence": confidence if confidence is not None else None,
        "direction": direction if direction is not None else None,
        "vehicle_owner": (matched_plate["vehicle_owner"] if matched_plate is not None else None),
        "vehicle_brand": (matched_plate["vehicle_brand"] if matched_plate is not None else None),
        "vehicle_model": (matched_plate["vehicle_model"] if matched_plate is not None else None),
        "identified_at": identified_at if identified_at is not None else None,
        "detected_at": detected_at if detected_at is not None else None,
        "message_sent_time": str(datetime.now()),
        "image_path": image_path if image_path is not None else None
    }

    device_config = {
        # "name": f"{payload.get('camera_name')} Plate Detection",
        "name": "PlateBook",
        "identifiers": "PlateBook",
        "manufacturer": config.manufacturer,
        "sw_version": "1.0",
    }
    base_topic = (getattr(config, "discovery_topic", None) or "homeassistant").rstrip("/")

    for key, value in vehicle_data.items():
        if key == "detected" or key == "trigger_zone_reached":
            if value is not None:
                discovery_topic = f"{base_topic}/binary_sensor/vehicle_data/{key}/config"
                state_topic = f"{base_topic}/binary_sensor/vehicle_data/{key}/state"

                payload = {
                    "name": f"{key.replace('_', ' ').title()}",
                    "state_topic": state_topic,
                    "payload_on": "True",
                    "payload_off": "False",
                    "device_class": "motion",
                    "unique_id": f"vehicle_binary_sensor_{key}",
                    "device": device_config,
                }
                config.executor.submit(
                    publish_message,
                    config,
                    discovery_topic,
                    state_topic,
                    payload,
                    value,
                    mqtt_client,
                )
        elif key == "image_path":
            if value is not None:
                key = "snapshot"
                discovery_topic = f"{base_topic}/camera/vehicle_data/{key}/config"
                state_topic = f"{base_topic}/camera/vehicle_data/{key}/state"

                with open(value, "rb") as f:
                    img_bytes = f.read()
                value = img_bytes
                payload = {
                        "name": key,
                        "topic": state_topic,
                        "unique_id": f"vehicle_camera_{key}",
                        "device": device_config,
                        "device_class": "camera",
                    }
                config.executor.submit(publish_message,config, discovery_topic, state_topic,payload, value, mqtt_client)
        else:
            if value is not None:
                discovery_topic = f"{base_topic}/sensor/vehicle_data/{key}/config"
                state_topic = f"{base_topic}/sensor/vehicle_data/{key}/state"

                payload = {
                    "name": f"{key.replace('_', ' ').title()}",
                    "state_topic": state_topic,
                    "unit_of_measurement": None,
                    "value_template": "{{ value }}",
                    "unique_id": f"vehicle_sensor_{key}",
                    "device": device_config,
                }
                config.executor.submit(
                    publish_message,
                    config,
                    discovery_topic,
                    state_topic,
                    payload,
                    value,
                    mqtt_client,
                )
    config.executor.submit(
        reset_binary_sensor_state_after_delay,
        config,
        "detected",
        config.binary_sensor_reset_in_sec,
        False,
        mqtt_client,
    )
    config.executor.submit(
        reset_binary_sensor_state_after_delay,
        config,
        "trigger_zone_reached",
        config.binary_sensor_reset_in_sec,
        False,
        mqtt_client,
    )
    append_timings("send_mqtt_message", time.time() - start_time)
    logger.info("mqtt message sent successfully..")


def publish_message(config, discovery_topic, state_topic, payload, value, mqtt_client):
    mqtt_client.publish(discovery_topic, json.dumps(payload), retain=True)
    mqtt_client.publish(state_topic, value, retain=True)


def reset_binary_sensor_state_after_delay(config, key, delay, value, mqtt_client):
    """Schedule the state reset without occupying a worker thread.

    A sleeping task per detection used to tie up the shared executor for
    ``binary_sensor_reset_in_sec`` (30s by default), which piled up hundreds of
    threads and their retained arguments. A Timer holds only the small publish
    arguments, and the executor worker is freed immediately.
    """
    def _publish_reset():
        base_topic = (getattr(config, "discovery_topic", None) or "homeassistant").rstrip("/")
        state_topic = f"{base_topic}/binary_sensor/vehicle_data/{key}/state"
        mqtt_client.publish(state_topic, value, retain=True)
        logger.info(f"Binary sensor '{key}' state set to OFF after {delay} seconds.")

    if delay and delay > 0:
        timer = threading.Timer(delay, _publish_reset)
        timer.daemon = True
        timer.start()
    else:
        _publish_reset()
