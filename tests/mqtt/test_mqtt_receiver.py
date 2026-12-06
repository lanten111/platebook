# python
import json
from unittest.mock import patch, Mock

from modules.mqtt import receiver


@patch("modules.mqtt.receiver.time.sleep")
@patch("modules.mqtt.receiver.get_mqtt_client")
def test_initiate_mqtt_receiver_retries_connect_then_loops(mock_get_client, mock_sleep):
    # simulate connect failing once then succeeding
    client = Mock()
    client.connect.side_effect = [Exception("fail"), None]
    client.loop_forever = Mock()
    mock_get_client.return_value = client

    config = type("Config", (), {"mqtt_server": "host", "mqtt_port": 1883, "mqtt_username": None, "mqtt_password": None, "frigate_mqtt_topic": "topic"})()

    receiver.initiate_mqtt_receiver(config)

    # user_data_set was called with a dict containing config
    client.user_data_set.assert_called_once()
    # callbacks were assigned
    assert client.on_connect == receiver.on_connect
    assert client.on_disconnect == receiver.on_disconnect
    assert client.on_message == receiver.on_message
    # connect retried (called at least twice because first raised)
    assert client.connect.call_count >= 2
    # loop_forever invoked once connect succeeded
    client.loop_forever.assert_called_once()


@patch("modules.mqtt.receiver.get_mqtt_client")
def test_initiate_mqtt_receiver_sets_credentials_when_present(mock_get_client):
    client = Mock()
    client.connect.return_value = None
    mock_get_client.return_value = client

    config = type("Config", (), {"mqtt_server": "host", "mqtt_port": 1883, "mqtt_username": "user", "mqtt_password": "pw", "frigate_mqtt_topic": "topic", "mqtt_auth_enabled": True})()

    receiver.initiate_mqtt_receiver(config)

    client.username_pw_set.assert_called_once_with("user", "pw")
    client.loop_forever.assert_called_once()


@patch("modules.mqtt.receiver.get_mqtt_client")
def test_initiate_mqtt_receiver_skips_credentials_when_auth_toggle_off(mock_get_client):
    client = Mock()
    client.connect.return_value = None
    mock_get_client.return_value = client

    config = type("Config", (), {"mqtt_server": "host", "mqtt_port": 1883, "mqtt_username": "user", "mqtt_password": "pw", "frigate_mqtt_topic": "topic", "mqtt_auth_enabled": False})()

    receiver.initiate_mqtt_receiver(config)

    client.username_pw_set.assert_not_called()


def _mqtt_message(event_type="start", event_id="e1", camera="cam1"):
    message = Mock()
    message.payload = json.dumps({"type": event_type, "after": {"id": event_id, "camera": camera}})
    return message


@patch("modules.mqtt.receiver.process_message")
def test_on_message_calls_process_message(mock_process):
    mqtt_client = Mock()
    config = object()
    userdata = {"config": config}
    message = _mqtt_message()

    receiver.on_message(mqtt_client, userdata, message)

    mock_process.assert_called_once_with(config, message, mqtt_client)


@patch("modules.mqtt.receiver.process_message")
def test_on_message_receives_unknown_payload_still_processes(mock_process):
    message = Mock()
    message.payload = json.dumps({})
    receiver.on_message(Mock(), {"config": object()}, message)
    assert mock_process.called


@patch("modules.mqtt.receiver.process_message")
@patch("modules.mqtt.receiver.logger")
def test_on_message_logs_on_exception(mock_logger, mock_process):
    mqtt_client = Mock()
    config = object()
    userdata = {"config": config}
    message = _mqtt_message()

    mock_process.side_effect = Exception("boom")

    # Should not raise, but log an error
    receiver.on_message(mqtt_client, userdata, message)

    assert mock_logger.error.called


@patch("modules.mqtt.receiver.logger")
def test_on_connect_subscribes_to_events(mock_logger):
    mqtt_client = Mock()
    userdata = {"config": type("C", (), {"frigate_mqtt_topic": "main"})()}
    flags = None
    reason_code = 0
    properties = None

    receiver.on_connect(mqtt_client, userdata, flags, reason_code, properties)

    mqtt_client.subscribe.assert_called_once_with("main/events")
    # logger.info should have been used
    assert mock_logger.info.called


@patch("modules.mqtt.receiver.time.sleep")
@patch("modules.mqtt.receiver.logger")
def test_on_disconnect_reconnects_on_unexpected_and_uses_sleep(mock_logger, mock_sleep):
    mqtt_client = Mock()
    # reconnect fails once then succeeds
    mqtt_client.reconnect.side_effect = [Exception("fail"), None]
    userdata = {"config": "cfg"}
    flags = "flags"
    reason_code = 1
    properties = "props"

    receiver.on_disconnect(mqtt_client, userdata, flags, reason_code, properties)

    # reconnect attempted at least twice
    assert mqtt_client.reconnect.call_count >= 2
    # sleep used between retries
    assert mock_sleep.called
    # warnings logged for failures
    assert mock_logger.warning.called


@patch("modules.mqtt.receiver.logger")
def test_on_disconnect_logs_expected_when_reason_zero(mock_logger):
    mqtt_client = Mock()
    userdata = {}
    flags = None
    reason_code = 0
    properties = None

    receiver.on_disconnect(mqtt_client, userdata, flags, reason_code, properties)

    mock_logger.error.assert_called_once()


@patch("modules.mqtt.receiver.mqtt.Client")
def test_get_mqtt_client_initializes_and_enables_logger(mock_client_class):
    mock_client = Mock()
    mock_client_class.return_value = mock_client

    res = receiver.get_mqtt_client()

    # Client constructed with the library's callback version
    mock_client_class.assert_called_once()
    # enable_logger should be called on the created client
    mock_client.enable_logger.assert_called_once()
    assert res is mock_client
