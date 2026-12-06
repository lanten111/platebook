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


def create_publisher_client(config):
    """A publish-only MQTT client for continuous mode.

    It intentionally has no ``on_message``/subscription: results are published
    to Home Assistant, but Frigate events are never consumed.
    """
    client = get_mqtt_client()
    if getattr(config, "mqtt_auth_enabled", False) and config.mqtt_username and config.mqtt_password:
        client.username_pw_set(config.mqtt_username, config.mqtt_password)
    return client
