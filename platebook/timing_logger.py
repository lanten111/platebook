import time
from collections import defaultdict

_timings = defaultdict(list)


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
