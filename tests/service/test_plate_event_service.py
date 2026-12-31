# python
import os
from unittest.mock import patch
import pytest

from modules.services import plate_event_service


@patch("modules.services.plate_event_service.select_from_table_dict")
def test_get_plate_events_by_event_with_id(mock_select):
    config = type("Config", (), {"plate_events_table_name": "plate_events"})()
    mock_select.return_value = [{"plate_event_id": "1"}]

    res = plate_event_service.get_plate_events_by_event(config, event_id="evt1")

    assert res == [{"plate_event_id": "1"}]
    mock_select.assert_called_once_with(
        config,
        table=config.plate_events_table_name,
        where="event_id = ?",
        params=("evt1",),
        return_list=True,
    )


def test_get_plate_events_by_event_no_id():
    config = type("Config", (), {"plate_events_table_name": "plate_events"})()
    res = plate_event_service.get_plate_events_by_event(config, event_id=None)
    assert res == []


@patch("modules.services.plate_event_service.select_from_table_dict")
def test_get_plate_event_with_id(mock_select):
    config = type("Config", (), {"plate_events_table_name": "plate_events"})()
    mock_select.return_value = {"plate_event_id": "pe1"}

    res = plate_event_service.get_plate_event(config, plate_event_id="pe1")

    assert res == {"plate_event_id": "pe1"}
    mock_select.assert_called_once_with(
        config, table=config.plate_events_table_name,
        where="plate_event_id = ?", params=("pe1",)
    )


@patch("modules.services.plate_event_service.select_from_table_dict")
def test_get_plate_event_no_id_returns_list(mock_select):
    config = type("Config", (), {"plate_events_table_name": "plate_events"})()
    mock_select.return_value = [{"plate_event_id": "pe1"}]

    res = plate_event_service.get_plate_event(config)

    assert res == [{"plate_event_id": "pe1"}]


@patch("modules.services.plate_event_service.select_from_table_dict")
def test_get_plate_event_no_results_returns_empty(mock_select):
    config = type("Config", (), {"plate_events_table_name": "plate_events"})()
    mock_select.return_value = None

    res = plate_event_service.get_plate_event(config)

    assert res == []


@patch("modules.services.plate_event_service.jsonify")
@patch("modules.services.plate_event_service.os.path.exists")
def test_get_plate_event_image_not_found(mock_exists, mock_jsonify):
    config = type("Config", (), {"snapshots_path": "/tmp/snapshots"})()
    mock_exists.return_value = False
    mock_jsonify.return_value = {"error": "Image not found"}

    res = plate_event_service.get_plate_event_image(config, "pe1")

    assert res == ({"error": "Image not found"}, 404)
    mock_exists.assert_called_once_with(os.path.join(config.snapshots_path, "pe1.jpg"))


@patch("modules.services.plate_event_service.send_file")
@patch("mimetypes.guess_type")
@patch("modules.services.plate_event_service.os.path.exists")
def test_get_plate_event_image_found(mock_exists, mock_guess, mock_send):
    config = type("Config", (), {"snapshots_path": "/tmp/snapshots"})()
    mock_exists.return_value = True
    mock_guess.return_value = ("image/jpeg", None)
    mock_send.return_value = "SENT"

    res = plate_event_service.get_plate_event_image(config, "pe1")

    expected_path = os.path.abspath(os.path.join(config.snapshots_path, "pe1.jpg"))
    assert res == "SENT"
    mock_send.assert_called_once_with(expected_path, mimetype="image/jpeg")


@patch("modules.services.plate_event_service.insert_into_table")
@patch("modules.services.plate_event_service.append_timings")
def test_create_plate_event_calls_insert(mock_append, mock_insert):
    config = type("Config", (), {"plate_events_table_name": "plate_events"})()

    plate_event_service.create_plate_event(
        config,
        plate_event_id="pe1",
        event_id="e1",
        plate_id="p1",
        detected_plate="ABC",
        fuzzy_score=0.5,
        confidence=0.9,
        direction="N",
        identified=True,
        mqtt_message_sent=False,
        detected_at="2020-01-01",
        identified_at=None,
    )

    assert mock_insert.called
    _, kwargs = mock_insert.call_args
    assert kwargs["table"] == config.plate_events_table_name
    assert "plate_event_id" in kwargs["columns"]
    # values length should match the columns defined in the function (14)
    assert len(kwargs["values"]) == 14
    assert kwargs["values"][0] == "pe1"


@patch("modules.services.plate_event_service.update_table")
@patch("modules.services.plate_event_service.append_timings")
def test_update_plate_event_calls_update(mock_append, mock_update):
    config = type("Config", (), {"plate_events_table_name": "plate_events"})()
    plate_event_id = "pe1"

    plate_event_service.update_plate_event(
        config,
        plate_event_id=plate_event_id,
        plate_id="p2",
        confidence=0.8,
    )

    assert mock_update.called
    _, kwargs = mock_update.call_args
    assert kwargs["where"] == "plate_event_id = ?"
    # last param should be the plate_event_id
    assert kwargs["params"][-1] == plate_event_id
    # provided plate_id and confidence should be present in params (order preserved for non-None items)
    assert "p2" in kwargs["params"]
    assert 0.8 in kwargs["params"]
    assert kwargs["table"] == config.plate_events_table_name
