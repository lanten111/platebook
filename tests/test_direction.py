import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

import modules.detection.pipeline as sp


def _camera(first_zone=None, last_zone=None):
    return SimpleNamespace(first_zone=first_zone, last_zone=last_zone)


def test_resolve_direction_returns_none_without_zones():
    assert sp._resolve_direction(None, ["driveway"]) is None
    assert sp._resolve_direction(_camera(), ["driveway"]) is None
    assert sp._resolve_direction(_camera("driveway", "garage"), None) is None


def test_resolve_direction_from_entered_zones():
    cam = _camera("driveway", "garage")
    assert sp._resolve_direction(cam, ["Driveway"]) == "entering"
    assert sp._resolve_direction(cam, ["garage"]) == "exiting"
    assert sp._resolve_direction(cam, ["street"]) == "unknown"


def test_process_results_persists_and_publishes_direction():
    config = Mock()
    config.snapshots_path = tempfile.mkdtemp()
    config.fuzzy_match = 0.9
    config.executor = Mock()
    sp.plate_event_groups.clear()
    sp.plate_identified_store.clear()
    matched = ({"plate_id": "p1", "number": "TEST123", "enabled": 1}, 1.0)

    result = Mock()
    result.ocr.text = "TEST123"
    result.ocr.confidence = 0.95
    result.detection.bounding_box.x1 = 1
    result.detection.bounding_box.y1 = 2
    result.detection.bounding_box.x2 = 10
    result.detection.bounding_box.y2 = 20

    with patch("modules.detection.pipeline.match_detected_plates", return_value=matched), \
         patch("modules.detection.pipeline.get_plate_events_by_event", return_value=[]), \
         patch("modules.detection.pipeline.create_plate_event") as mock_create, \
         patch("modules.detection.pipeline.update_plate_event") as mock_update, \
         patch("modules.detection.pipeline.update_plate"), \
         patch("modules.detection.pipeline.cv2.imwrite"), \
         patch("modules.detection.pipeline.draw_annotations"):
        sp.process_results(
            config, "e1", [result], [], "FRAME", None, "cam", Mock(),
            (100, 100), (100, 100), Mock(),
            direction="entering", entered_zones=["driveway"],
        )

    args, kwargs = mock_create.call_args
    assert kwargs["direction"] == "entering"
    mock_update.assert_not_called()

    notify_call = next(c for c in config.executor.submit.call_args_list
                       if c.args and getattr(c.args[0], "__name__", "") == "send_detection_notification")
    assert notify_call.kwargs["direction"] == "entering"
    assert notify_call.kwargs["entered_zones"] == ["driveway"]


def test_frigate_caller_forwards_entered_zones_to_process_stream():
    from modules.frigate import events as fe

    config = Mock()
    config.snapshots_path = tempfile.mkdtemp()
    camera = _camera("plate_driveway", "plate_driveway")
    camera.name = "outside_driveway"
    config.cameras = [camera]

    with patch("modules.frigate.events.claim_event", return_value=True), \
         patch("modules.frigate.events.get_event", return_value=None), \
         patch("modules.frigate.events.create_event"), \
         patch("modules.frigate.events.process_stream") as mock_stream:
        fe.process_plate_recognition(
            config, "e1", "outside_driveway", ["plate_driveway"], ["plate_driveway"],
            camera, Mock(), None, 0.0,
        )

    assert mock_stream.call_args.kwargs.get("entered_zones") == ["plate_driveway"]
