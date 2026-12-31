"""Small bounded timing collector (diagnostic averages only)."""
from collections import defaultdict, deque

_MAX_SAMPLES = 200
_timings = defaultdict(lambda: deque(maxlen=_MAX_SAMPLES))


def append_timings(name: str, duration: float):
    _timings[name].append(duration)


def print_averages(event_id: str = ""):
    if not _timings:
        return
    prefix = f"[{event_id}] " if event_id else ""
    print(f"{prefix}--- Timing averages ---")
    for name, durations in sorted(_timings.items()):
        if durations:
            avg = sum(durations) / len(durations)
            count = len(durations)
            print(f"{prefix}{name}: avg={avg:.4f}s over {count} calls")
    print(f"{prefix}-----------------------")
