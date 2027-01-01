import json
import os
import tempfile
import time
import cv2
from unittest.mock import Mock, patch

import numpy as np

from modules.configuration.settings import Camera
from modules.continuous.watcher import ContinuousWatcher


class FakeCapture:
    def __init__(self):
        self.reads = 0
        self.released = False

    def read(self):
        self.reads += 1
        return True, np.zeros((240, 320, 3), dtype=np.uint8)

    def get(self, prop):
        return 20.0

    def release(self):
        self.released = True


class FakeGate:
    def __init__(self, *args, **kwargs):
        self.trigger_count = 0
        self.continue_count = 0
        self.last_motion = time.monotonic()
        self.last_strong_motion = time.monotonic()

    def observe(self, frame):
        self.last_motion = time.monotonic()

    moving_value = 9999  # always "moving enough" unless a test lowers it

    def moving_magnitude(self):
        return self.moving_value

    def sustained_magnitude(self):
        return self.moving_value

    def motion_bbox(self):
        return None  # tests run the full-frame confirm path (no crops)

    def motion_recently_strong(self, bar, needed=2):
        return self.moving_value >= bar

    def reset(self):
        self.trigger_count = 0
        self.continue_count = 0

    def block_until(self, t):
        pass

    def motion_detected(self):
        return True

    def should_continue(self):
        self.continue_count += 1
        return self.continue_count == 1

    def can_trigger(self):
        self.trigger_count += 1
        return self.trigger_count <= 5

    def cooldown_passed(self):
        return True

    def start_episode(self):
        pass

    def rearm(self):
        pass

    def finish(self):
        pass


def _config():
    config = Mock()
    config.cameras = [Camera(name="c1", rtsp_url="rtsp://cam/stream", enabled=True)]
    config.continuous_motion_threshold = 50
    config.continuous_event_window_sec = 30
    config.detection_timeout_in_sec = 120
    config.continuous_vehicle_model = "rf-detr-nano-384-coco"
    config.continuous_vehicle_confidence = 0.5
    config.objects = ["car"]
    config.mqtt_server = "localhost"
    config.mqtt_port = 1883
    return config


def test_watcher_runs_one_episode_and_passes_shared_capture_and_mqtt():
    config = _config()
    capture = FakeCapture()
    mqtt_client = Mock(name="mqtt")

    calls = []

    def fake_process_stream(*args, **kwargs):
        calls.append((args, kwargs))
        watcher._stop.set()

    with patch("modules.continuous.watcher.initialize_video", return_value=(capture, 320, 240, (320, 240))), \
         patch("modules.continuous.watcher.MotionGate", FakeGate), \
         patch("modules.continuous.watcher.VehicleGate") as vehicle_cls, \
         patch("modules.continuous.watcher.process_stream", side_effect=fake_process_stream), \
         patch("modules.continuous.watcher.create_event"), \
         patch("modules.continuous.watcher.update_event"), \
         patch("modules.continuous.watcher.claim_event"):
        from types import SimpleNamespace as _NS
        vehicle_cls.return_value.detect.return_value = [
            _NS(label="car", confidence=0.9,
                bounding_box=_NS(x1=1, y1=2, x2=3, y2=4)),
        ]
        watcher = ContinuousWatcher(config)
        watcher.detect_interval = 0.0  # instant cadence for tests
        watcher.mqtt_client = mqtt_client
        watcher._watch_camera(config.cameras[0])

    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[3] == "c1"            # camera name
    assert args[6] is watcher.mqtt_client
    assert kwargs["capture"] is capture
    assert kwargs["episode_controller"] is not None
    assert kwargs["initial_frame"] is None  # trigger frame is in prime_frames once, not duplicated
    assert kwargs["vehicle_gate"] is watcher.vehicle_gate  # reuse the already-loaded detector
    assert vehicle_cls.call_count == 1  # no second ONNX session for the same model
    assert vehicle_cls.return_value.detect.call_count >= 2  # multi-frame confirm
    assert capture.released is True


def test_watcher_skips_episode_when_motion_is_not_a_vehicle():
    config = _config()
    capture = FakeCapture()
    with patch("modules.continuous.watcher.initialize_video", return_value=(capture, 320, 240, (320, 240))), \
         patch("modules.continuous.watcher.MotionGate", FakeGate), \
         patch("modules.continuous.watcher.VehicleGate") as vehicle_cls, \
         patch("modules.continuous.watcher.process_stream") as process_stream, \
         patch("modules.continuous.watcher.create_event"), \
         patch.object(FakeGate, "moving_value", 100):  # weak motion: below the moving-px bar
        vehicle_cls.return_value.vehicle_detected.return_value = False
        watcher = ContinuousWatcher(config)
        watcher.detect_interval = 0.0  # instant cadence for tests

        # stop after a couple of idle frames
        def fake_read():
            capture.reads += 1
            if capture.reads >= 3:
                watcher._stop.set()
            return True, np.zeros((240, 320, 3), dtype=np.uint8)
        capture.read = fake_read
        watcher._watch_camera(config.cameras[0])

    process_stream.assert_not_called()


def test_start_starts_all_enabled_cameras_and_connects_publisher():
    config = _config()
    config.cameras = [
        Camera(name=f"c{i}", rtsp_url=f"rtsp://cam/{i}", enabled=True) for i in range(3)
    ]
    watcher = ContinuousWatcher(config)
    watcher.detect_interval = 0.0  # instant cadence for tests

    started = []

    class FakeThread:
        def __init__(self, target=None, args=(), **kwargs):
            self.target = target
            self.args = args

        def start(self):
            started.append((self.target, self.args))

    with patch("modules.continuous.watcher.threading.Thread", FakeThread):
        watcher.start()

    camera_threads = [args[0].name for target, args in started if target == watcher._watch_camera]
    assert camera_threads == ["c0", "c1", "c2"]
    assert any(getattr(target, "__name__", "") == "_connect_mqtt" for target, _ in started)


def test_start_skips_mqtt_connector_for_webhook_destination():
    config = _config()
    config.destination_type = "webhook"
    config.cameras = [Camera(name="c0", rtsp_url="rtsp://cam/0", enabled=True)]
    watcher = ContinuousWatcher(config)
    watcher.detect_interval = 0.0  # instant cadence for tests

    started = []

    class FakeThread:
        def __init__(self, target=None, args=(), **kwargs):
            self.target = target
            self.args = args

        def start(self):
            started.append((self.target, self.args))

    with patch("modules.continuous.watcher.threading.Thread", FakeThread):
        watcher.start()

    assert not any(getattr(target, "__name__", "") == "_connect_mqtt" for target, _ in started)
    assert any(target == watcher._watch_camera for target, _ in started)


def test_mqtt_connector_defers_while_setup_incomplete_and_retries_in_30s():
    config = _config()
    watcher = ContinuousWatcher(config)
    waits = []

    def stop_wait(sec):
        waits.append(sec)
        return True  # signal stop so the loop exits

    watcher._stop = Mock()
    watcher._stop.is_set.return_value = False
    watcher._stop.wait.side_effect = stop_wait
    with patch("platebook.setup_check.setup_needed", return_value=True), \
         patch("modules.continuous.watcher.create_publisher_client",
               side_effect=AssertionError("must not connect during setup")):
        watcher._connect_mqtt()

    assert waits == [30]
    assert watcher.mqtt_client is None


def test_disabled_camera_stands_by_without_opening_stream():
    """A camera disabled in the settings stands down live: the watcher stops
    opening its stream and re-checks periodically until it is re-enabled."""
    config = _config()
    config.cameras[0].enabled = 0
    calls = []

    with patch("modules.continuous.watcher.initialize_video") as mock_init, \
         patch("modules.continuous.watcher.VehicleGate"), \
         patch("modules.continuous.watcher.MotionGate", FakeGate):
        w = ContinuousWatcher(config)

        def fake_wait(sec):
            calls.append(sec)
            if len(calls) >= 3:
                w._stop.set()
            return True
        w._stop.wait = fake_wait

        w._watch_camera(config.cameras[0])

    mock_init.assert_not_called()
    assert calls == [5, 5, 5]


def test_disabled_camera_stands_down_after_current_episode():
    """Disabling a camera mid-episode lets the running episode finish, then
    the watcher stands down instead of reconnecting."""
    config = _config()
    init_calls = []

    def fake_init(cfg, camera):
        init_calls.append(camera.name)
        return BoundedCapture(), 320, 240, (320, 240)

    class BoundedCapture(FakeCapture):
        def read(self):
            if self.reads >= 8:
                return False, None
            return super().read()

    def fake_stream(cfg, event_id, camera, camera_name, detected_at, start, mqtt, **kwargs):
        config.cameras[0].enabled = 0  # disabled while the episode runs
        kwargs["stats"]["identified"] = 1
        kwargs["stats"]["plate_found"] = 1

    with patch("modules.continuous.watcher.initialize_video", side_effect=fake_init), \
         patch("modules.continuous.watcher.MotionGate", FakeGate), \
         patch("modules.continuous.watcher.VehicleGate") as vehicle_cls, \
         patch("modules.continuous.watcher.process_stream", side_effect=fake_stream), \
         patch("modules.continuous.watcher.create_event"), \
         patch("modules.continuous.watcher.update_event"), \
         patch("modules.continuous.watcher.claim_event"):
        from types import SimpleNamespace as _NS
        vehicle_cls.return_value.detect.return_value = [
            _NS(label="car", confidence=0.9,
                bounding_box=_NS(x1=1, y1=2, x2=3, y2=4)),
        ]
        w = ContinuousWatcher(config)
        w.detect_interval = 0.0  # instant cadence for tests

        def fake_wait(sec):
            if len(waits) >= 3:
                w._stop.set()
            waits.append(sec)
            return True
        waits = []
        w._stop.wait = fake_wait

        w._watch_camera(config.cameras[0])

    assert init_calls == ["c1"]  # one connection, then standing by


def test_supervisor_spawns_threads_for_cameras_added_later():
    """A camera added in the Settings UI while running gets a watcher thread
    within seconds — no restart needed."""
    config = _config()

    with patch("modules.continuous.watcher.threading.Thread") as thread_cls:
        w = ContinuousWatcher(config)
        w._watched = {"c1"}

        def fake_wait(sec):
            if thread_cls.call_count >= 1:
                w._stop.set()
            return True
        w._stop.wait = fake_wait

        config.cameras.append(Camera(name="c2", rtsp_url="rtsp://cam/2", enabled=True))
        w._supervise_cameras()

    assert thread_cls.call_args.kwargs["args"][0].name == "c2"
    assert "c2" in w._watched


def test_pending_candidate_confirms_on_fast_interval():
    """While a candidate is pending, the second detector pass runs on the fast
    confirm interval (~0.3s) instead of the 1s hunt cadence — a car that
    crosses the zone in under a second still gets its 2-hit confirmation.
    Once confirmed (or lost), the hunt cadence resumes."""
    import time as real_time

    config = _config()
    clock = {"t": 100.0}

    class FakeTime:
        def __getattr__(self, name):
            return getattr(real_time, name)

        def monotonic(self):
            return clock["t"]

    class ClockCapture(FakeCapture):
        def read(self):
            clock["t"] += 0.1  # one frame per 100ms
            if self.reads >= 30:
                holder["watcher"]._stop.set()
            return super().read()

    detect_times = []

    def fake_detect(frame):
        from types import SimpleNamespace as _NS
        detect_times.append((clock["t"], frame.shape[0]))
        h, w = frame.shape[:2]
        return [_NS(label="car", confidence=0.9,
                    bounding_box=_NS(x1=1, y1=2, x2=3, y2=4))]

    holder = {}
    with patch("modules.continuous.watcher.time", FakeTime()), \
         patch("modules.continuous.watcher.initialize_video",
               return_value=(ClockCapture(), 320, 240, (320, 240))), \
         patch("modules.continuous.watcher.MotionGate", FakeGate), \
         patch("modules.continuous.watcher.VehicleGate") as vehicle_cls, \
         patch("modules.continuous.watcher.process_stream"), \
         patch("modules.continuous.watcher.create_event"), \
         patch("modules.continuous.watcher.update_event"), \
         patch("modules.continuous.watcher.claim_event"):
        vehicle_cls.return_value.detect.side_effect = fake_detect
        vehicle_cls.return_value._failed = False
        watcher = ContinuousWatcher(config)
        holder["watcher"] = watcher
        watcher._watch_camera(config.cameras[0])

    # drop the startup warmup call (720px zero frame) and collapse the
    # same-instant episode-spawn call; what remains is the loop's cadence
    loop_calls = []
    for t, h in detect_times:
        if h != 240:  # warmup runs on a 720px zero frame
            continue
        if not loop_calls or t > loop_calls[-1]:
            loop_calls.append(t)
    deltas = [round(b - a, 2) for a, b in zip(loop_calls, loop_calls[1:])]
    # candidate pass -> confirm pass runs on the FAST interval (~0.3s; 0.4s
    # with the 100ms frame grid), then the 1s hunt cadence resumes
    assert deltas[0] <= 0.5, f"confirm must follow the candidate fast, got {deltas}"
    assert deltas[1] >= 0.9, f"after confirm the hunt cadence must resume, got {deltas}"


def test_motion_crop_confirm_and_coordinate_remap():
    """With a motion bbox from the gate, the detector runs on a CROP and the
    confirmed box is remapped back to full-frame normalized coordinates."""
    config = _config()
    watcher_holder = {}

    class StopCapture(FakeCapture):
        def read(self):
            result = super().read()
            if self.reads >= 4:
                watcher_holder["watcher"]._stop.set()
            return result

    class BboxGate(FakeGate):
        def motion_bbox(self):
            return (40, 20, 120, 70)  # small-view coords (160x90 space)

    crop_shapes = []

    def fake_detect(frame):
        crop_shapes.append(frame.shape[:2])
        from types import SimpleNamespace as _NS
        h, w = frame.shape[:2]
        return [_NS(label="car", confidence=0.9,
                    bounding_box=_NS(x1=w * 0.5, y1=h * 0.25, x2=w * 0.9, y2=h * 0.75))]

    with patch("modules.continuous.watcher.initialize_video",
               return_value=(StopCapture(), 320, 240, (320, 240))), \
         patch("modules.continuous.watcher.MotionGate", BboxGate), \
         patch("modules.continuous.watcher.VehicleGate") as vehicle_cls, \
         patch("modules.continuous.watcher.process_stream") as mock_stream, \
         patch("modules.continuous.watcher.create_event") as mock_create, \
         patch("modules.continuous.watcher.update_event"), \
         patch("modules.continuous.watcher.claim_event"):
        vehicle_cls.return_value.detect.side_effect = fake_detect
        vehicle_cls.return_value._failed = False  # exercise the real confirm path
        watcher = ContinuousWatcher(config)
        watcher.detect_interval = 0.0  # instant cadence for tests
        watcher_holder["watcher"] = watcher
        watcher._watch_camera(config.cameras[0])

    # the detector ran on a cropped frame (narrower than the 320px confirm frame;
    # the warmup call at 1280px and the episode-start full-frame call don't count)
    assert any(h == 240 and w < 320 for h, w in crop_shapes)
    # the confirmed box must be remapped into full-frame normalized coords:
    # crop origin (16, 0) + crop-px box (144, 60, 259.2, 180) -> (0.5, 0.25, 0.86, 0.75)
    message = json.loads(mock_create.call_args.args[3])
    box_text = message["trigger"].split("box ")[1].split(")")[0]
    x1, y1, x2, y2 = [float(v) for v in box_text.replace("(", "").split(", ")]
    assert abs(x1 - 0.5) < 0.02 and abs(y1 - 0.25) < 0.02
    assert abs(x2 - 0.86) < 0.03 and abs(y2 - 0.75) < 0.03
    assert "car 0.90" in message["trigger"]


def test_replay_rate_uses_recorded_source_fps():
    """The replay writer uses the source's nominal fps (the rate the clip was
    recorded at), so playback follows the camera's own clock rather than a
    CPU-starved read loop's wall time (which causes slow motion)."""
    import cv2
    import numpy as np
    from modules.replay.overlay import burn_track_on_clip
    from platebook.logger import setup_logger

    config = type("C", (), {})()
    config.clips_path = tempfile.mkdtemp()
    config.objects = None
    config.motion = None
    config.ui = None
    config.cameras = {}

    clip_path = os.path.join(config.clips_path, "ev-1.mp4")
    writer = cv2.VideoWriter(clip_path, cv2.VideoWriter_fourcc(*"mp4v"), 30, (64, 48))
    for _ in range(10):
        writer.write(np.zeros((48, 64, 3), np.uint8))
    writer.release()

    overlay_track = {1: []}
    burn_track_on_clip(config, "ev-1", overlay_track, (64, 48), clip_path,
                       app_fps=4.0, same_clip=True, frame_offset=0)

    out_dir = os.path.join(config.clips_path, "overlays")
    webm = os.path.join(out_dir, "ev-1.webm")
    if not os.path.exists(webm):
        webm = os.path.join(out_dir, "ev-1.mp4")
    cap = cv2.VideoCapture(webm)
    fps = cap.get(cv2.CAP_PROP_FPS)
    frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()
    # the writer used the measured 4 fps (not the source's 30) → the replay
    # plays 10 frames over ~2.5s ≈ the event's real span
    assert frames == 10, frames
    assert abs(fps - 4.0) < 0.5, fps
    assert frames / fps < 5.0, frames / fps  # close to the 2.5s real span, not 0.3s


def test_same_vehicle_dedup_blocks_new_episode_for_parked_car():
    """A car parked in view (the same box as the last episode) does not chain
    new events; when a detection pass sees the spot empty, a new car starts
    a fresh episode."""
    config = _config()
    watcher_holder = {}

    class StopCapture(FakeCapture):
        def read(self):
            result = super().read()
            if self.reads >= 30:
                watcher_holder["watcher"]._stop.set()
            return result

    from types import SimpleNamespace as _NS
    car = _NS(label="car", confidence=0.9,
              bounding_box=_NS(x1=100, y1=50, x2=200, y2=120))

    # scripted detections: car×2 (episode 1) → car×4 (parked: deduped) →
    # empty×3 (the spot clears) → car×2 (episode 2)
    script = [car, car, car, car, car, car,
              [], [], [],
              car, car]

    calls = []

    def fake_stream(cfg, event_id, camera, camera_name, detected_at, start, mqtt, **kwargs):
        calls.append(event_id)
        if len(calls) >= 2:
            watcher_holder["watcher"]._stop.set()

    with patch("modules.continuous.watcher.initialize_video",
               return_value=(StopCapture(), 320, 240, (320, 240))), \
         patch("modules.continuous.watcher.MotionGate", FakeGate), \
         patch("modules.continuous.watcher.VehicleGate") as vehicle_cls, \
         patch("modules.continuous.watcher.process_stream", side_effect=fake_stream), \
         patch("modules.continuous.watcher.create_event") as mock_create, \
         patch("modules.continuous.watcher.update_event"), \
         patch("modules.continuous.watcher.claim_event"):
        from types import SimpleNamespace as _NS
        vehicle_cls.return_value.detect.side_effect = lambda frame: (
            script.pop(0) if script else [])
        watcher = ContinuousWatcher(config)
        watcher.detect_interval = 0.0  # instant cadence for tests
        watcher_holder["watcher"] = watcher
        watcher._watch_camera(config.cameras[0])

    # one episode for the car's visit; the parked duplicate was deduped;
    # after the spot cleared, the returning car started a second episode
    assert mock_create.call_count == 2
    assert calls[0] != calls[1]  # fresh event ids


def test_hard_stop_finalizes_event_and_blocks_retrigger():
    """The episode end (the Event Window hard stop or the identify path)
    finalizes the event immediately, and the re-trigger block then prevents
    a parked car from spawning a fresh one."""
    config = _config()
    watcher_holder = {}

    class StopCapture(FakeCapture):
        def read(self):
            result = super().read()
            if self.reads >= 9:
                watcher_holder["watcher"]._stop.set()
            return result

    calls = []

    def fake_stream(cfg, event_id, camera, camera_name, detected_at, start, mqtt, **kwargs):
        calls.append(event_id)
        kwargs["stats"]["identified"] = 1
        kwargs["stats"]["plate_found"] = 1

    with patch("modules.continuous.watcher.initialize_video",
               return_value=(StopCapture(), 320, 240, (320, 240))), \
         patch("modules.continuous.watcher.MotionGate", FakeGate), \
         patch("modules.continuous.watcher.VehicleGate") as vehicle_cls, \
         patch("modules.continuous.watcher.process_stream", side_effect=fake_stream), \
         patch("modules.continuous.watcher.create_event") as mock_create, \
         patch("modules.continuous.watcher.update_event") as mock_update, \
         patch("modules.continuous.watcher.claim_event"):
        from types import SimpleNamespace as _NS
        vehicle_cls.return_value.detect.return_value = [
            _NS(label="car", confidence=0.9,
                bounding_box=_NS(x1=1, y1=2, x2=3, y2=4)),
        ]
        watcher = ContinuousWatcher(config)
        watcher.detect_interval = 0.0  # instant cadence for tests
        watcher_holder["watcher"] = watcher
        watcher._watch_camera(config.cameras[0])

        assert mock_create.call_count == 1
        assert len(calls) == 1
        # the event was finalized and the session released at the episode end
        assert watcher.sessions == {}
        assert any(
            call.kwargs.get("event_processing") == 2 for call in mock_update.call_args_list
        )
        # the parked-car re-trigger block is armed for this camera
        assert watcher._retrigger_until["c1"] > 0


def test_finalized_session_does_not_log_or_evaluate_every_frame():
    config = _config()
    watcher_holder = {}

    class StopCapture(FakeCapture):
        def read(self):
            result = super().read()
            if self.reads >= 15:
                watcher_holder["watcher"]._stop.set()
            return result

    def fake_stream(cfg, event_id, camera, camera_name, detected_at, start, mqtt, **kwargs):
        kwargs["stats"]["identified"] = 1
        kwargs["stats"]["plate_found"] = 1

    with patch("modules.continuous.watcher.initialize_video",
               return_value=(StopCapture(), 320, 240, (320, 240))), \
         patch("modules.continuous.watcher.MotionGate", FakeGate), \
         patch("modules.continuous.watcher.VehicleGate") as vehicle_cls, \
         patch("modules.continuous.watcher.process_stream", side_effect=fake_stream) as mock_stream, \
         patch("modules.continuous.watcher.create_event"), \
         patch("modules.continuous.watcher.update_event"), \
         patch("modules.continuous.watcher.claim_event"), \
         patch("modules.continuous.watcher.logger.debug") as mock_debug:
        vehicle_cls.return_value.vehicle_detected.return_value = True
        watcher = ContinuousWatcher(config)
        watcher.detect_interval = 0.0  # instant cadence for tests
        watcher_holder["watcher"] = watcher
        watcher._watch_camera(config.cameras[0])

    messages = [str(call) for call in mock_debug.call_args_list]
    assert not any("event already finished" in message for message in messages)
    # one episode, then the finalized-session fast path for the rest of the frames
    assert mock_stream.call_count == 1


def test_finalized_session_is_replaced_by_a_fresh_event():
    """After the Event Window hard stop finalizes an event, the next
    confirmed trigger creates a NEW event instead of reusing the old id."""
    config = _config()
    watcher_holder = {}

    class StopCapture(FakeCapture):
        def read(self):
            result = super().read()
            if self.reads >= 12:
                watcher_holder["watcher"]._stop.set()
            time.sleep(0.2)  # let the confirm retry cadence (0.5s) elapse
            return result
    calls = []

    def fake_stream(cfg, event_id, camera, camera_name, detected_at, start, mqtt, **kwargs):
        calls.append(event_id)
        kwargs["stats"]["identified"] = 1
        kwargs["stats"]["plate_found"] = 1

    with patch("modules.continuous.watcher.initialize_video",
               return_value=(StopCapture(), 320, 240, (320, 240))), \
         patch("modules.continuous.watcher.MotionGate", FakeGate), \
         patch("modules.continuous.watcher.VehicleGate") as vehicle_cls, \
         patch("modules.continuous.watcher.process_stream", side_effect=fake_stream) as mock_stream, \
         patch("modules.continuous.watcher.create_event") as mock_create, \
         patch("modules.continuous.watcher.update_event"), \
         patch("modules.continuous.watcher.claim_event"):
        from types import SimpleNamespace as _NS
        vehicle_cls.return_value.detect.return_value = [
            _NS(label="car", confidence=0.9,
                bounding_box=_NS(x1=1, y1=2, x2=3, y2=4)),
        ]
        watcher = ContinuousWatcher(config)
        watcher.detect_interval = 0.0  # instant cadence for tests
        watcher_holder["watcher"] = watcher
        watcher.sessions["c1"] = {
            "event_id": "old-event", "started_at": 0.0,
            "finalized": True, "identified": True, "plate_found": 1,
            "replay_track": {}, "car_track": {}, "stats": {},
        }
        watcher._watch_camera(config.cameras[0])

    # the finalized seed was released (no wedge), the first confirmed trigger
    # minted a fresh event, and the re-trigger block stopped the follow-up
    assert mock_create.call_count == 1
    assert mock_stream.call_count == 1
    assert calls and calls[0] != "old-event"
    assert calls[0].startswith("c1-")
    assert watcher.sessions == {}
    assert watcher._retrigger_until["c1"] > 0


def test_watcher_rejects_crop_false_positive_on_full_frame_validation():
    """A marginal crop detection (night reflection/foliage) with no vehicle
    in the same 960px frame the pipeline sees must not create an event."""
    from types import SimpleNamespace as _NS
    config = _config()
    capture = FakeCapture()
    box = _NS(label="car", confidence=0.62,
              bounding_box=_NS(x1=0.85, y1=0.15, x2=0.94, y2=0.32))
    calls = {"detect": 0, "events": []}

    def fake_detect(frame):
        calls["detect"] += 1
        # two crop hits confirm the candidate; validation (3rd call) sees none
        return [box] if calls["detect"] <= 2 else []

    def fake_read():
        capture.reads += 1
        if capture.reads >= 8:
            watcher._stop.set()
        return True, np.zeros((240, 320, 3), dtype=np.uint8)
    capture.read = fake_read

    with patch("modules.continuous.watcher.initialize_video", return_value=(capture, 320, 240, (320, 240))), \
         patch("modules.continuous.watcher.MotionGate", FakeGate), \
         patch("modules.continuous.watcher.VehicleGate") as vehicle_cls, \
         patch("modules.continuous.watcher.process_stream") as process_stream, \
         patch("modules.continuous.watcher.create_event", side_effect=lambda *a, **k: calls["events"].append(a)), \
         patch("modules.continuous.watcher.update_event"), \
         patch("modules.continuous.watcher.claim_event"):
        vehicle_cls.return_value.detect.side_effect = fake_detect
        vehicle_cls.return_value._failed = False
        watcher = ContinuousWatcher(config)
        watcher.detect_interval = 0.0
        watcher._watch_camera(config.cameras[0])

    process_stream.assert_not_called()
    assert calls["events"] == []
    assert calls["detect"] >= 3
