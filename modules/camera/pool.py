"""Warm capture pool for Frigate mode.

Every Frigate event used to open a fresh RTSP connection (~2.5s) before a
single frame could be read. The pool keeps one live capture open per enabled
camera from startup and hands it to the event instead, so detection starts on
the live edge.

The captures are never read while idle — go2rtc drops frames for consumers
that fall behind, so they stay at the live edge with no CPU cost. When a
camera's capture is already processing an episode, `acquire` returns None and
the caller falls back to opening a fresh connection.
"""
import threading

from platebook.video.helpers import initialize_video


class WarmCapturePool:
    def __init__(self, config):
        self.config = config
        self._entries = {}  # camera name -> {"capture": cap, "in_use": bool}
        self._lock = threading.Lock()

    def start(self):
        for camera in (self.config.cameras or []):
            if not camera.enabled or not camera.rtsp_url:
                continue
            try:
                capture, _, _, _ = initialize_video(self.config, camera)
            except Exception:
                # the resilient per-event path will open one when needed
                continue
            with self._lock:
                self._entries[camera.name] = {"capture": capture, "in_use": False}

    def acquire(self, camera_name):
        """Hand the warm capture to a caller (marks it in use), or None."""
        with self._lock:
            entry = self._entries.get(camera_name)
            if not entry or entry["in_use"]:
                return None
            entry["in_use"] = True
            return entry["capture"]

    def release(self, camera_name, capture):
        """Return a warm capture to the pool once the episode is done.

        A capture that died during processing is re-opened so the pool stays
        warm for the next event.
        """
        with self._lock:
            entry = self._entries.get(camera_name)
        if not entry or entry["capture"] is not capture:
            return
        if capture.isOpened():
            entry["in_use"] = False
            return
        try:
            fresh, _, _, _ = initialize_video(self.config, self._camera(camera_name))
            entry["capture"] = fresh
            entry["in_use"] = False
        except Exception:
            entry["in_use"] = False

    def _camera(self, camera_name):
        for camera in (self.config.cameras or []):
            if camera.name == camera_name:
                return camera
        return None


_pool = None
_pool_lock = threading.Lock()


def init_pool(config):
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = WarmCapturePool(config)
            _pool.start()
    return _pool


def get_pool():
    return _pool
