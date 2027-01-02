import json
import os
import threading
import time
from datetime import datetime
from urllib.parse import quote

from platebook.logger import setup_logger
from platebook.timing_logger import append_timings

logger = setup_logger(__name__)
_destination_client_lock = threading.Lock()


def _as_bool(value, default=True):
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off", "")
    return bool(value)


def public_snapshot_url(config, image_path):
    """Externally usable URL for a saved plate snapshot (or None)."""
    if not image_path:
        return None
    text = str(image_path)
    if text.startswith(("http://", "https://")):
        return text
    stem = os.path.splitext(os.path.basename(text))[0]
    host_raw = getattr(config, "server_host", None)
    host = str(host_raw).strip() if isinstance(host_raw, (str, int)) else "localhost"
    if not host:
        host = "localhost"
    port_raw = getattr(config, "server_port", None)
    try:
        port = int(port_raw)
    except (TypeError, ValueError):
        port = 5556
    if not 0 < port <= 65535:
        port = 5556
    return f"http://{host}:{port}/plate-events/snapshot/{quote(stem, safe='')}"


def build_vehicle_data(
    frigate_event_id,
    matched_plate=None,
    detected_plate=None,
    fuzzy_score=None,
    direction=None,
    identified=None,
    confidence=None,
    entered_zones=None,
    image_path=None,
    detected_at=None,
    identified_at=None,
    camera_name=None,
    message_sent_time=None,
    image_url=None,
):
    """Build the detection payload shared by MQTT and webhook destinations."""
    return {
        "identified": bool(identified) if identified is not None else None,
        "detected": True,
        "fuzzy_score": fuzzy_score if fuzzy_score is not None else None,
        "detected_plate": (detected_plate.upper() if detected_plate is not None else None),
        "vehicle_plate": matched_plate["number"] if matched_plate is not None else None,
        "entered_zones": ", ".join(entered_zones or []),
        "frigate_event_id": frigate_event_id if frigate_event_id is not None else None,
        "camera_name": camera_name if camera_name is not None else None,
        "confidence": confidence if confidence is not None else None,
        "direction": direction if direction is not None else None,
        "vehicle_owner": (matched_plate["vehicle_owner"] if matched_plate is not None else None),
        "vehicle_brand": (matched_plate["vehicle_brand"] if matched_plate is not None else None),
        "vehicle_model": (matched_plate["vehicle_model"] if matched_plate is not None else None),
        "identified_at": identified_at if identified_at is not None else None,
        "detected_at": detected_at if detected_at is not None else None,
        "message_sent_time": str(message_sent_time if message_sent_time is not None else datetime.now()),
        "image_path": image_url if image_url is not None else (image_path if image_path is not None else None),
    }


def _get_destination_client(config):
    """Lazily create a publish-only client for a separate MQTT destination."""
    existing = getattr(config, "_destination_mqtt_client", None)
    if existing is not None:
        return existing

    lock = getattr(config, "_destination_mqtt_lock", None)
    if lock is None:
        lock = threading.Lock()
        try:
            config._destination_mqtt_lock = lock
        except Exception:
            pass

    with lock, _destination_client_lock:
        existing = getattr(config, "_destination_mqtt_client", None)
        if existing is not None:
            return existing
        from modules.mqtt.receiver import create_publisher_client, get_publisher_connection

        settings = get_publisher_connection(config)
        server = settings.get("server")
        if not server:
            logger.error("Destination MQTT broker is not configured")
            return None
        client = create_publisher_client(config)
        client.connect_async(server, int(settings.get("port") or 1883))
        client.loop_start()
        try:
            config._destination_mqtt_client = client
        except Exception:
            pass
        logger.info(
            f"Destination MQTT publisher started for {server}:{settings.get('port') or 1883}"
        )
        return client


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
    entered_zones=None,
    image_path=None,
    detected_at=None,
    identified_at=None,
):
    # test/debug runs process the real pipeline with no MQTT client — never publish
    if frigate_event_id is not None and str(frigate_event_id).startswith("test-"):
        logger.info(f"[{frigate_event_id}] test run — MQTT message skipped for plate {detected_plate}")
        return

    start_time = time.time()

    if _as_bool(getattr(config, "mqtt_use_frigate", True), True):
        client = mqtt_client
        if client is None:
            logger.info(f"[{frigate_event_id}] no MQTT client — MQTT message skipped for plate {detected_plate}")
            return
    else:
        client = _get_destination_client(config)
        if client is None:
            return

    vehicle_data = build_vehicle_data(
        frigate_event_id,
        matched_plate=matched_plate,
        detected_plate=detected_plate,
        fuzzy_score=fuzzy_score,
        direction=direction,
        identified=identified,
        confidence=confidence,
        entered_zones=entered_zones,
        image_path=image_path,
        detected_at=detected_at,
        identified_at=identified_at,
        camera_name=camera_name,
    )

    device_config = {
        # "name": f"{payload.get('camera_name')} Plate Detection",
        "name": "PlateBook",
        "identifiers": "PlateBook",
        "manufacturer": config.manufacturer,
        "sw_version": "1.0",
    }
    base_topic = (getattr(config, "discovery_topic", None) or "homeassistant").rstrip("/")

    for key, value in vehicle_data.items():
        if key == "detected":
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
                    client,
                )
        elif key == "image_path":
            if value is not None:
                key = "snapshot"
                discovery_topic = f"{base_topic}/camera/vehicle_data/{key}/config"
                state_topic = f"{base_topic}/camera/vehicle_data/{key}/state"
                try:
                    with open(value, "rb") as f:
                        img_bytes = f.read()
                except OSError as exc:
                    logger.warning(
                        f"[{frigate_event_id}] snapshot {value} unavailable for MQTT: {exc}"
                    )
                    continue
                payload = {
                        "name": key,
                        "topic": state_topic,
                        "unique_id": f"vehicle_camera_{key}",
                        "device": device_config,
                        "device_class": "camera",
                    }
                config.executor.submit(publish_message, config, discovery_topic, state_topic, payload, img_bytes, client)
                snapshot_url = public_snapshot_url(config, value)
                if snapshot_url:
                    url_discovery = f"{base_topic}/sensor/vehicle_data/image_path/config"
                    url_state = f"{base_topic}/sensor/vehicle_data/image_path/state"
                    url_payload = {
                        "name": "Image Path",
                        "state_topic": url_state,
                        "unit_of_measurement": None,
                        "value_template": "{{ value }}",
                        "unique_id": "vehicle_sensor_image_path",
                        "device": device_config,
                    }
                    config.executor.submit(
                        publish_message, config, url_discovery, url_state,
                        url_payload, snapshot_url, client)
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
                    client,
                )
    config.executor.submit(
        reset_binary_sensor_state_after_delay,
        config,
        "detected",
        config.binary_sensor_reset_in_sec,
        False,
        client,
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
