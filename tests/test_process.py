# python
import os
from unittest.mock import patch, Mock
import pytest

from modules.api import server


@patch("modules.api.server.render_template")
@patch("modules.api.server.get_events")
def test_get_events_api_renders_template_sorted(mock_get_events, mock_render):
    # prepare events unsorted
    mock_get_events.return_value = [
        {"created_at": "2020-01-02 00:00:00.000000", "detect_event_id": "d2", "id": 1, "message": "m"},
        {"created_at": "2020-01-01 00:00:00.000000", "detect_event_id": "d1", "id": 2, "message": "m"},
    ]
    mock_render.return_value = "RENDERED"
    # ensure config used for url building
    server.config = type("C", (), {"server_host": "h", "server_port": 8000})()
    client = server.app.test_client()
    resp = client.get("/")

    assert resp.status_code == 200
    assert b"RENDERED" in resp.data
    # render_template called with sorted rows
    mock_render.assert_called_once()
    args, kwargs = mock_render.call_args
    assert args[0] == "plates.html"
    rows = kwargs.get("rows") or args[1].get("rows")
    assert rows[0]["detect_event_id"] == "d2"


@patch("modules.api.server.get_plate_events_by_event")
@patch("modules.api.server.get_plates")
def test_get_plate_events_api_returns_json_and_enriches(mock_get_plates, mock_get_plate_events):
    server.config = type("C", (), {"server_host": "host", "server_port": 1234})()
    # single plate_event that should be enriched
    pe = {
        "plate_event_id": "pe1",
        "plate_id": "p1",
        "identified": 1,
        "confidence": "90%",
        "created_at": "2020-01-01 00:00:00.000000",
        "id": "x",
    }
    mock_get_plate_events.return_value = [pe]
    mock_get_plates.return_value = {"vehicle_brand": "B", "vehicle_model": "M", "vehicle_owner": "O", "number": "NUM"}

    client = server.app.test_client()
    resp = client.get("/plate-events/evt1")

    assert resp.status_code == 200
    data = resp.get_json()
    assert isinstance(data, list)
    assert data[0]["snapshot"].startswith(f"http://{server.config.server_host}:{server.config.server_port}/plate-events/snapshot/")
    # enriched fields present from get_plates
    assert data[0]["vehicle_brand"] == "B"
    assert data[0]["number"] == "NUM"


@patch("modules.api.server.get_event_clip")
def test_serve_clip_api_delegates_to_service(mock_get_event_clip):
    server.config = type("C", (), {"server_host": "h", "server_port": 1})()
    mock_get_event_clip.return_value = "CLIP_SENT"
    client = server.app.test_client()
    resp = client.get("/events/clip/e1")

    assert resp.status_code == 200
    assert b"CLIP_SENT" in resp.data
    mock_get_event_clip.assert_called_once_with(server.config, "e1")


@patch("modules.api.server.get_plate_event_image")
def test_serve_image_api_delegates_to_service(mock_get_image):
    mock_get_image.return_value = ("IMG", 200)
    client = server.app.test_client()
    resp = client.get("/plate-events/snapshot/pe1")

    # Flask will convert returned tuple into proper response
    assert resp.status_code == 200
    assert b"IMG" in resp.data
    mock_get_image.assert_called_once_with(server.config, "pe1")


@patch("modules.api.server.create_plate")
def test_create_plate_api_calls_service_and_returns_json(mock_create_plate):
    server.config = type("C", (), {})()
    mock_create_plate.return_value = {"plate_id": "p1"}
    client = server.app.test_client()
    form = {
        "vehicle_brand": "B",
        "vehicle_model": "M",
        "vehicle_owner": "O",
        "number": "NUM",
        "enabled": "0",
        "access_level": "admin",
    }
    resp = client.post("/plates", data=form)
    assert resp.status_code == 200
    assert resp.get_json() == {"plate_id": "p1"}
    mock_create_plate.assert_called_once()
    # first two args are config and brand/model/owner/number
    called_args = mock_create_plate.call_args[0]
    assert called_args[1] == "B"
    assert called_args[4] == "NUM"


@patch("modules.api.server.get_plates")
@patch("modules.api.server.update_plate")
def test_update_plate_api_calls_update(mock_update_plate, mock_get_plates):
    server.config = type("C", (), {})()
    mock_get_plates.return_value = {"plate_id": "p2", "is_guest": 0}
    mock_update_plate.return_value = {"plate_id": "p2"}
    client = server.app.test_client()
    data = {
        "vehicle_brand": "B2",
        "vehicle_model": "M2",
        "vehicle_owner": "O2",
        "number": "NUM2",
        "enabled": "1",
        "access_level": "user",
    }
    resp = client.put("/plates/p2", data=data)
    assert resp.status_code == 200
    assert resp.get_json() == {"plate_id": "p2"}
    mock_update_plate.assert_called_once()
    called_args, called_kwargs = mock_update_plate.call_args
    assert called_args[1] == "p2"
    assert "vehicle_brand" in called_kwargs


@patch("modules.api.server.get_plates")
def test_get_plates_api_returns_sorted_list(mock_get_plates):
    # create two plates with different last_seen_at
    p1 = {"last_seen_at": "2020-01-02 00:00:00.000000"}
    p2 = {"last_seen_at": "2020-01-01 00:00:00.000000"}
    mock_get_plates.return_value = [p2, p1]
    client = server.app.test_client()
    resp = client.get("/plates")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data[0]["last_seen_at"] == p1["last_seen_at"]


@patch("modules.api.server.delete_plate")
def test_delete_plates_api_returns_confirmation(mock_delete):
    mock_delete.return_value = None
    client = server.app.test_client()
    resp = client.delete("/plates/p42")
    assert resp.status_code == 200
    assert resp.get_json() == "Plate p42 deleted successfully."
    mock_delete.assert_called_once_with(server.config, "p42")


def test_get_plate_api_route_is_misconfigured_returns_500():
    # Current implementation defines get_plate_api(plate_id) but route has no param - expect server error
    # Ensure exceptions are handled by the app and a 500 status is returned
    # Force non-testing mode so exceptions are not propagated
    server.app.testing = False
    client = server.app.test_client()
    resp = client.get("/plate")
    assert resp.status_code == 500
