"""Lightweight process RSS logging (Linux /proc, no extra dependencies)."""
import threading

from platebook.logger import setup_logger

logger = setup_logger(__name__)


def current_rss_mb():
    """Resident set size in MB, or None when /proc is unavailable."""
    try:
        with open("/proc/self/status", "r") as status:
            for line in status:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def start_memory_monitor(interval_sec: int = 60):
    """Log RSS periodically from a daemon thread; returns its stop event."""
    stop = threading.Event()

    def _loop():
        while not stop.wait(interval_sec):
            rss_mb = current_rss_mb()
            if rss_mb is not None:
                # debug level: periodic RSS lines clutter the INFO log
                logger.debug("Process RSS: %.0f MB", rss_mb)

    threading.Thread(target=_loop, daemon=True, name="memory-monitor").start()
    return stop
