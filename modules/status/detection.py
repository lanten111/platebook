"""Process-wide detection status shared by startup, the API and the UI."""
import threading
from datetime import datetime

_lock = threading.Lock()
_status = {
    "mode": "frigate",
    "running": False,
    "status": "starting",
    "since": None,
}


def set_detection_status(mode, running, status=None):
    with _lock:
        _status["mode"] = mode
        _status["running"] = bool(running)
        _status["status"] = status or ("running" if running else "stopped")
        _status["since"] = datetime.now().isoformat(timespec="seconds")


def get_detection_status():
    with _lock:
        return dict(_status)
