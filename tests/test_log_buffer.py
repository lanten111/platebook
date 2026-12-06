# python
import logging

from platebook.logger import setup_logger, get_recent_logs, set_global_level


def test_setup_logger_captures_records_in_buffer():
    logger = setup_logger("test_buffer_logger_xyz")
    logger.info("hello buffer message")
    assert any("hello buffer message" in line for line in get_recent_logs(50))


def test_buffer_handler_is_shared_between_loggers():
    setup_logger("test_shared_buffer_a")
    setup_logger("test_shared_buffer_b")
    handler_a = logging.getLogger("test_shared_buffer_a").handlers[-1]
    handler_b = logging.getLogger("test_shared_buffer_b").handlers[-1]
    assert handler_a is handler_b


def test_get_recent_logs_respects_count():
    logger = setup_logger("test_buffer_count_logger")
    for i in range(20):
        logger.info(f"count line {i}")
    lines = get_recent_logs(5)
    assert len(lines) == 5
    assert "count line 19" in lines[-1]


def test_get_recent_logs_zero_returns_empty():
    assert get_recent_logs(0) == []


def test_set_global_level_applies_to_named_loggers():
    logger = setup_logger("test_global_level_logger")
    assert set_global_level("DEBUG") is True
    assert logger.level == logging.DEBUG
    assert logging.getLogger().level == logging.DEBUG
    assert set_global_level("WARNING") is True
    assert logger.level == logging.WARNING
    assert set_global_level("nonsense") is False
    assert set_global_level(None) is False


def test_buffer_skips_logs_endpoint_access_lines():
    import logging as _logging

    from platebook.logger import BufferHandler

    handler = BufferHandler()
    record = _logging.LogRecord(
        name="werkzeug", level=_logging.INFO, pathname="x", lineno=1, exc_info=None,
        msg='%s - - [%s] "%s" %s', args=("127.0.0.1", "date", "GET /logs?lines=40 HTTP/1.1", "200"),
    )
    handler.emit(record)
    assert not any("GET /logs?lines=40" in line for line in get_recent_logs(50))

    record_other = _logging.LogRecord(
        name="werkzeug", level=_logging.INFO, pathname="x", lineno=1, exc_info=None,
        msg='%s - - [%s] "%s" %s', args=("127.0.0.1", "date", "GET /plates HTTP/1.1", "200"),
    )
    handler.emit(record_other)
    assert any("GET /plates" in line for line in get_recent_logs(50))
