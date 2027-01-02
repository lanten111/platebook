# python
import json
from unittest.mock import patch, Mock, call
import pytest

from modules.mqtt import sender


def test_publish_message_calls_publish_twice():
    mqtt_client = Mock()
    discovery_topic = "homeassistant/discovery"
    state_topic = "homeassistant/state"
    payload = {"k": "v"}
    value = "VALUE"

    sender.publish_message(None, discovery_topic, state_topic, payload, value, mqtt_client)

    assert mqtt_client.publish.call_count == 2
    mqtt_client.publish.assert_any_call(discovery_topic, json.dumps(payload), retain=True)
    mqtt_client.publish.assert_any_call(state_topic, value, retain=True)


@patch("modules.mqtt.sender.time.sleep")
@patch("modules.mqtt.sender.logger")
def test_reset_binary_sensor_state_after_delay_publishes_and_logs(mock_logger, mock_sleep):
    mqtt_client = Mock()
    config = None
    key = "detected"
    delay = 0
    value = False

    sender.reset_binary_sensor_state_after_delay(config, key, delay, value, mqtt_client)

    expected_topic = f"homeassistant/binary_sensor/vehicle_data/{key}/state"
    mqtt_client.publish.assert_called_once_with(expected_topic, value, retain=True)
    # Ensure logger.info was invoked (message content not asserted)
    assert mock_logger.info.called


@patch("modules.mqtt.sender.threading.Timer")
def test_reset_uses_timer_instead_of_sleeping_in_worker(mock_timer):
    mqtt_client = Mock()
    config = type("C", (), {"discovery_topic": "homeassistant"})()

    sender.reset_binary_sensor_state_after_delay(config, "detected", 30, False, mqtt_client)

    mock_timer.assert_called_once()
    assert mock_timer.call_args.args[0] == 30
    mock_timer.return_value.start.assert_called_once()
    mqtt_client.publish.assert_not_called()  # deferred, not blocking a worker


@patch("modules.mqtt.sender.append_timings")
@patch("modules.mqtt.sender.open", create=True)
def test_send_mqtt_message_submits_publish_for_values_and_snapshot(mock_open, mock_append_timings):
    # Prepare config with executor mock and required attributes
    executor = Mock()
    config = type(
        "Config",
        (),
        {
            "manufacturer": "Maker",
            "executor": executor,
            "binary_sensor_reset_in_sec": 1,
        },
    )()

    # Prepare mqtt client and matched_plate
    mqtt_client = Mock()
    matched_plate = {
        "number": "PL123",
        "vehicle_owner": "Owner",
        "vehicle_brand": "Brand",
        "vehicle_model": "Model",
    }

    # Configure open(...) to return bytes for image read
    mock_file = mock_open = mock_open_return = mock_open
    cm = mock_open.return_value.__enter__.return_value
    cm.read.return_value = b"IMGBYTES"

    # Call send_mqtt_message with several non-None values including image_path
    sender.send_mqtt_message(
        config=config,
        frigate_event_id="fid",
        mqtt_client=mqtt_client,
        camera_name="cam1",
        matched_plate=matched_plate,
        detected_plate="abc",
        fuzzy_score=0.5,
        direction="N",
        identified=True,
        entered_zones=["zoneA"],
        image_path="/tmp/img.jpg",
        detected_at="2020-01-01",
        identified_at="2020-01-02",
    )

    # Ensure executor.submit was used to queue publish_message calls
    assert executor.submit.called
    calls = executor.submit.call_args_list

    # Look for a camera publish (snapshot) submit: discovery topic for camera snapshot
    expected_camera_discovery = "homeassistant/camera/vehicle_data/snapshot/config"
    found_camera = any(
        (call_args[0][2] == expected_camera_discovery) for call_args in calls
    )
    assert found_camera, "Expected a submit call for camera snapshot discovery"

    # Look for a binary sensor submit for 'detected' (binary sensor discovery)
    expected_detected_discovery = "homeassistant/binary_sensor/vehicle_data/detected/config"
    found_detected = any((call_args[0][2] == expected_detected_discovery) for call_args in calls)
    assert found_detected, "Expected a submit call for detected binary sensor discovery"

    # append_timings should be called once
    assert mock_append_timings.called


def _send(mqtt_client, config):
    # run submitted jobs immediately so publish calls hit the mock client
    config.executor.submit = lambda fn, *a, **k: fn(*a, **k)
    config.binary_sensor_reset_in_sec = 0
    matched = {"number": "TEST123", "plate_id": "p1", "enabled": 1,
               "vehicle_owner": "O", "vehicle_brand": "B", "vehicle_model": "M"}
    with patch("modules.mqtt.sender.time.time", Mock(return_value=0)), \
         patch("builtins.open", Mock(return_value=Mock(__enter__=Mock(return_value=Mock(read=Mock(return_value=b"img"))), __exit__=Mock(return_value=False)))):
        sender.send_mqtt_message(
            config, "evt1", mqtt_client, camera_name="test",
            matched_plate=matched, detected_plate="TEST123", fuzzy_score=1.0,
            identified=True, detected_at=Mock(), identified_at=Mock(),
            image_path="/tmp/x.jpg",
        )


def test_send_mqtt_message_uses_destination_topic():
    mqtt_client = Mock()
    config = Mock()
    config.discovery_topic = "custom/destination"
    config.manufacturer = "PlateBook"

    _send(mqtt_client, config)

    topics = [c.args[0] for c in mqtt_client.publish.call_args_list]
    assert any(t.startswith("custom/destination/binary_sensor/") for t in topics), topics
    assert any(t.startswith("custom/destination/camera/") for t in topics), topics
    assert not any(t.startswith("homeassistant/") for t in topics), topics


def test_send_mqtt_message_falls_back_to_homeassistant():
    mqtt_client = Mock()
    config = Mock()
    config.discovery_topic = None
    config.manufacturer = "PlateBook"

    _send(mqtt_client, config)

    topics = [c.args[0] for c in mqtt_client.publish.call_args_list]
    assert any(t.startswith("homeassistant/binary_sensor/") for t in topics), topics


def test_send_mqtt_message_uses_custom_destination_broker():
    class Cfg:
        pass

    cfg = Cfg()
    cfg.manufacturer = "PlateBook"
    cfg.discovery_topic = "homeassistant"
    cfg.binary_sensor_reset_in_sec = 0
    cfg.mqtt_use_frigate = False
    cfg.mqtt_destination_server = "dest.local"
    cfg.mqtt_destination_port = 1884
    cfg.mqtt_destination_auth_enabled = False
    cfg.mqtt_destination_username = ""
    cfg.mqtt_destination_password = ""
    cfg.executor = Mock()
    cfg.executor.submit = lambda fn, *a, **k: fn(*a, **k)

    frigate_client = Mock()
    dest_client = Mock()
    with patch("modules.mqtt.receiver.create_publisher_client", return_value=dest_client) as mock_create:
        sender.send_mqtt_message(
            cfg, "evt1", frigate_client,
            matched_plate={"number": "ABC123", "vehicle_owner": "O",
                           "vehicle_brand": "B", "vehicle_model": "M"},
            detected_plate="ABC123", identified=True,
        )

    mock_create.assert_called_once_with(cfg)
    dest_client.connect_async.assert_called_once_with("dest.local", 1884)
    dest_client.loop_start.assert_called_once()
    assert dest_client.publish.called
    frigate_client.publish.assert_not_called()
    assert cfg._destination_mqtt_client is dest_client


def test_get_publisher_connection_uses_frigate_or_custom_settings():
    from modules.mqtt.receiver import get_publisher_connection

    shared = type("C", (), {
        "mqtt_use_frigate": True,
        "mqtt_server": "frigate.local",
        "mqtt_port": 1883,
        "mqtt_auth_enabled": True,
        "mqtt_username": "u",
        "mqtt_password": "p",
        "mqtt_destination_server": "dest.local",
        "mqtt_destination_port": 1884,
        "mqtt_destination_auth_enabled": False,
        "mqtt_destination_username": "du",
        "mqtt_destination_password": "dp",
    })()
    conn = get_publisher_connection(shared)
    assert conn["server"] == "frigate.local"
    assert conn["port"] == 1883
    assert conn["auth_enabled"] is True
    assert conn["username"] == "u"

    shared.mqtt_use_frigate = False
    conn = get_publisher_connection(shared)
    assert conn["server"] == "dest.local"
    assert conn["port"] == 1884
    assert conn["auth_enabled"] is False
    assert conn["username"] == "du"


def test_send_mqtt_message_publishes_public_image_path_url():
    class Cfg:
        pass

    cfg = Cfg()
    cfg.manufacturer = "PlateBook"
    cfg.discovery_topic = "homeassistant"
    cfg.binary_sensor_reset_in_sec = 0
    cfg.mqtt_use_frigate = True
    cfg.server_host = "platebook.lan"
    cfg.server_port = 5556
    cfg.executor = Mock()
    cfg.executor.submit = lambda fn, *a, **k: fn(*a, **k)
    client = Mock()
    matched = {"number": "TEST123", "plate_id": "p1", "enabled": 1,
               "vehicle_owner": "O", "vehicle_brand": "B", "vehicle_model": "M"}
    with patch("builtins.open", Mock(return_value=Mock(
            __enter__=Mock(return_value=Mock(read=Mock(return_value=b"img"))),
            __exit__=Mock(return_value=False)))):
        sender.send_mqtt_message(
            cfg, "evt1", client, camera_name="test", matched_plate=matched,
            detected_plate="TEST123", fuzzy_score=1.0, identified=True,
            image_path="/config/snapshots/test-1-TEST123.jpg",
        )
    state_call = [c for c in client.publish.call_args_list
                  if c.args[0] == "homeassistant/sensor/vehicle_data/image_path/state"]
    assert state_call
    assert state_call[0].args[1] == "http://platebook.lan:5556/plate-events/snapshot/test-1-TEST123"
