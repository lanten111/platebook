import json
from unittest.mock import Mock, patch

from modules.webhook import sender


def _config(url="https://hooks.example.test/plate"):
    return type("C", (), {"webhook_url": url})()


def _matched():
    return {
        "number": "ABC123",
        "vehicle_owner": "Owner",
        "vehicle_brand": "Toyota",
        "vehicle_model": "Camry",
    }


@patch("modules.webhook.sender.requests.post")
def test_send_webhook_message_posts_json_payload(mock_post):
    mock_post.return_value = Mock(status_code=200, text="ok")

    result = sender.send_webhook_message(
        _config(),
        "evt1",
        camera_name="driveway",
        matched_plate=_matched(),
        detected_plate="abc123",
        fuzzy_score=0.98,
        direction="entering",
        identified=True,
        confidence="99%",
        entered_zones=["driveway"],
        detected_at="2020-01-01 10:00:00",
        identified_at="2020-01-01 10:00:01",
    )

    assert result is True
    mock_post.assert_called_once()
    args, kwargs = mock_post.call_args
    assert args[0] == "https://hooks.example.test/plate"
    assert kwargs["timeout"] == sender.WEBHOOK_TIMEOUT_SEC
    payload = kwargs["json"]
    assert payload["detected_plate"] == "ABC123"
    assert payload["vehicle_plate"] == "ABC123"
    assert payload["vehicle_owner"] == "Owner"
    assert payload["camera_name"] == "driveway"
    assert payload["identified"] is True
    assert payload["direction"] == "entering"
    assert payload["detected_at"] == "2020-01-01 10:00:00"
    json.dumps(payload)  # must be JSON serializable


@patch("modules.webhook.sender.requests.post")
def test_send_webhook_message_skips_test_runs(mock_post):
    result = sender.send_webhook_message(
        _config(), "test-upload-123", matched_plate=_matched(), detected_plate="ABC123",
    )

    assert result is False
    mock_post.assert_not_called()


@patch("modules.webhook.sender.requests.post")
def test_send_webhook_message_requires_url(mock_post):
    result = sender.send_webhook_message(
        _config(url=""), "evt1", matched_plate=_matched(), detected_plate="ABC123",
    )

    assert result is False
    mock_post.assert_not_called()


@patch("modules.webhook.sender.requests.post")
def test_send_webhook_message_logs_non_2xx(mock_post):
    mock_post.return_value = Mock(status_code=500, text="server error")

    assert sender.send_webhook_message(
        _config(), "evt1", matched_plate=_matched(), detected_plate="ABC123",
    ) is False


@patch("modules.webhook.sender.requests.post")
def test_send_webhook_message_handles_network_error(mock_post):
    mock_post.side_effect = RuntimeError("connection refused")

    assert sender.send_webhook_message(
        _config(), "evt1", matched_plate=_matched(), detected_plate="ABC123",
    ) is False


@patch("modules.webhook.sender.requests.post")
def test_send_webhook_message_uses_external_snapshot_url(mock_post):
    mock_post.return_value = Mock(status_code=200, text="ok")
    config = type("C", (), {
        "webhook_url": "https://hooks.example.test/plate",
        "server_host": "platebook.lan",
        "server_port": 5556,
    })()
    result = sender.send_webhook_message(
        config, "evt1",
        matched_plate=_matched(),
        detected_plate="ABC123",
        image_path="/config/snapshots/driveway-1-ABC123.jpg",
    )
    assert result is True
    payload = mock_post.call_args.kwargs["json"]
    assert payload["image_path"] == "http://platebook.lan:5556/plate-events/snapshot/driveway-1-ABC123"
