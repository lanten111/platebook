"""Cancel flags for long-running pipeline episodes (debug uploads, reruns).

The HTTP handler runs the pipeline synchronously, so a cancel from another
request can only set a flag the pipeline checks between frames — it cannot
interrupt the worker thread directly.
"""
import threading

_lock = threading.Lock()
_flags = {}


def register(event_id):
    """Create and register a fresh cancel flag for an episode."""
    event = threading.Event()
    with _lock:
        _flags[event_id] = event
    return event


def request_cancel(event_id):
    with _lock:
        event = _flags.get(event_id)
    if event:
        event.set()


def cancel_all(prefixes=("test-upload",)):
    """Request cancel on every registered episode whose id matches; returns ids."""
    with _lock:
        ids = [eid for eid in _flags if eid.startswith(tuple(prefixes))]
        for eid in ids:
            _flags[eid].set()
    return ids


def is_requested(event_id):
    with _lock:
        event = _flags.get(event_id)
    return bool(event and event.is_set())


def unregister(event_id):
    with _lock:
        _flags.pop(event_id, None)
