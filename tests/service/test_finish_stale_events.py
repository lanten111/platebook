from datetime import datetime, timedelta

from modules.services.event_service import finish_stale_events
from platebook.queries.queries import select_from_table
from platebook.schemas.plate_schema import setup_events_db


def test_finish_stale_events_closes_only_old_processing_rows(tmp_path):
    config = type("C", (), {
        "db_path": str(tmp_path / "test.db"),
        "events_table_name": "events",
        "detection_timeout_in_sec": 120,
        "continuous_event_window_sec": 30,
    })()
    setup_events_db(config)
    old = datetime.now() - timedelta(seconds=600)
    recent = datetime.now()
    for event_id, created, processing in [
        ("old-stuck", old, 1),
        ("recent-active", recent, 1),
        ("old-done", old, 2),
    ]:
        from platebook.queries.queries import insert_into_table
        insert_into_table(
            config,
            columns="event_id, event_processing, created_at, updated_at",
            values=[event_id, processing, created, created],
            table="events",
        )

    changed = finish_stale_events(config, older_than_sec=60)

    assert changed == 1
    rows = {row["event_id"]: row for row in select_from_table(
        config, table="events", return_list=True,
    )}
    assert rows["old-stuck"]["event_processing"] == 2
    assert rows["old-stuck"]["finished_at"] is not None
    assert rows["recent-active"]["event_processing"] == 1
    assert rows["old-done"]["event_processing"] == 2
