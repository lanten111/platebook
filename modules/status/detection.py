"""Process-wide detection status shared by startup, the API and the UI."""
import threading
from datetime import datetime

_lock = threading.Lock()
_status = {
    "mode": "continuous",
    "running": False,
    "status": "starting",
    "since": None,
    "error": None,
    "error_at": None,
}


def set_detection_status(mode, running, status=None):
    with _lock:
        _status["mode"] = mode
        _status["running"] = bool(running)
        _status["status"] = status or ("running" if running else "stopped")
        _status["since"] = datetime.now().isoformat(timespec="seconds")


def set_detection_error(message):
    """Record the last continuous-mode stream error for the status bar."""
    with _lock:
        _status["error"] = message
        _status["error_at"] = datetime.now().isoformat(timespec="seconds")


def clear_detection_error():
    with _lock:
        _status["error"] = None
        _status["error_at"] = None


def get_detection_status():
    with _lock:
        return dict(_status)
