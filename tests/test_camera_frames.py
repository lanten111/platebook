import time

import numpy as np

from modules.camera.frames import CameraFrameProvider


class FakeCapture:
    def __init__(self):
        self.released = False

    def isOpened(self):
        return True

    def read(self):
        return True, np.zeros((240, 320, 3), dtype=np.uint8)

    def release(self):
        self.released = True


def test_camera_frame_provider_caches_jpeg_and_releases_capture():
    capture = FakeCapture()
    config = object()
    camera = type("Camera", (), {"name": "c1", "rtsp_url": "rtsp://cam/1", "video_file_name": None})()
    provider = CameraFrameProvider(config, camera)

    import modules.camera.frames as frames
    original = frames.initialize_video
    frames.initialize_video = lambda cfg, cam: (capture, 320, 240, None)
    try:
        provider.acquire()
        deadline = time.monotonic() + 5
        jpeg = None
        while time.monotonic() < deadline:
            jpeg, width, height = provider.latest()
            if jpeg is not None:
                break
            time.sleep(0.02)
        assert jpeg is not None
        assert jpeg[:2] == b"\xff\xd8"
        assert (width, height) == (320, 240)

        provider.release()
        assert capture.released is True
    finally:
        frames.initialize_video = original


def test_camera_frame_provider_release_after_failed_reader():
    """Releasing a provider whose reader failed before ever producing a frame
    must not raise (previously raised UnboundLocalError on `thread`)."""
    import modules.camera.frames as frames

    original = frames.initialize_video
    frames.initialize_video = lambda cfg, cam: (None, 0, 0, None)
    camera = type("Camera", (), {"name": "c-fail", "rtsp_url": "rtsp://cam/fail", "video_file_name": None})()
    provider = CameraFrameProvider(object(), camera)
    try:
        provider.acquire()
        deadline = time.monotonic() + 2
        while provider._running and time.monotonic() < deadline:
            time.sleep(0.01)
        provider.release()
    finally:
        frames.initialize_video = original
