"""Shared JPEG frame provider for the polygon editor.

Only one RTSP connection is opened per camera while someone is viewing the
preview. Frames are cached for all viewers and the provider stops when the
last viewer disconnects.
"""

import threading
import time

import cv2

from platebook.logger import setup_logger
from platebook.video.helpers import initialize_video

logger = setup_logger(__name__)

MAX_PREVIEW_WIDTH = 960
PREVIEW_FPS = 5


class CameraFrameProvider:
    _providers = {}
    _registry_lock = threading.Lock()

    @classmethod
    def get(cls, config, camera):
        key = (camera.name, camera.rtsp_url, camera.video_file_name)
        with cls._registry_lock:
            current_keys = {
                (c.name, c.rtsp_url, c.video_file_name)
                for c in (getattr(config, "cameras", None) or [])
            }
            for stale_key in list(cls._providers):
                if stale_key not in current_keys:
                    stale = cls._providers[stale_key]
                    if stale.is_idle():
                        cls._providers.pop(stale_key, None)
            provider = cls._providers.get(key)
            if provider is None:
                provider = cls(config, camera)
                cls._providers[key] = provider
            return provider

    def __init__(self, config, camera):
        self.config = config
        self.camera = camera
        self._lock = threading.Lock()
        self._jpeg = None
        self._width = 0
        self._height = 0
        self._viewers = 0
        self._running = False
        self._stop = threading.Event()
        self._thread = None
        self._generation = 0

    def is_idle(self):
        with self._lock:
            return self._viewers == 0 and not self._running

    def acquire(self):
        with self._lock:
            self._viewers += 1
            if not self._running:
                self._running = True
                self._generation += 1
                generation = self._generation
                stop_event = threading.Event()
                self._stop = stop_event
                self._thread = threading.Thread(
                    target=self._reader_loop, args=(stop_event, generation),
                    daemon=True, name=f"preview-{self.camera.name}",
                )
                self._thread.start()

    def release(self):
        thread = None
        with self._lock:
            self._viewers = max(0, self._viewers - 1)
            if self._viewers == 0 and self._running:
                self._running = False
                self._stop.set()
                thread = self._thread
                self._thread = None
        if thread is not None:
            thread.join(timeout=2)

    def latest(self):
        with self._lock:
            return self._jpeg, self._width, self._height

    def _reader_loop(self, stop_event, generation):
        capture = None
        try:
            capture, source_w, source_h, _ = initialize_video(self.config, self.camera)
            if capture is None or not capture.isOpened():
                logger.warning(f"Preview for {self.camera.name} could not open the stream")
                return
            with self._lock:
                self._width, self._height = source_w, source_h
            interval = 1.0 / max(1, PREVIEW_FPS)
            while not stop_event.is_set():
                ret, frame = capture.read()
                if not ret or frame is None:
                    time.sleep(0.5)
                    continue
                height, width = frame.shape[:2]
                if width > MAX_PREVIEW_WIDTH:
                    scale = MAX_PREVIEW_WIDTH / float(width)
                    frame = cv2.resize(
                        frame, (MAX_PREVIEW_WIDTH, int(height * scale)),
                        interpolation=cv2.INTER_AREA,
                    )
                ok, encoded = cv2.imencode(
                    ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70]
                )
                if ok:
                    with self._lock:
                        self._jpeg = encoded.tobytes()
                time.sleep(interval)
        except Exception as e:
            logger.warning(f"Preview for {self.camera.name} failed: {e}")
        finally:
            if capture is not None:
                try:
                    capture.release()
                except Exception:
                    pass
            with self._lock:
                if self._generation == generation and self._viewers == 0:
                    self._running = False
