import time
from unittest.mock import patch

import numpy as np

from modules.continuous.gates import MotionGate, VehicleGate


def _frame(offset=0):
    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    if offset:
        frame[:, offset:] = 255
    return frame


def test_motion_gate_ignores_static_frames_and_detects_movement():
    gate = MotionGate(threshold=50, inactivity_sec=0.2, cooldown_sec=0)
    assert gate.observe(_frame()) is False
    assert gate.observe(_frame()) is False
    assert gate.observe(_frame(40)) is True
    assert gate.should_continue() is True


def test_motion_gate_inactivity_and_rearm():
    gate = MotionGate(threshold=50, inactivity_sec=0.1, session_window_sec=0.1, cooldown_sec=0)
    gate.observe(_frame())
    gate.observe(_frame(40))
    gate.start_episode()
    assert gate.can_trigger() is False  # disarmed during an episode
    time.sleep(0.15)
    gate.rearm()
    assert gate.should_continue() is False
    assert gate.can_trigger() is False  # motion must be detected again
    gate.observe(_frame(80))
    assert gate.can_trigger() is True


def test_motion_gate_session_window_outlives_motion_window():
    clock = {"now": 100.0}
    with patch("modules.continuous.gates.time.monotonic", side_effect=lambda: clock["now"]):
        gate = MotionGate(threshold=50, inactivity_sec=3, session_window_sec=30)
        gate.observe(_frame())
        gate.observe(_frame(40))
        gate.start_episode()

        clock["now"] += 5  # brief stop: no motion, but the event session stays open
        assert gate.motion_detected is False
        assert gate.should_continue() is True

        clock["now"] += 26  # 31s since last movement: close the event
        assert gate.should_continue() is False


def test_motion_recently_strong_majority_check():
    """The mint gate: a majority of recent frames above the bar — single-frame
    spikes fail, cars seen on 2 of 3 frames pass (the strict all-3 rule missed
    cars on a CPU-starved capture loop)."""
    gate = MotionGate(threshold=50)
    gate._recent_magnitude.clear()
    gate._recent_magnitude.extend([5000, 10, 10])
    assert not gate.motion_recently_strong(150)  # lone spike
    gate._recent_magnitude.clear()
    gate._recent_magnitude.extend([5000, 300, 10])
    assert gate.motion_recently_strong(150)      # car on 2 frames
    gate._recent_magnitude.clear()
    gate._recent_magnitude.extend([200, 300, 400])
    assert gate.motion_recently_strong(150)      # fully sustained


def test_vehicle_gate_classes_and_confidence():
    from types import SimpleNamespace
    from unittest.mock import Mock

    gate = VehicleGate(objects=["car"], conf_thresh=0.5)
    detector = Mock()
    detector.predict.return_value = [SimpleNamespace(label="car", confidence=0.9)]
    with patch("open_image_models.detection.factory.create_detector", return_value=detector):
        assert gate.vehicle_detected(_frame()) is True

    detector.predict.return_value = [SimpleNamespace(label="person", confidence=0.9)]
    assert gate.vehicle_detected(_frame()) is False

    detector.predict.return_value = [SimpleNamespace(label="car", confidence=0.2)]
    assert gate.vehicle_detected(_frame()) is False


def test_vehicle_gate_falls_back_to_motion_only_when_model_unavailable():
    with patch("open_image_models.detection.factory.create_detector", side_effect=RuntimeError("no model")):
        gate = VehicleGate(objects=["car"])
        assert gate.vehicle_detected(_frame()) is True


def test_vehicle_gate_ignores_person_detections():
    from types import SimpleNamespace
    from unittest.mock import Mock

    gate = VehicleGate(objects=["car", "motorcycle", "bus", "truck"])
    detector = Mock()
    detector.predict.return_value = [
        SimpleNamespace(label="person", confidence=0.99),
        SimpleNamespace(label="car", confidence=0.8),
    ]
    with patch("open_image_models.detection.factory.create_detector", return_value=detector):
        assert gate.vehicle_detected(_frame()) is True
        results = gate.detect(_frame())
    assert [r.label for r in results] == ["car"]


def test_motion_gate_rearms_only_after_motion_goes_quiet():
    clock = {"now": 100.0}
    with patch("modules.continuous.gates.time.monotonic", side_effect=lambda: clock["now"]):
        gate = MotionGate(threshold=50, inactivity_sec=3, session_window_sec=30)
        gate.observe(_frame())
        gate.observe(_frame(40))
        gate.start_episode()

        clock["now"] += 1
        gate.observe(_frame(80))
        assert gate.rearm() is False  # motion still present

        clock["now"] += 4  # beyond the short inactivity window
        assert gate.rearm() is True
        assert gate.can_trigger() is False  # still needs fresh motion
        gate.observe(_frame(120))
        assert gate.can_trigger() is True


def test_last_motion_and_cooldown_starts_at_finish():
    clock = {"now": 100.0}
    with patch("modules.continuous.gates.time.monotonic", side_effect=lambda: clock["now"]):
        gate = MotionGate(inactivity_sec=3, session_window_sec=30, cooldown_sec=5)
        gate.observe(_frame())
        gate.observe(_frame(40))
        assert gate.last_motion == 100.0

        gate.start_episode()
        clock["now"] += 2
        gate.finish()
        assert gate.cooldown_passed() is False  # cooldown starts at close

        clock["now"] += 6
        assert gate.cooldown_passed() is True
        assert gate.rearm() is True
        gate.observe(_frame(80))
        assert gate.can_trigger() is True


def test_sustained_magnitude_ignores_single_frame_spikes():
    """A one-frame motion spike (IR exposure jump / decode glitch) shows a
    large max but a tiny sustained value; a driving car stays strong."""
    gate = MotionGate(threshold=50, strong_px=400)

    # one strong frame followed by quiet frames: the spike must not sustain
    gate._recent_magnitude.clear()
    gate._recent_magnitude.extend([500, 10, 10])
    assert gate.moving_magnitude() == 500
    assert gate.sustained_magnitude() == 10

    # a driving car: strong motion on consecutive frames
    gate._recent_magnitude.clear()
    gate._recent_magnitude.extend([500, 450, 480])
    assert gate.sustained_magnitude() == 450

    # empty buffer
    gate._recent_magnitude.clear()
    assert gate.sustained_magnitude() == 0


def test_sustained_motion_comes_from_real_frames():
    gate = MotionGate(threshold=50, strong_px=400, inactivity_sec=1.0)
    gate.observe(_frame())
    gate.observe(_frame())
    assert gate.sustained_magnitude() == 0  # static scene: nothing sustains
    gate.observe(_frame(60))
    assert gate.moving_magnitude() > 0  # the spike registers…
    assert gate.sustained_magnitude() == 0  # …but does not sustain yet
    gate.observe(_frame(80))
    assert gate.sustained_magnitude() == 0  # the old quiet frames still count
    gate.observe(_frame(100))  # motion persists across the whole buffer
    assert gate.sustained_magnitude() > 0


def test_motion_bbox_tracks_changed_region():
    gate = MotionGate(threshold=50)
    gate.observe(_frame())
    assert gate.motion_bbox() is None  # nothing changed yet
    gate.observe(_frame(60))
    bbox = gate.motion_bbox()
    assert bbox is not None and bbox[2] > bbox[0] and bbox[3] > bbox[1]
    gate.observe(_frame(60))  # identical frame: no change
    assert gate.motion_bbox() is None
    gate.reset()
    assert gate.motion_bbox() is None
