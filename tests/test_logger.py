import logging

from platebook import logger as logger_mod
from platebook.logger import (
    configure_file_logging,
    get_recent_logs,
    setup_logger,
)


def _fresh(name):
    lg = logging.getLogger(name)
    for h in list(lg.handlers):
        lg.removeHandler(h)
    lg.setLevel(logging.DEBUG)  # bare loggers inherit root's WARNING otherwise
    lg.propagate = False        # keep pytest's caplog out of the way
    return lg


def _detach_file_handlers():
    for name in list(logging.root.manager.loggerDict) + ["root"]:
        lg = logging.getLogger(name)
        for h in list(lg.handlers):
            if getattr(h, "baseFilename", None):
                lg.removeHandler(h)
                h.close()


def test_configure_file_logging_reaches_existing_and_future_loggers(tmp_path, monkeypatch):
    monkeypatch.setattr(logger_mod, "_log_file_path", None)
    log_file = tmp_path / "app.log"

    existing = _fresh("platebook.test.existing")
    try:
        assert configure_file_logging(str(log_file), max_mb=1, backups=2)
        existing.info("before configure")  # logged after configure attached
        created_after = setup_logger("platebook.test.after")
        created_after.info("after configure")

        lines = get_recent_logs(50)
        assert any("before configure" in line for line in lines)
        assert any("after configure" in line for line in lines)
        # the path global points at the file so the viewer reads it
        assert logger_mod._log_file_path == str(log_file)
    finally:
        _detach_file_handlers()
        monkeypatch.undo()


def test_get_recent_logs_spans_rotated_history(tmp_path, monkeypatch):
    """The viewer must show lines from before an app restart: they live in
    the rotated backup files when the current file is young."""
    log_file = tmp_path / "app.log"
    (tmp_path / "app.log.1").write_text(
        "2026-12-22 01:00:00 [INFO] old: pre-restart line\n")
    log_file.write_text(
        "2026-12-22 02:00:00 [INFO] new: post-restart line\n")
    monkeypatch.setattr(logger_mod, "_log_file_path", str(log_file))
    try:
        lines = get_recent_logs(10)
        assert any("pre-restart line" in line for line in lines)
        assert any("post-restart line" in line for line in lines)
        # chronological order preserved across the restart gap
        assert "pre-restart" in lines[0]
        assert "post-restart" in lines[-1]
    finally:
        monkeypatch.undo()


def test_rotation_renames_file_when_limit_reached(tmp_path, monkeypatch):
    log_file = tmp_path / "app.log"
    monkeypatch.setattr(logger_mod, "_log_file_path", None)
    try:
        assert configure_file_logging(str(log_file), max_mb=1, backups=2)
        lg = setup_logger("platebook.test.rotate")  # the production logger path
        big = "x" * 30000
        for i in range(40):  # ~1.2MB total — past the 1MB limit
            lg.info(f"{big} {i}")
        assert log_file.exists()
        # the limit forced at least one rotation
        assert (tmp_path / "app.log.1").exists()
    finally:
        _detach_file_handlers()
        monkeypatch.undo()


def test_no_log_path_configured_falls_back_to_buffer():
    lines = get_recent_logs(5, hide_access=True)
    assert isinstance(lines, list)  # buffer fallback keeps the endpoint alive
