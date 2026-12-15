import json
import time

import paho.mqtt.client as mqtt
from platebook.logger import setup_logger

from modules.frigate.events import process_message
from modules.status.detection import set_detection_status

logger = setup_logger(__name__)


def initiate_mqtt_receiver(config):

    logger.info(f"Starting MQTT client. Connecting to: {config.mqtt_server}")

    mqtt_client = get_mqtt_client()
    param_data = {
        "logger": logger,
        "config": config,
    }
    mqtt_client.user_data_set(param_data)
    mqtt_client.on_connect = on_connect
    mqtt_client.on_disconnect = on_disconnect
    mqtt_client.on_message = on_message

    if getattr(config, "mqtt_auth_enabled", False) and config.mqtt_username and config.mqtt_password:
        mqtt_client.username_pw_set(config.mqtt_username, config.mqtt_password)

    while True:
        try:
            mqtt_client.connect(config.mqtt_server, config.mqtt_port)
            break
        except Exception as e:
            logger.warning(f"Connection failed due to {e}, retrying in 10 seconds")
            time.sleep(10)
    mqtt_client.loop_forever()


def on_message(mqtt_client, userdata, message):
    config = userdata.get("config")
    try:
        payload = json.loads(message.payload)
        event_type = payload.get("type", "")
        event_id = payload.get("after", {}).get("id", "?")
        camera = payload.get("after", {}).get("camera", "?")
        logger.info(f"Received {event_type} event {event_id} from camera {camera}")
        process_message(config, message, mqtt_client)
    except Exception as e:
        logger.error(f"Something went wrong processing event aa: {e}")


def on_connect(mqtt_client, userdata, flags, reason_code, properties):
    config = userdata.get("config")

    logger.info("MQTT Connected")
    set_detection_status("frigate", True, "frigate events armed")
    mqtt_client.subscribe(config.frigate_mqtt_topic + "/events")


def on_disconnect(mqtt_client, userdata, flags, reason_code, properties):
    if reason_code != 0:
        set_detection_status("frigate", False, "mqtt disconnected — reconnecting")
        logger.warning(f"Unexpected disconnection, trying to reconnect userdata:{userdata}, flags:{flags}, properties:{properties}")
        while True:
            try:
                mqtt_client.reconnect()
                break
            except Exception as e:
                logger.warning(f"Reconnection failed due to {e}, retrying in 10 seconds")
                time.sleep(10)
    else:
        logger.error("Expected disconnection")


def get_mqtt_client() -> mqtt:
    mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    mqtt_client.enable_logger()
    return mqtt_client


def get_publisher_connection(config):
    """Resolve the MQTT broker used to publish detection results.

    When ``mqtt_use_frigate`` is on, publishing reuses the main (Frigate) MQTT
    broker settings; otherwise the separate destination broker settings are used.
    """
    use_frigate = getattr(config, "mqtt_use_frigate", True)
    if isinstance(use_frigate, str):
        use_frigate = use_frigate.strip().lower() not in ("false", "0", "no", "off", "")
    else:
        use_frigate = bool(use_frigate)

    if use_frigate:
        return {
            "server": getattr(config, "mqtt_server", None) or "localhost",
            "port": getattr(config, "mqtt_port", None) or 1883,
            "auth_enabled": bool(getattr(config, "mqtt_auth_enabled", False)),
            "username": getattr(config, "mqtt_username", None),
            "password": getattr(config, "mqtt_password", None),
        }
    return {
        "server": getattr(config, "mqtt_destination_server", None) or "localhost",
        "port": getattr(config, "mqtt_destination_port", None) or 1883,
        "auth_enabled": bool(getattr(config, "mqtt_destination_auth_enabled", False)),
        "username": getattr(config, "mqtt_destination_username", None),
        "password": getattr(config, "mqtt_destination_password", None),
    }


def create_publisher_client(config):
    """A publish-only MQTT client for continuous mode and custom destinations.

    It intentionally has no ``on_message``/subscription: results are published
    to the destination broker, but Frigate events are never consumed.
    """
    connection = get_publisher_connection(config)
    client = get_mqtt_client()
    if connection["auth_enabled"] and connection["username"] and connection["password"]:
        client.username_pw_set(connection["username"], connection["password"])
    return client
