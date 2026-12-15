from unittest.mock import Mock, patch

from modules.configuration.settings import Config, apply_config_updates, config_to_dict
from modules.notifications import get_destination_type, send_detection_notification


def test_get_destination_type_defaults_and_normalizes():
    assert get_destination_type(Config()) == "mqtt"
    assert get_destination_type(type("C", (), {"destination_type": "webhook"})) == "webhook"
    assert get_destination_type(type("C", (), {"destination_type": " WEBHOOK "})) == "webhook"
    assert get_destination_type(type("C", (), {"destination_type": "bogus"})) == "mqtt"
    assert get_destination_type(type("C", (), {})) == "mqtt"


@patch("modules.mqtt.sender.send_mqtt_message")
@patch("modules.webhook.sender.send_webhook_message")
def test_webhook_destination_calls_only_webhook(mock_webhook, mock_mqtt):
    config = type("C", (), {"destination_type": "webhook", "webhook_url": "https://x"})()
    mock_webhook.return_value = True

    result = send_detection_notification(
        config, "evt1", Mock(name="mqtt"), matched_plate={"number": "ABC"}, detected_plate="ABC",
    )

    assert result is True
    mock_webhook.assert_called_once()
    assert mock_webhook.call_args.args[1] == "evt1"
    mock_mqtt.assert_not_called()


@patch("modules.mqtt.sender.send_mqtt_message")
@patch("modules.webhook.sender.send_webhook_message")
def test_mqtt_destination_calls_only_mqtt(mock_webhook, mock_mqtt):
    config = type("C", (), {"destination_type": "mqtt"})()
    mqtt_client = Mock(name="mqtt")
    mock_mqtt.return_value = None

    send_detection_notification(
        config, "evt1", mqtt_client, matched_plate={"number": "ABC"}, detected_plate="ABC",
    )

    mock_mqtt.assert_called_once()
    assert mock_mqtt.call_args.args[2] is mqtt_client
    mock_webhook.assert_not_called()


@patch("modules.mqtt.sender.send_mqtt_message")
@patch("modules.webhook.sender.send_webhook_message")
def test_debug_run_skips_all_destinations(mock_webhook, mock_mqtt):
    config = type("C", (), {"destination_type": "webhook"})()
    send_detection_notification(config, "test-upload-1", None, detected_plate="ABC")
    send_detection_notification(
        type("C", (), {"destination_type": "mqtt"})(), "test-upload-1", Mock(), detected_plate="ABC",
    )
    mock_webhook.assert_not_called()
    mock_mqtt.assert_not_called()


def test_destination_config_defaults_and_round_trip():
    cfg = Config()
    assert cfg.destination_type == "mqtt"
    assert cfg.webhook_url == ""
    assert cfg.mqtt_use_frigate is True
    assert cfg.mqtt_destination_server == "localhost"
    assert cfg.mqtt_destination_port == 1883
    assert cfg.mqtt_destination_auth_enabled is False

    data = config_to_dict(cfg)["plate_recogniser"]
    assert data["destination_type"] == "mqtt"
    assert data["mqtt_use_frigate"] is True
    assert data["mqtt_destination_port"] == 1883
    assert data["webhook_url"] == ""

    apply_config_updates(cfg, {
        "plate_recogniser": {
            "destination_type": "webhook",
            "webhook_url": "  https://hooks.example.test/plate  ",
            "mqtt_use_frigate": False,
            "mqtt_destination_server": "dest.local",
            "mqtt_destination_port": 1884,
            "mqtt_destination_username": "u",
            "mqtt_destination_password": "p",
            "mqtt_destination_auth_enabled": True,
        }
    })
    assert cfg.destination_type == "webhook"
    assert cfg.webhook_url == "https://hooks.example.test/plate"
    assert cfg.mqtt_use_frigate is False
    assert cfg.mqtt_destination_server == "dest.local"
    assert cfg.mqtt_destination_port == 1884
    assert cfg.mqtt_destination_username == "u"
    assert cfg.mqtt_destination_password == "p"
    assert cfg.mqtt_destination_auth_enabled is True

    apply_config_updates(cfg, {
        "plate_recogniser": {
            "destination_type": "nope",
            "mqtt_destination_port": "bad",
            "mqtt_use_frigate": "false",
        }
    })
    assert cfg.destination_type == "mqtt"
    assert cfg.mqtt_destination_port == 1883
    assert cfg.mqtt_use_frigate is False
