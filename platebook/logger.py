import logging
import os
import re
import sys
from collections import deque

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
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


def get_recent_logs(count=300):
    """Return the last `count` formatted log lines captured in-process."""
    if count <= 0:
        return []
    return list(_log_buffer)[-count:]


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

    root = logging.getLogger()
    if not any(isinstance(h, BufferHandler) for h in root.handlers):
        root.addHandler(_buffer_handler)

    logger.propagate = False
    return logger
