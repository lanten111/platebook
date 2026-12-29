"""Live progress for debug uploads (frames processed vs clip length)."""
import threading

_lock = threading.Lock()
_state = {}  # event_id -> {"frames": int, "total": int}


def register(event_id, total=0):
    with _lock:
        _state[event_id] = {"frames": 0, "total": int(total or 0)}


def unregister(event_id):
    with _lock:
        _state.pop(event_id, None)


def update(event_id, frames):
    with _lock:
        if event_id in _state:
            _state[event_id]["frames"] = int(frames)


def current(prefix="test-upload"):
    """The most recent registered episode matching the prefix, or None."""
    with _lock:
        for eid, st in _state.items():
            if eid.startswith(prefix):
                return {"event_id": eid, **st}
    return None
