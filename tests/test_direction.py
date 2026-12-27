import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

import modules.detection.pipeline as sp


def _camera(first_zone=None, last_zone=None):
    return SimpleNamespace(first_zone=first_zone, last_zone=last_zone)


def test_resolve_direction_returns_none_without_zones():
    assert sp._resolve_direction(None, ["driveway"]) is None
    assert sp._resolve_direction(_camera(), ["driveway"]) is None
    assert sp._resolve_direction(_camera("driveway", "garage"), None) is None


def test_resolve_direction_from_entered_zones():
    """Zones run from the house outwards: first = gate side, last = street
    side. An entering car crosses the street marker, an exiting one the gate."""
    cam = _camera("driveway", "street")
    assert sp._resolve_direction(cam, ["Street"]) == "entering"
    assert sp._resolve_direction(cam, ["Driveway"]) == "exiting"
    assert sp._resolve_direction(cam, ["garage"]) == "unknown"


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


def test_continuous_mode_resolves_direction_from_polygon_crossings():
    """No Frigate zones here: direction comes from the order of polygon
    crossings. Zones run from the house outwards (First zone = gate side,
    Last zone = street side) — the plate-box anchor enters the street strip
    first, then the gate strip, so process_results must receive
    direction="entering"."""
    import numpy as np

    camera = SimpleNamespace(
        name="gate_cam",
        rtsp_url=None, video_file_name="clip.mp4",
        zones=["Zone 1"],
        first_zone="First zone", last_zone="Last zone",
        polygons=[
            {"name": "Zone 1", "points": [[0, 0], [1, 0], [1, 1], [0, 1]]},
            {"name": "First zone", "points": [[0, 0.7], [0.4, 0.7], [0.4, 1], [0, 1]]},
            {"name": "Last zone", "points": [[0.6, 0.7], [1, 0.7], [1, 1], [0.6, 1]]},
        ],
    )
    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 1
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()

    class MovingBox:
        """Plate box hops from the street strip to the gate strip."""
        boxes = iter([
            (3.2, 1, 4, 3),   # anchor (0.90, 0.75) -> inside Last zone (street)
            (0, 1, 2, 3),     # anchor (0.25, 0.75) -> inside First zone (gate)
        ])
        def predict(self, frame):
            box = next(self.boxes, (3.2, 1, 4, 3))
            result = Mock()
            result.ocr.text = "TEST123"
            result.ocr.confidence = 0.9
            result.detection.bounding_box.x1, result.detection.bounding_box.y1 = box[0], box[1]
            result.detection.bounding_box.x2, result.detection.bounding_box.y2 = box[2], box[3]
            return [result]

    config.alpr = MovingBox()

    directions = []

    def fake_results(config, event_id, results, plates, frame, mqtt_client, camera_name,
                     event, proc_res, orig_res, detected_at, direction=None, entered_zones=None):
        directions.append(direction)
        return False

    capture = FakeCaptureLike()
    controller = FakeController()

    with patch("modules.detection.pipeline.initialize_video", return_value=(capture, 4, 4, (4, 4))), \
         patch("modules.detection.pipeline.get_event") as mock_get_event, \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", side_effect=fake_results), \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}):
        ev = Mock()
        ev.vehicle_in_detection_zone = 1
        mock_get_event.return_value = ev
        sp.process_stream(config, "continuous-gate_cam-1", camera, "gate_cam", Mock(), 0.0, None,
                          capture=capture, episode_controller=controller, stats={})

    assert "entering" in [d for d in directions if d], directions


class FakeCaptureLike:
    def __init__(self):
        self.i = 0
    def isOpened(self):
        return True
    def read(self):
        self.i += 1
        if self.i <= 4:
            return True, np.zeros((4, 4, 3), np.uint8)
        return False, None
    def get(self, prop):
        return 10.0
    def set(self, prop, value):
        return True
    def release(self):
        pass


class FakeController:
    def __init__(self):
        self.count = 0
    def observe(self, frame):
        pass
    def should_continue(self):
        self.count += 1
        return self.count <= 3
