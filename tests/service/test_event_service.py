# python
import os
from unittest.mock import patch, Mock
import pytest

from modules.services import event_service


@patch("modules.services.event_service.select_from_table_dict")
def test_get_events_returns_list(mock_select):
    config = type("Config", (), {"events_table_name": "events"})()
    mock_select.return_value = [{"event_id": "e1"}]

    res = event_service.get_events(config)

    assert res == [{"event_id": "e1"}]
    mock_select.assert_called_once_with(config, table=config.events_table_name, return_list=True)


@patch("modules.services.event_service.select_from_table_dict")
def test_get_events_returns_empty_when_none(mock_select):
    config = type("Config", (), {"events_table_name": "events"})()
    mock_select.return_value = None

    res = event_service.get_events(config)

    assert res == []


@patch("modules.services.event_service.append_timings")
@patch("modules.services.event_service.select_from_table")
def test_get_event_calls_select_and_appends_timings(mock_select, mock_append):
    config = type("Config", (), {"events_table_name": "events"})()
    mock_select.return_value = {"event_id": "e1"}

    res = event_service.get_event(config, "e1")

    assert res == {"event_id": "e1"}
    mock_select.assert_called_once_with(
        config, where="event_id = ?", params=("e1",), table=config.events_table_name
    )
    assert mock_append.called


@patch("modules.services.event_service.abort")
@patch("modules.services.event_service.os.path.exists")
def test_get_event_clip_not_found(mock_exists, mock_abort):
    config = type("Config", (), {"clips_path": "/tmp/clips"})()
    mock_exists.return_value = False
    mock_abort.side_effect = Exception("404")

    with pytest.raises(Exception):
        event_service.get_event_clip(config, "e1")

    mp4_path = os.path.abspath(os.path.join(config.clips_path, "e1.mp4")).replace("\\\\", "\\")
    webm_path = os.path.abspath(os.path.join(config.clips_path, "e1.webm")).replace("\\\\", "\\")
    assert mock_exists.call_args_list[0] == __import__("unittest").mock.call(
        os.path.abspath(os.path.join(config.clips_path, "overlays", "e1.webm")))
    assert mock_exists.call_args_list[1] == __import__("unittest").mock.call(
        os.path.abspath(os.path.join(config.clips_path, "overlays", "e1.mp4")))
    assert mock_exists.call_args_list[2] == __import__("unittest").mock.call(
        os.path.abspath(os.path.join(config.clips_path, "e1.webm")))


@patch("modules.services.event_service.send_file")
@patch("modules.services.event_service.os.path.exists")
def test_get_event_clip_prefers_webm_when_available(mock_exists, mock_send):
    config = type("Config", (), {"clips_path": "/tmp/clips"})()
    mock_exists.side_effect = [False, False, True]
    mock_send.return_value = "SENT"

    res = event_service.get_event_clip(config, "e1")

    webm_path = os.path.abspath(os.path.join(config.clips_path, "e1.webm")).replace("\\\\", "\\")
    mock_send.assert_called_once_with(
        webm_path,
        mimetype="video/webm",
        as_attachment=False,
        conditional=True,
        max_age=0,
    )
    assert res == "SENT"


@patch("modules.services.event_service.abort")
@patch("modules.services.event_service.send_file")
@patch("modules.services.event_service.os.remove")
@patch("modules.services.event_service.open", create=True)
@patch("modules.services.event_service.os.path.exists")
def test_get_event_clip_corrupted_header_is_removed_not_served(
        mock_exists, mock_open, mock_remove, mock_send, mock_abort):
    config = type("Config", (), {"clips_path": "/tmp/clips"})()
    mock_exists.side_effect = [False, False, False, True]
    mock_file = mock_open.return_value.__enter__.return_value
    mock_file.read.return_value = b"CORRUPT_HEADER"
    mock_abort.side_effect = Exception("404")

    with pytest.raises(Exception):
        event_service.get_event_clip(config, "e1")

    expected_path = os.path.abspath(os.path.join(config.clips_path, "e1.mp4"))
    mock_remove.assert_called_once_with(expected_path)
    mock_send.assert_not_called()
    mock_abort.assert_called_once_with(404)


@patch("modules.services.event_service.send_file")
@patch("modules.services.event_service.open", create=True)
@patch("modules.services.event_service.os.path.exists")
def test_get_event_clip_valid_header_returns_send(mock_exists, mock_open, mock_send):
    config = type("Config", (), {"clips_path": "/tmp/clips"})()
    mock_exists.side_effect = [False, False, False, True]
    mock_file = mock_open.return_value.__enter__.return_value
    mock_file.read.return_value = b"\x00\x00ftypxxxx"
    mock_send.return_value = "SENT"

    res = event_service.get_event_clip(config, "e1")

    expected_path = os.path.abspath(os.path.join(config.clips_path, "e1.mp4")).replace("\\\\", "\\")
    mock_send.assert_called_once_with(
        expected_path,
        mimetype="video/mp4",
        as_attachment=False,
        conditional=True,
        max_age=0,
    )
    assert res == "SENT"


@patch("modules.services.event_service.send_file")
@patch("modules.services.event_service.os.path.exists")
def test_get_event_clip_prefers_overlay_replay(mock_exists, mock_send):
    config = type("Config", (), {"clips_path": "/tmp/clips"})()
    mock_exists.return_value = True
    mock_send.return_value = "SENT"

    res = event_service.get_event_clip(config, "e1")

    overlay_path = os.path.abspath(os.path.join(config.clips_path, "overlays", "e1.webm")).replace("\\", "\\")
    mock_send.assert_called_once()
    args = mock_send.call_args[0]
    assert "overlays" in args[0] and args[0].endswith("e1.webm")
    assert res == "SENT"


@patch("modules.services.event_service.abort")
@patch("modules.services.event_service.requests.get")
@patch("modules.services.event_service.os.path.exists")
def test_get_event_clip_proxies_frigate_when_no_local_clip(mock_exists, mock_requests_get, mock_abort):
    config = type("Config", (), {"clips_path": "/tmp/clips", "frigate_url": "http://frigate:5000/"})()
    mock_exists.return_value = False
    mock_requests_get.return_value.ok = True
    upstream = Mock()
    upstream.ok = True
    upstream.iter_content.return_value = iter([b"clip-bytes"])
    mock_requests_get.return_value = upstream

    resp = event_service.get_event_clip(config, "e1")

    mock_requests_get.assert_called_once_with(
        "http://frigate:5000/api/events/e1/clip",
        stream=True,
        timeout=10,
    )
    assert resp.content_type == "video/mp4"
    mock_abort.assert_not_called()


@patch("modules.services.event_service.abort")
@patch("modules.services.event_service.requests.get")
@patch("modules.services.event_service.os.path.exists")
def test_get_event_clip_aborts_when_no_local_and_frigate_unavailable(mock_exists, mock_requests_get, mock_abort):
    config = type("Config", (), {"clips_path": "/tmp/clips", "frigate_url": "http://frigate:5000"})()
    mock_exists.return_value = False
    upstream = Mock()
    upstream.ok = False
    upstream.status_code = 404
    mock_requests_get.return_value = upstream
    mock_abort.side_effect = Exception("404")

    with pytest.raises(Exception):
        event_service.get_event_clip(config, "e1")

    mock_abort.assert_called_once_with(404)


@patch("modules.services.event_service.get_event")
@patch("modules.services.event_service.insert_into_table")
@patch("modules.services.event_service.append_timings")
def test_create_event_calls_insert_and_returns_event(mock_append, mock_insert, mock_get_event):
    config = type("Config", (), {"events_table_name": "events"})()
    mock_get_event.return_value = {"event_id": "e1"}

    res = event_service.create_event(config, event_id="e1", vehicle_in_detection_zone=True, message="msg")

    assert mock_insert.called
    args, kwargs = mock_insert.call_args
    assert args[0] == config
    assert kwargs["table"] == config.events_table_name
    assert "event_id" in kwargs["columns"]
    assert isinstance(kwargs["values"], list)
    assert res == {"event_id": "e1"}


@patch("modules.services.event_service.update_table")
@patch("modules.services.event_service.append_timings")
def test_update_event_calls_update(mock_append, mock_update):
    config = type("Config", (), {"events_table_name": "events"})()
    event_id = "e1"

    event_service.update_event(
        config,
        event_id=event_id,
        camera_name="cam1",
        vehicle_in_detection_zone=True,
    )

    assert mock_update.called
    args, kwargs = mock_update.call_args
    assert kwargs["where"] == "event_id = ?"
    assert kwargs["table"] == config.events_table_name
    params = kwargs.get("params", [])
    # event_id should be the last param
    assert params[-1] == event_id
    assert "cam1" in params
    assert True in params


def _record(message):
    from platebook.queries.queries import Record
    return Record({"event_id": "e1", "message": message})


@patch("modules.services.event_service.requests.get")
@patch("modules.services.event_service.abort")
@patch("modules.services.event_service.get_event")
@patch("modules.services.event_service.os.path.exists")
def test_continuous_event_clip_404s_without_frigate_call(mock_exists, mock_get_event, mock_abort, mock_requests):
    """Continuous events are recorded by PlateBook itself — the clip route must
    404 immediately instead of waiting on a Frigate upstream that will never
    have the clip (the source of the 10s video-panel delay)."""
    config = type("Config", (), {"clips_path": "/tmp/clips", "frigate_url": "http://192.168.1.2:5000"})()
    mock_exists.return_value = False
    mock_get_event.return_value = _record('{"type": "continuous", "camera": "cam1"}')
    mock_abort.side_effect = Exception("404")

    with pytest.raises(Exception):
        event_service.get_event_clip(config, "e1")

    mock_abort.assert_called_once_with(404)
    mock_requests.assert_not_called()


@patch("modules.services.event_service.requests.get")
@patch("modules.services.event_service.abort")
@patch("modules.services.event_service.get_event")
@patch("modules.services.event_service.os.path.exists")
def test_frigate_event_clip_still_falls_back_to_frigate(mock_exists, mock_get_event, mock_abort, mock_requests):
    """Frigate-mode events without a local clip still try the Frigate upstream."""
    config = type("Config", (), {"clips_path": "/tmp/clips", "frigate_url": "http://192.168.1.2:5000"})()
    mock_exists.return_value = False
    mock_get_event.return_value = _record('{"type": "frigate", "camera": "cam1"}')
    mock_requests.return_value.ok = False  # upstream has no clip either
    mock_abort.side_effect = Exception("404")

    with pytest.raises(Exception):
        event_service.get_event_clip(config, "e1")

    mock_requests.assert_called_once_with(
        "http://192.168.1.2:5000/api/events/e1/clip", stream=True, timeout=10)
