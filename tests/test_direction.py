import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

import modules.detection.pipeline as sp


def _camera():
    return SimpleNamespace()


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
    camera = _camera()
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


def test_box_trend_requires_five_ticks_for_confidence():
    from modules.detection.pipeline import car_box_direction
    for n in range(5):
        assert car_box_direction([10] * n) == (None, None)


def test_box_trend_growth_and_shrink():
    from modules.detection.pipeline import car_box_direction
    assert car_box_direction([4, 4, 9, 16, 25]) == ("entering", 5.125)
    assert car_box_direction([25, 16, 9, 4, 4])[0] == "exiting"
    assert abs(car_box_direction([25, 16, 9, 4, 4])[1] - 4 / 20.5) < 1e-6


def test_box_trend_ambiguous_and_boundary():
    from modules.detection.pipeline import car_box_direction
    assert car_box_direction([100, 100, 100, 110, 110]) == (None, 1.1)   # +10%
    assert car_box_direction([100, 100, 100, 90, 90]) == (None, 0.9)     # -10%
    verdict, ratio = car_box_direction([100, 100, 100, 115, 115])        # +15% exact
    assert verdict == "entering" and abs(ratio - 1.15) < 1e-6
    verdict, ratio = car_box_direction([100, 100, 100, 85, 85])          # -15% exact
    assert verdict == "exiting" and abs(ratio - 0.85) < 1e-6


def test_box_trend_rides_out_single_tick_jitter():
    from modules.detection.pipeline import car_box_direction
    assert car_box_direction([10, 12, 11, 30, 29])[0] == "entering"
    assert car_box_direction([30, 28, 31, 29, 30])[0] is None
    assert car_box_direction([0, 0, 0, 100, 100]) == (None, None)       # degenerate older mean


def test_box_trend_invert_for_street_cameras():
    from modules.detection.pipeline import car_box_direction
    assert car_box_direction([4, 4, 9, 16, 25], invert=True)[0] == "exiting"
    assert car_box_direction([25, 16, 9, 4, 4], invert=True)[0] == "entering"
    assert car_box_direction([100, 100, 100, 110, 110], invert=True)[0] is None


def test_car_box_clipped_flags_partial_vehicles():
    """A box touching or overflowing a frame edge is a partially visible car;
    its visible box size cannot drive the direction trend."""
    from modules.detection.pipeline import car_box_clipped
    res = (640, 360)
    # (top, right, bottom, left, label) in pixels
    assert car_box_clipped((100, 400, 250, 150, "car 0.9"), res) is False
    assert car_box_clipped((100, 640, 250, 150, "car 0.9"), res) is True      # right edge
    assert car_box_clipped((100, 700, 250, 150, "car 0.9"), res) is True      # overflows right
    assert car_box_clipped((100, 500, 250, 0, "car 0.9"), res) is True        # left edge
    assert car_box_clipped((0, 500, 250, 150, "car 0.9"), res) is True        # top edge
    assert car_box_clipped((100, 500, 360, 150, "car 0.9"), res) is True      # bottom edge
    # within 1% of an edge counts as clipped; 2% inside does not
    assert car_box_clipped((100, 636, 250, 150, "car 0.9"), res) is True
    assert car_box_clipped((100, 625, 250, 150, "car 0.9"), res) is False


def test_box_trend_custom_growth_knob():
    from modules.detection.pipeline import car_box_direction
    assert car_box_direction([16, 16, 16, 25, 25], growth_ratio=0.6)[0] is None   # +56%
    assert car_box_direction([16, 16, 16, 36, 36], growth_ratio=0.6)[0] == "entering"


def test_box_trend_sliding_window_flips_on_reversal():
    from modules.detection.pipeline import car_box_direction
    window = [1, 4, 9, 16, 25]                 # approaching
    assert car_box_direction(window)[0] == "entering"
    verdicts = []
    for area in [16, 9, 4, 1]:                 # receding, old growth slides out
        window.append(area)
        verdict, _ = car_box_direction(window)
        if verdict:
            verdicts.append(verdict)
    assert verdicts[0] == "entering"           # early windows still dominated by growth
    assert verdicts[-1] == "exiting"           # confident flip once the trend reverses"


def _frigate_trend_run(sizes, invert=False, growth=15.0):
    """Run one Frigate-mode episode (no episode_controller) with a growing or
    shrinking car box, and return (info log messages, process_results kwargs)."""
    class Cap:
        def __init__(self):
            self.i = 0
        def isOpened(self): return True
        def read(self):
            self.i += 1
            # roomy frame so centered synthetic car boxes are never edge-clipped
            return (True, np.zeros((100, 100, 3), np.uint8)) if self.i <= 90 else (False, None)
        def get(self, prop): return 20.0
        def set(self, prop, v): pass
        def release(self): pass

    cap = Cap()
    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.snapshots_path = tempfile.mkdtemp()
    config.detection_mode = "frigate"
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.continuous_direction_growth = growth
    config.executor = Mock()
    fake_read = Mock()
    fake_read.ocr.text = "ABC123"
    fake_read.ocr.confidence = 0.95
    fake_read.detection.bounding_box.x1 = 0
    fake_read.detection.bounding_box.y1 = 0
    fake_read.detection.bounding_box.x2 = 2
    fake_read.detection.bounding_box.y2 = 2
    config.alpr = Mock()
    config.alpr.predict.return_value = [fake_read]
    camera = SimpleNamespace(name="c1", rtsp_url=None, video_file_name="clip.mp4",
                             polygons=[], zones=[], direction_invert=invert)
    ev = Mock()
    ev.vehicle_in_detection_zone = 1

    calls = {"n": 0}

    def detect(frame):
        size = sizes[min(calls["n"], len(sizes) - 1)]
        calls["n"] += 1
        centered = (100 - size) / 2.0
        return [SimpleNamespace(label="car", confidence=0.9,
                                bounding_box=SimpleNamespace(x1=centered, y1=centered,
                                                             x2=centered + size, y2=centered + size))]
    gate_cls = Mock()
    gate_cls.return_value.detect.side_effect = detect

    with patch("modules.detection.pipeline.cancel.is_requested", side_effect=lambda eid: cap.i >= 90), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", return_value=False) as mock_results, \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}), \
         patch("modules.continuous.gates.VehicleGate", gate_cls), \
         patch("modules.detection.pipeline.logger") as logger:
        sp.process_stream(config, "frigate-1", camera, "test", Mock(), 0.0, None,
                          capture=cap, finalize_event=False)

    infos = [str(c.args[0]) for c in logger.info.call_args_list]
    return infos, mock_results, gate_cls


def test_frigate_mode_runs_car_box_trend_and_sends_current_direction():
    infos, results, gate_cls = _frigate_trend_run([1, 2, 3, 4, 5, 4, 3, 2, 1])
    gate_cls.assert_called_once()  # Frigate loaded the vehicle detector itself
    assert any("direction: entering" in t for t in infos), infos
    assert any("direction: exiting" in t for t in infos), infos
    # plates sent once the trend is confident carry the current direction as-is;
    # earlier reads (before 5 ticks) legitimately carry None
    assert results.called
    directions = [c.kwargs["direction"] for c in results.call_args_list]
    assert set(directions) <= {None, "entering", "exiting"}
    assert any(d in ("entering", "exiting") for d in directions)
    assert directions[-1] in ("entering", "exiting")


def test_frigate_mode_direction_invert_and_growth_knob():
    infos, _, _ = _frigate_trend_run([1, 2, 3, 4, 5], invert=True)
    assert any("direction: exiting" in t and "(inverted)" in t for t in infos), infos
    infos, _, _ = _frigate_trend_run([4, 4, 5, 5, 5], growth=60.0)
    assert not any("direction:" in t for t in infos), infos
