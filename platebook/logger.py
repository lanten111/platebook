import logging
import logging.handlers
import os
import re
import sys
from collections import deque

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
# HTTP access lines logged by the web framework, e.g.
# 192.168.1.2 - - [date] "GET /events/clip/x HTTP/1.1" 200 -
ACCESS_LOG_RE = re.compile(r'"(?:GET|POST|PUT|DELETE|HEAD|OPTIONS|PATCH) \S+ HTTP/[0-9.]+" \d{3}')
_log_buffer = deque(maxlen=2000)


class BufferHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))

    def emit(self, record):
        try:
            formatted = self.format(record)
            # Don't let the /logs endpoint's own access lines pollute the buffer
            if record.name == "werkzeug" and '"GET /logs' in formatted:
                return
            _log_buffer.append(_ANSI_RE.sub("", formatted))
        except Exception:
            pass


_buffer_handler = BufferHandler()
_log_file_path = None  # set by configure_file_logging (env LOG_FILE_PATH as fallback)


def get_recent_logs(count=300, hide_access=False):
    """Return the last `count` formatted log lines.

    Reads the log FILE when one is configured — that history survives app
    restarts (the Save button restarts the process, which used to wipe the
    in-memory buffer and every line logged before it). Falls back to the
    in-process buffer when no file exists.
    """
    if count <= 0:
        return []
    multiplier = 4 if hide_access else 2
    while True:
        lines = _file_log_lines(count * multiplier)
        if not lines:
            lines = list(_log_buffer)[-count * multiplier:]
        if hide_access:
            lines = [line for line in lines if not ACCESS_LOG_RE.search(line)]
        if not hide_access or len(lines) >= count or multiplier >= 64:
            break
        multiplier *= 2
    return lines[-count:]


def _file_log_lines(count):
    """Tail of the log file (and its rotated backups, oldest first)."""
    log_file = _log_file_path or os.getenv("LOG_FILE_PATH")
    if not log_file or not os.path.exists(log_file):
        return []
    lines = _tail_file(log_file, count)
    rotated = 0
    while len(lines) < count and rotated < 10:
        rotated += 1
        backup = f"{log_file}.{rotated}"
        if not os.path.exists(backup):
            break
        lines = _tail_file(backup, count - len(lines)) + lines
    return [_ANSI_RE.sub("", line) for line in lines]


def _tail_file(path, count):
    """Last `count` lines of a file, read from the end."""
    if count <= 0:
        return []
    window = max(count * 220, 8192)
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - window)
            f.seek(start)
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = text.splitlines()
    # the first line may be cut mid-write when we only read a window
    if start > 0 and lines:
        lines = lines[1:]
    return lines[-count:]


def set_global_level(level_name):
    """Apply a log level to the root logger and every named logger.

    setup_logger() reads LOG_LEVEL at import time, so the configured
    logger_level setting was never applied — this makes it effective at
    runtime (and re-applicable when the setting changes in the UI).
    """
    if not level_name:
        return False
    level = getattr(logging, str(level_name).upper(), None)
    if level is None:
        return False
    logging.getLogger().setLevel(level)
    for name in logging.root.manager.loggerDict:
        logging.getLogger(name).setLevel(level)
    return True


def setup_logger(name: str, level=None):
    logger = logging.getLogger(name)

    if logger.handlers:
        return logger

    if level is None:
        level = os.getenv("LOG_LEVEL", "INFO").upper()

    logger.setLevel(getattr(logging, level, logging.INFO))

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)
    logger.addHandler(_buffer_handler)

    log_file = os.getenv("LOG_FILE_PATH")
    if log_file:
        try:
            os.makedirs(os.path.dirname(log_file) or ".", exist_ok=True)
            file_handler = logging.FileHandler(log_file)
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except OSError:
            pass
    elif _file_handler is not None:
        logger.addHandler(_file_handler)

    root = logging.getLogger()
    if not any(isinstance(h, BufferHandler) for h in root.handlers):
        root.addHandler(_buffer_handler)

    logger.propagate = False
    return logger


_file_handler = None


def configure_file_logging(log_path, max_mb=10, backups=3):
    """Attach one shared rotating file handler to every logger (current and
    future). Called once the config is loaded; the in-memory buffer stays
    for the /logs endpoint and the file keeps history across restarts.

    Returns True when file logging is active.
    """
    global _file_handler, _log_file_path
    if not log_path:
        return False
    try:
        os.makedirs(os.path.dirname(str(log_path)) or ".", exist_ok=True)
        try:
            max_bytes = max(0, int(float(max_mb or 0))) * 1024 * 1024
        except (TypeError, ValueError):
            max_bytes = 10 * 1024 * 1024
        try:
            backup_count = max(0, int(float(backups or 0)))
        except (TypeError, ValueError):
            backup_count = 3
        if max_bytes > 0:
            handler = logging.handlers.RotatingFileHandler(
                str(log_path), maxBytes=max_bytes, backupCount=backup_count,
                encoding="utf-8")
        else:
            handler = logging.FileHandler(str(log_path), encoding="utf-8")
        handler.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    except OSError as e:
        logging.getLogger(__name__).warning(f"Log file {log_path} not usable: {e}")
        return False

    _file_handler = handler
    _log_file_path = str(log_path)
    targets = list(logging.root.manager.loggerDict) + ["root"]
    for name in targets:
        lg = logging.getLogger(name)
        if not any(getattr(h, "baseFilename", None) == getattr(handler, "baseFilename", None)
                   for h in lg.handlers):
            lg.addHandler(handler)
    return True
