import tempfile
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np

from modules.detection.pipeline import process_stream


def _frame(value, shape=(4, 4, 3)):
    return np.full(shape, value, dtype=np.uint8)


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
