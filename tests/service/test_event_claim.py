# python
from unittest.mock import Mock, patch

from modules.services.event_service import claim_event


def test_claim_event_uses_atomic_conditional_update():
    config = Mock()
    config.events_table_name = "events"

    with patch("modules.services.event_service.update_table_conditional", return_value=1) as mock_update:
        assert claim_event(config, "e1") is True

    mock_update.assert_called_once_with(
        config,
        set_clause="event_processing = 1",
        where="event_id = ? AND event_processing = 0",
        params=["e1"],
        table="events",
    )


def test_claim_event_returns_false_when_already_claimed():
    config = Mock()
    config.events_table_name = "events"

    with patch("modules.services.event_service.update_table_conditional", return_value=0):
        assert claim_event(config, "e1") is False


def test_update_table_conditional_returns_rowcount(tmp_path):
    import sqlite3
    from platebook.queries.queries import update_table_conditional

    config = Mock()
    config.db_path = str(tmp_path / "test.db")
    conn = sqlite3.connect(config.db_path)
    conn.execute("CREATE TABLE events (event_id TEXT, event_processing INTEGER)")
    conn.executemany(
        "INSERT INTO events VALUES (?, ?)",
        [("e1", 0), ("e2", 1)],
    )
    conn.commit()
    conn.close()

    n = update_table_conditional(
        config,
        set_clause="event_processing = 1",
        where="event_id = ? AND event_processing = 0",
        params=["e1"],
        table="events",
    )
    assert n == 1
    # second claim finds nothing
    assert update_table_conditional(
        config,
        set_clause="event_processing = 1",
        where="event_id = ? AND event_processing = 0",
        params=["e1"],
        table="events",
    ) == 0
