import tempfile
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np

from modules.detection.pipeline import process_stream
from modules.replay.recorder import DedicatedRecorder


def _frame(value, shape=(4, 4, 3)):
    return np.full(shape, value, dtype=np.uint8)


def test_recorder_writes_primes_then_full_rate_live_frames(monkeypatch):
    """The dedicated recorder writes the primed approach frames first, then
    every frame from its own stream at the stream's native fps."""
    live = [_frame(v) for v in (10, 20, 30, 40, 50)]
    cap = Mock()
    cap.isOpened.return_value = True
    cap.get.return_value = 15.0
    cap.read.side_effect = [(True, f) for f in live] + [(False, None)]
    writer = Mock()
    writer.isOpened.return_value = True
    monkeypatch.setattr(cv2, "VideoCapture", lambda url: cap)
    monkeypatch.setattr(cv2, "VideoWriter", lambda path, fourcc, fps, res: writer)

    primes = [_frame(1), _frame(2)]
    rec = DedicatedRecorder("rtsp://cam", "/tmp/clip.mp4", (4, 4), primes, fps_hint=20.0)
    rec.start()
    rec.thread.join(timeout=3)
    rec.stop()

    assert rec.fps == 15.0
    assert rec.frames_written == len(primes) + len(live)
    written = [c.args[0] for c in writer.write.call_args_list]
    assert [int(f.mean()) for f in written] == [1, 2, 10, 20, 30, 40, 50]
    cap.release.assert_called_once()
    writer.release.assert_called_once()


def test_recorder_resizes_to_encode_resolution(monkeypatch):
    cap = Mock()
    cap.isOpened.return_value = True
    cap.get.return_value = 15.0
    cap.read.side_effect = [(True, _frame(7, (8, 8, 3))), (False, None)]
    writer = Mock()
    writer.isOpened.return_value = True
    monkeypatch.setattr(cv2, "VideoCapture", lambda url: cap)
    monkeypatch.setattr(cv2, "VideoWriter", lambda path, fourcc, fps, res: writer)

    rec = DedicatedRecorder("rtsp://cam", "/tmp/clip.mp4", (4, 4), [_frame(3, (8, 8, 3))])
    rec.start()
    rec.thread.join(timeout=3)
    rec.stop()

    written = [c.args[0] for c in writer.write.call_args_list]
    assert all(f.shape == (4, 4, 3) for f in written)
    assert rec.frames_written == 2


def test_recorder_handles_unopenable_stream(monkeypatch):
    cap = Mock()
    cap.isOpened.return_value = False
    writer = Mock()
    monkeypatch.setattr(cv2, "VideoCapture", lambda url: cap)
    monkeypatch.setattr(cv2, "VideoWriter", lambda *a, **kw: writer)

    rec = DedicatedRecorder("rtsp://bad", "/tmp/clip.mp4", (4, 4), [])
    rec.start()
    rec.thread.join(timeout=3)
    rec.stop()
    assert rec.frames_written == 0
    writer.write.assert_not_called()
    cap.release.assert_called_once()


def test_episode_records_inline_when_camera_has_rtsp_url():
    """A live RTSP episode records processed frames inline on the shared
    capture (no background full-rate recorder)."""
    class Cap:
        def __init__(self):
            self.i = 0
        def isOpened(self): return True
        def read(self):
            self.i += 1
            return (True, _frame(5)) if self.i <= 40 else (False, None)
        def get(self, prop): return 15.0
        def set(self, prop, v): pass
        def release(self): pass

    dedicated_cap = Cap()
    writer = Mock()
    writer.isOpened.return_value = True

    config = Mock()
    config.clips_path = tempfile.mkdtemp()
    config.frame_skip = 5
    config.detection_timeout_in_sec = 100
    config.detection_resize_factor = 1.0
    config.fuzzy_match = 0.9
    config.executor = Mock()
    config.alpr = Mock()
    config.alpr.predict.return_value = []
    camera = NS(name="c1", rtsp_url="rtsp://cam", video_file_name="clip.mp4",
                polygons=[], zones=[], first_zone="", last_zone="")
    ev = Mock()
    ev.vehicle_in_detection_zone = 1

    class Ctl:
        def __init__(self): self.n = 0
        def observe(self, f): self.n += 1
        def should_continue(self): return self.n < 40

    with patch("modules.detection.pipeline.cancel.is_requested", return_value=False), \
         patch("modules.detection.pipeline.get_event", return_value=ev), \
         patch("modules.detection.pipeline._load_plate_event_groups"), \
         patch("modules.detection.pipeline.get_plates", return_value=[]), \
         patch("modules.detection.pipeline.process_results", return_value=False), \
         patch("modules.detection.pipeline.update_event"), \
         patch("modules.detection.pipeline.plate_event_groups", {}), \
         patch("modules.detection.pipeline.cv2.VideoCapture", return_value=dedicated_cap), \
         patch("modules.detection.pipeline.cv2.VideoWriter", return_value=writer) as writer_cls:
        process_stream(config, "continuous-c1", camera, "test", Mock(), 0.0, None,
                       capture=Cap(), episode_controller=Ctl(),
                       vehicle_gate=Mock(detect=Mock(return_value=[])),
                       prime_frames=[_frame(1), _frame(2)], finalize_event=False)

    # inline recorder writer fed the primed frames (remaining live frames after
    # the artifact skip are written as they are processed)
    writer_cls.assert_called_once()
    assert writer_cls.call_args.args[2] == 15.0
    assert writer.write.call_count >= 15
    first_two = [c.args[0] for c in writer.write.call_args_list[:2]]
    assert [int(f.mean()) for f in first_two] == [1, 2]
    writer.release.assert_called_once()
