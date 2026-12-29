# python
import os
import tempfile
from unittest.mock import Mock, patch

import numpy as np

from modules.configuration.settings import Config
from modules.detection.pipeline import process_stream


class FakeCapture:
    """Readable 'video' of `frames` frames at the given fps."""

    def __init__(self, frames, fps):
        self.frames = frames
        self.fps = fps
        self.i = 0

    def isOpened(self):
        return True

    def read(self):
        self.i += 1
        if self.i <= self.frames:
            return True, np.zeros((4, 4, 3), np.uint8)
        return False, None

    def get(self, prop):
        return self.fps

    def set(self, prop, value):
        return True

    def release(self):
        pass


class BigFrameCapture(FakeCapture):
    """FakeCapture with a roomy frame so centered synthetic car boxes are
    never edge-clipped (the direction-trend tests isolate size, not clipping)."""

    def read(self):
        ok, frame = super().read()
        return (ok, np.zeros((100, 100, 3), np.uint8)) if ok else (False, None)


def _run(event_id, frames=20, fps=10):
    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 10
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    # predict finds a registered plate every time
    result = Mock()
    result.ocr.text = "TEST123"
    result.ocr.confidence = 0.99
    result.detection.bounding_box.x1, y1, x2, y2 = 1, 2, 10, 20
    config.alpr.predict.return_value = [result]
    config.alpr.predict.return_value[0].detection.bounding_box.y1 = 2
    config.alpr.predict.return_value[0].detection.bounding_box.x2 = 10
    config.alpr.predict.return_value[0].detection.bounding_box.y2 = 20
    config.alpr.predict.return_value[0].detection.bounding_box.x1 = 1

    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"

    stats = {}
    with patch("modules.detection.pipeline.initialize_video", return_value=(FakeCapture(frames, fps), 4, 4, (4, 4))), \
         patch("modules.detection.pipeline.get_event") as mock_get_event, \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[{"plate_id": "p1", "number": "TEST123", "enabled": 1}]), \
         patch("modules.detection.pipeline.process_results", return_value=True) as mock_pr, \
         patch("modules.detection.pipeline.update_event") as mock_update_event, \
         patch("modules.replay.overlay.burn_overlay_replay_local"), \
         patch("modules.replay.overlay.convert_clip_to_webm"), \
         patch("modules.detection.pipeline.plate_event_groups", {}):
        # Frigate keeps the vehicle in zone forever (end never arrives)
        ev = Mock()
        ev.vehicle_in_detection_zone = 1
        mock_get_event.return_value = ev
        process_stream(config, event_id, camera, "test", Mock(), 0.0, None, stats=stats)
    return stats, mock_pr, mock_update_event


def test_real_event_keeps_detecting_during_tail_after_identify():
    stats, mock_pr, mock_update_event = _run("1757970016.964859-171")
    # 20 frames, skip 5: the match at frame 5 does not stop detection — ALPR
    # keeps running so the replay overlay keeps tracking the plate
    assert stats["prediction_frames"] == 4  # frames 5, 10, 15, 20
    # the tail (5s * 10fps = 50 frames) is bounded by the clip: the fake video
    # ends at frame 20
    assert stats["frames"] == 20
    assert mock_pr.call_count == 4
    # terminal state 2 prevents later Frigate messages from re-triggering
    assert mock_update_event.call_args.kwargs["event_processing"] == 2


def test_debug_event_keeps_predicting_after_identify():
    stats, mock_pr, mock_update_event = _run("test-upload-123")
    # full clip processed despite the match
    assert stats["prediction_frames"] == 4  # frames 5, 10, 15, 20
    assert stats["frames"] == 20  # entire clip processed
    assert mock_pr.call_count == 4


def test_detection_timeout_stops_endless_stream():
    import time

    class SlowCapture(FakeCapture):
        def read(self):
            time.sleep(0.02)
            return super().read()

    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 0.01
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    config.alpr.predict.return_value = []
    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"
    stats = {}
    ev = Mock()
    ev.vehicle_in_detection_zone = 1

    with patch("modules.detection.pipeline.initialize_video", return_value=(SlowCapture(1000, 20), 4, 4, (4, 4))), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", return_value=False), \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}):
        process_stream(config, "endless-event", camera, "test", Mock(), 0.0, None, stats=stats)

    assert stats["frames"] == 1  # timeout broke the loop instead of running forever


def test_episode_controller_reuses_capture_and_stops_when_controller_says():
    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    config.alpr.predict.return_value = []
    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"
    ev = Mock()
    ev.vehicle_in_detection_zone = 0  # would stop immediately without the controller
    controller = Mock()
    controller.should_continue.side_effect = [True, False]
    capture = FakeCapture(100, 20)

    with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", return_value=False), \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}):
        process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                       capture=capture, episode_controller=controller)

    assert controller.observe.called
    assert capture.i == 1  # one frame read, then the controller stopped the loop


def test_continuous_session_keeps_detecting_after_identify():
    class SessionController:
        def __init__(self):
            self.motion_detected = True
            self.frames_seen = 0

        def observe(self, frame):
            self.frames_seen += 1
            self.motion_detected = True

        def should_continue(self):
            # the Event Window: the episode ends here even if the car is
            # still in view — a hard stop
            return self.frames_seen < 20

    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    result = Mock()
    result.ocr.text = "TEST123"
    result.ocr.confidence = 0.99
    result.detection.bounding_box.x1, result.detection.bounding_box.y1 = 1, 2
    result.detection.bounding_box.x2, result.detection.bounding_box.y2 = 10, 20
    config.alpr.predict.return_value = [result]
    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"
    ev = Mock()
    ev.vehicle_in_detection_zone = 1
    controller = SessionController()
    stats = {}

    with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[{"plate_id": "p1", "number": "TEST123", "enabled": 1}]), \
         patch("modules.detection.pipeline.process_results", return_value=True) as mock_results, \
         patch("modules.detection.pipeline.update_event") as mock_update, \
         patch("modules.detection.pipeline.plate_event_groups", {}):
        process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                       capture=FakeCapture(50, 20), episode_controller=controller, stats=stats)

    assert mock_results.call_count == 4  # frames 5, 10, 15, 20
    assert stats["prediction_frames"] == 4
    assert stats["frames"] == 20  # the Event Window hard-stops the episode at
    # frame 20 even though the 50-frame clip continues and the car is active
    assert mock_update.call_count == 1
    assert mock_update.call_args.kwargs["event_processing"] == 2


def test_post_identify_tail_ends_loop_while_event_still_active():
    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    result = Mock()
    result.ocr.text = "TEST123"
    result.ocr.confidence = 0.99
    result.detection.bounding_box.x1, result.detection.bounding_box.y1 = 1, 2
    result.detection.bounding_box.x2, result.detection.bounding_box.y2 = 10, 20
    config.alpr.predict.return_value = [result]
    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"
    ev = Mock()
    ev.vehicle_in_detection_zone = 1  # Frigate still reports the car in zone
    stats = {}

    with patch("modules.detection.pipeline.initialize_video", return_value=(FakeCapture(200, 10), 4, 4, (4, 4))), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[{"plate_id": "p1", "number": "TEST123", "enabled": 1}]), \
         patch("modules.detection.pipeline.process_results", return_value=True), \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}):
        process_stream(config, "1757970016.964859-171", camera, "test", Mock(), 0.0, None, stats=stats)

    # match at frame 5; tail = 5s * 10fps = 50 frames -> the loop ends at
    # frame 55 instead of running to the clip/timeout end
    assert stats["frames"] == 55
    assert stats["prediction_frames"] == 10  # frames 5..50; 55 breaks before predicting


def test_trigger_frame_is_processed_and_motion_no_longer_suppresses_alpr():
    controller = Mock()
    controller.should_continue.side_effect = [True, False]
    controller.motion_detected = False  # must NOT gate per-frame prediction anymore
    trigger_frame = np.full((4, 4, 3), 77, dtype=np.uint8)
    capture = FakeCapture(10, 20)

    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 1
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    result = Mock()
    result.ocr.text = "TEST123"
    result.ocr.confidence = 0.99
    result.detection.bounding_box.x1, result.detection.bounding_box.y1 = 1, 2
    result.detection.bounding_box.x2, result.detection.bounding_box.y2 = 10, 20
    config.alpr.predict.return_value = [result]
    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"
    ev = Mock()
    ev.vehicle_in_detection_zone = 1
    seen = []

    def fake_results(config, event_id, results, plates, frame, *args, **kwargs):
        seen.append(int(frame[0, 0, 0]))
        return False

    with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", side_effect=fake_results), \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}):
        process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                       capture=capture, episode_controller=controller,
                       initial_frame=trigger_frame)

    assert seen == [77]          # the trigger frame itself reached ALPR
    assert capture.i == 0        # no capture frame consumed before it


def test_partial_session_does_not_finalize_or_clear_dedupe_state():
    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    config.alpr.predict.return_value = []
    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"
    ev = Mock()
    ev.vehicle_in_detection_zone = 1
    controller = Mock()
    controller.should_continue.side_effect = [True, False]
    replay_track = {}
    car_track = {}
    stats = {}

    with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.update_event") as mock_update, \
         patch("modules.detection.pipeline.plate_event_groups", {}) as groups, \
         patch("modules.detection.pipeline.plate_identified_store", {"e1|ABC": True}) as store:
        process_stream(config, "e1", camera, "test", Mock(), 0.0, None,
                       capture=FakeCapture(10, 20), episode_controller=controller,
                       finalize_event=False, replay_track=replay_track,
                       car_track=car_track, stats=stats)

    mock_update.assert_not_called()
    assert "e1|ABC" in store
    assert stats["car_track"] is car_track
    assert stats["overlay_track"] is replay_track


def test_car_boxes_scale_and_label_detections():
    from types import SimpleNamespace
    from modules.detection.pipeline import _car_boxes

    detections = [SimpleNamespace(
        label="car", confidence=0.87,
        bounding_box=SimpleNamespace(x1=10, y1=20, x2=110, y2=120),
    )]
    boxes = _car_boxes(detections, (200, 200), (100, 100))
    assert boxes == [(10, 55, 60, 5, "car 87%")]


def test_real_event_car_overlay_tracks_and_clears():
    from types import SimpleNamespace

    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.snapshots_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    config.alpr.predict.return_value = []
    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"
    ev = Mock()
    ev.vehicle_in_detection_zone = 1
    controller = Mock()
    controller.should_continue.side_effect = [True] * 12 + [False]
    initial = [SimpleNamespace(
        label="car", confidence=0.9,
        bounding_box=SimpleNamespace(x1=0, y1=0, x2=2, y2=2),
    )]
    car_track = {}
    stats = {}

    with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", return_value=False), \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}), \
         patch("modules.continuous.gates.VehicleGate") as gate_cls:
        gate_cls.return_value.detect.return_value = []
        process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                       capture=FakeCapture(20, 10), episode_controller=controller,
                       car_detections=initial, car_track=car_track, stats=stats)

    assert car_track[1]  # initial car box from the confirming frame
    assert 5 in car_track
    assert car_track[5] == []  # overlay cleared when the car is no longer detected



def test_alpr_timing_logs_per_call_not_cumulative():
    import time as wall_time

    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 10
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()

    def slow_predict(_frame):
        wall_time.sleep(0.02)
        return []

    config.alpr.predict.side_effect = slow_predict
    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"
    ev = Mock()
    ev.vehicle_in_detection_zone = 1

    with patch("modules.detection.pipeline.initialize_video", return_value=(FakeCapture(20, 10), 4, 4, (4, 4))), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}), \
         patch("modules.detection.pipeline.append_timings") as mock_append:
        process_stream(config, "test-upload-timing", camera, "test", Mock(), 0.0, None, stats={})

    values = [call.args[1] for call in mock_append.call_args_list if call.args[0] == "alpr_process"]
    assert len(values) == 4  # frames 5, 10, 15, 20
    # A cumulative total would grow by ~20ms per call; a per-call delta stays flat.
    assert max(values) - min(values) < 0.03


def test_episode_ends_early_when_vehicle_disappears():
    """The Event Window is the CAP: a continuous episode also ends when the
    vehicle model stops seeing the car (6 consecutive empty detection passes)
    instead of burning the rest of the window."""
    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    config.alpr.predict.return_value = []
    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"
    ev = Mock()
    ev.vehicle_in_detection_zone = 1

    class WideOpenController:
        """The Event Window would allow 100+ frames — the early end must
        finish the episode before that."""
        def __init__(self):
            self.frames_seen = 0

        def observe(self, frame):
            self.frames_seen += 1

        def should_continue(self):
            return self.frames_seen < 300

    capture = FakeCapture(300, 20)
    detect_calls = []

    from types import SimpleNamespace as _NS
    car = _NS(label="car", confidence=0.9,
              bounding_box=_NS(x1=1, y1=1, x2=3, y2=3))
    gate = Mock()
    gate.detect.side_effect = lambda frame: (
        detect_calls.append(frame) or
        ([car] if len(detect_calls) <= 3 else []))  # car for 3 passes, then gone

    with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", return_value=False), \
         patch("modules.detection.pipeline.update_event") as mock_update, \
         patch("modules.detection.pipeline.plate_event_groups", {}):
        process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                       capture=capture, episode_controller=WideOpenController(),
                       vehicle_gate=gate)

    # the model saw the car on 3 passes, then 6 empty passes ended the episode
    assert len(detect_calls) == 9
    # the episode finished properly (event finalized) well before the 300-frame window
    assert mock_update.called
    assert capture.i < 300


def test_prime_frames_are_alprd_and_recorded_before_live_loop():
    """The watcher's pre-trigger frames (the approach) are ALPR'd and recorded
    FIRST — plates visible during the approach are read even when the car
    parks fast."""
    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"
    ev = Mock()
    ev.vehicle_in_detection_zone = 1

    class SlowController:
        def observe(self, frame):
            pass

        def should_continue(self):
            return SlowController.passes < 6

    SlowController.passes = 0
    capture = FakeCapture(50, 20)

    alpr_frames = []

    def fake_predict(frame):
        alpr_frames.append(frame.tobytes())  # identify frames by content
        return []

    from types import SimpleNamespace as _NS
    primes = [np.full((4, 4, 3), v, np.uint8) for v in (10, 20, 30, 40, 50, 60)]

    stats = {}
    with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", return_value=False), \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}):
        config.alpr.predict.side_effect = fake_predict
        process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                       capture=capture, episode_controller=SlowController(),
                       stats=stats, prime_frames=primes)

    # the primes are processed first; the ALPR skip lands on the 5th frame —
    # a prime frame (6 primes given) — so the approach gets its ALPR passes
    assert alpr_frames[0] == primes[4].tobytes()
    # the primes are the clip's start: the recorder's first frame is prime 1
    assert stats.get("rec_first_frame") == 1
    # the primes were processed as part of the episode's frame budget
    assert stats.get("frames", 0) >= 6


def test_priming_misses_do_not_end_the_episode():
    """The preroll shows the approach BEFORE the trigger — the car being far
    away or absent in those frames is expected. Empty detection passes on
    primed frames must not accrue toward the 6-miss early end, or the
    episode dies during priming and the trigger moment is never recorded."""
    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    config.alpr.predict.return_value = []
    camera = Mock()
    camera.rtsp_url = None
    camera.video_file_name = "clip.mp4"
    ev = Mock()
    ev.vehicle_in_detection_zone = 1

    class WideOpenController:
        def __init__(self):
            self.frames_seen = 0

        def observe(self, frame):
            self.frames_seen += 1

        def should_continue(self):
            return self.frames_seen < 300

    capture = FakeCapture(300, 20)  # CAP_PROP_FPS 20 → car_interval 10
    primes = [np.full((4, 4, 3), v, np.uint8) for v in range(20)]

    detect_calls = []
    gate = Mock()
    gate.detect.side_effect = lambda frame: (detect_calls.append(frame) or [])
    # the model never sees a car — priming misses (frames 10, 20) must not
    # count, so the episode ends only after 6 LIVE misses (frames 30..80)

    with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", return_value=False), \
         patch("modules.detection.pipeline.update_event") as mock_update, \
         patch("modules.detection.pipeline.plate_event_groups", {}):
        process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                       capture=capture, episode_controller=WideOpenController(),
                       vehicle_gate=gate, prime_frames=primes)

    # 2 detection ticks happened during priming (frames 10, 20) + 6 live
    # misses (frames 30..80) — the streak only started counting live
    assert len(detect_calls) == 8
    # the episode survived priming (ended well after the 20 primed frames)
    assert capture.i > 20
    assert mock_update.called


def test_car_position_feeds_zone_sequence_and_resolves_direction(caplog):
    """Direction must resolve as soon as the CAR is seen — the episode's
    vehicle-detection ticks feed the zone sequence with the car's own
    anchor, plate reads or not."""
    from types import SimpleNamespace as NS
    import logging

    from modules.detection.pipeline import polygon_zone_sequence
    polygon_zone_sequence.clear()

    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.snapshots_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    config.alpr.predict.return_value = []
    camera = NS(
        name="c1", rtsp_url=None, video_file_name="clip.mp4",
        polygons=[{"name": "Zone 1",
                   "points": [[0.3, 0.3], [0.7, 0.3], [0.7, 0.7], [0.3, 0.7]]}],
        zones=["Zone 1"],
        # zones run from the house outwards: the car sits in the street-side
        # marker (last_zone) -> seen only there = entering
        first_zone="Gate", last_zone="Zone 1",
    )
    ev = Mock()
    ev.vehicle_in_detection_zone = 1

    class WideOpenController:
        def __init__(self):
            self.frames_seen = 0

        def observe(self, frame):
            self.frames_seen += 1

        def should_continue(self):
            return self.frames_seen < 300

    capture = FakeCapture(300, 20)  # car_interval = 10 -> ticks at frames 10, 20, ...
    gate = Mock()
    # car box in full-frame pixels; anchor lands at normalized (0.5, 0.5)
    gate.detect.return_value = [NS(label="car", confidence=0.9,
                                   bounding_box=NS(x1=1, y1=1, x2=3, y2=2))]

    with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", return_value=False), \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}), \
         patch("modules.detection.pipeline.logger") as log_mock:
        process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                       capture=capture, episode_controller=WideOpenController(),
                       vehicle_gate=gate, finalize_event=False)

    assert polygon_zone_sequence.get("continuous-c1") == ["Zone 1"]
    info_texts = [str(c.args[0]) for c in log_mock.info.call_args_list]
    assert any("travel direction resolved to entering from the car position" in t
               for t in info_texts), info_texts
    polygon_zone_sequence.clear()


def test_box_size_trend_resolves_direction_without_zones():
    """Direction from the car box area across detection ticks — no zones, no
    polygons needed. Growing box = entering (approaching this camera),
    shrinking = exiting, ~constant = no verdict. First verdict wins."""
    from types import SimpleNamespace as NS

    from modules.detection.pipeline import CAR_BOX_GROWTH_RATIO, polygon_zone_sequence
    assert CAR_BOX_GROWTH_RATIO == 0.15
    polygon_zone_sequence.clear()

    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.snapshots_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.continuous_direction_growth = 15.0
    config.executor = Mock()
    config.alpr = Mock()
    config.alpr.predict.return_value = []
    camera = NS(name="c1", rtsp_url=None, video_file_name="clip.mp4",
                polygons=[], zones=[], first_zone="", last_zone="")
    ev = Mock()
    ev.vehicle_in_detection_zone = 1

    class WideOpenController:
        def __init__(self):
            self.frames_seen = 0

        def observe(self, frame):
            self.frames_seen += 1

        def should_continue(self):
            return self.frames_seen < 60

    capture = BigFrameCapture(60, 20)  # car_interval = 10 -> ticks at 10, 20, 30, ...

    def run(areas):
        """areas: per-tick box sizes (full-frame px, square boxes)."""
        calls = {"n": 0}

        def detect(frame):
            size = areas[min(calls["n"], len(areas) - 1)]
            calls["n"] += 1
            return [NS(label="car", confidence=0.9,
                       bounding_box=NS(x1=(100 - size) / 2, y1=(100 - size) / 2,
                                       x2=(100 + size) / 2, y2=(100 + size) / 2))]
        gate = Mock()
        gate.detect.side_effect = detect
        log_mock = Mock()
        with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
             patch("modules.detection.pipeline.get_event", return_value=ev), \
             patch("modules.detection.pipeline._load_plate_event_groups"), \
             patch("modules.detection.pipeline.get_plates", return_value=[]), \
             patch("modules.detection.pipeline.process_results", return_value=False), \
             patch("modules.detection.pipeline.update_event"), \
             patch("modules.detection.pipeline.plate_event_groups", {}), \
             patch("modules.detection.pipeline.logger") as logger:
            process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                           capture=BigFrameCapture(60, 20), episode_controller=WideOpenController(),
                           vehicle_gate=gate, finalize_event=False)
        return [str(c.args[0]) for c in logger.info.call_args_list]

    growing = run([1, 2, 4])      # 1 -> 4 px box: +300%
    assert any("direction: entering" in t for t in growing), growing

    shrinking = run([4, 2, 1])    # 4 -> 1 px: -75%
    assert any("direction: exiting" in t for t in shrinking), shrinking

    steady = run([2, 2, 2])       # ~0% growth: under the 15% floor
    assert not any("direction:" in t for t in steady), steady
    polygon_zone_sequence.clear()


def test_direction_growth_knob_and_invert():
    """continuous_direction_growth (%) sets the box-size threshold;
    camera.direction_invert flips the verdict for street-side cameras."""
    from types import SimpleNamespace as NS

    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.snapshots_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    config.alpr.predict.return_value = []
    config.continuous_direction_growth = 60  # need ±60% box-area change
    ev = Mock()
    ev.vehicle_in_detection_zone = 1

    class WideOpenController:
        def __init__(self):
            self.frames_seen = 0

        def observe(self, frame):
            self.frames_seen += 1

        def should_continue(self):
            return self.frames_seen < 60

    def run(areas, invert):
        camera = NS(name="c1", rtsp_url=None, video_file_name="clip.mp4",
                    polygons=[], zones=[], first_zone="", last_zone="",
                    direction_invert=invert)
        calls = {"n": 0}

        def detect(frame):
            size = areas[min(calls["n"], len(areas) - 1)]
            calls["n"] += 1
            return [NS(label="car", confidence=0.9,
                       bounding_box=NS(x1=(100 - size) / 2, y1=(100 - size) / 2,
                                       x2=(100 + size) / 2, y2=(100 + size) / 2))]
        gate = Mock()
        gate.detect.side_effect = detect
        with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
             patch("modules.detection.pipeline.get_event", return_value=ev), \
             patch("modules.detection.pipeline._load_plate_event_groups"), \
             patch("modules.detection.pipeline.get_plates", return_value=[]), \
             patch("modules.detection.pipeline.process_results", return_value=False), \
             patch("modules.detection.pipeline.update_event"), \
             patch("modules.detection.pipeline.plate_event_groups", {}), \
             patch("modules.detection.pipeline.logger") as logger:
            process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                           capture=BigFrameCapture(60, 20), episode_controller=WideOpenController(),
                           vehicle_gate=gate, finalize_event=False)
        return [str(c.args[0]) for c in logger.info.call_args_list]

    # +56% box area: under the 60% knob -> no verdict
    assert not any("direction:" in t for t in run([4, 4, 5], invert=False))
    # +300% growth: normal -> entering, inverted -> exiting
    assert any("direction: entering" in t for t in run([1, 2, 4], invert=False))
    inverted = run([1, 2, 4], invert=True)
    assert any("direction: exiting" in t and "(inverted)" in t for t in inverted), inverted
    # shrinking, inverted -> entering
    assert any("direction: entering" in t and "(inverted)" in t for t in run([4, 2, 1], invert=True))


def test_direction_updates_continuously_as_car_approaches_then_recedes():
    """Unlike zone crossings (first mattered), the box-size trend needs ~5
    ticks for confidence and keeps updating: a car that approaches and then
    backs away updates entering -> exiting, with no schema change."""
    from types import SimpleNamespace as NS

    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.snapshots_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.continuous_direction_growth = 15.0
    config.executor = Mock()
    config.alpr = Mock()
    config.alpr.predict.return_value = []
    camera = NS(name="c1", rtsp_url=None, video_file_name="clip.mp4",
                polygons=[], zones=[], first_zone="", last_zone="",
                direction_invert=False)
    ev = Mock()
    ev.vehicle_in_detection_zone = 1

    class WideOpenController:
        def __init__(self):
            self.frames_seen = 0

        def observe(self, frame):
            self.frames_seen += 1

        def should_continue(self):
            return self.frames_seen < 90

    sizes = [1, 2, 3, 4, 5, 4, 3, 2, 1]  # grow then shrink
    calls = {"n": 0}

    def detect(frame):
        size = sizes[min(calls["n"], len(sizes) - 1)]
        calls["n"] += 1
        return [NS(label="car", confidence=0.9,
                   bounding_box=NS(x1=(100 - size) / 2, y1=(100 - size) / 2,
                                       x2=(100 + size) / 2, y2=(100 + size) / 2))]
    gate = Mock()
    gate.detect.side_effect = detect

    with patch("modules.detection.pipeline.initialize_video", side_effect=AssertionError("must reuse capture")), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", return_value=False), \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}), \
         patch("modules.detection.pipeline.logger") as logger:
        process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                       capture=BigFrameCapture(90, 20), episode_controller=WideOpenController(),
                       vehicle_gate=gate, finalize_event=False)

    verdicts = [str(c.args[0]) for c in logger.info.call_args_list if "direction:" in str(c.args[0])]
    assert verdicts and "direction: entering" in verdicts[0], verdicts
    assert any("direction: exiting" in t for t in verdicts[1:]), verdicts
