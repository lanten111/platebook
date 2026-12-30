import sqlite3
from types import SimpleNamespace

import pytest

from modules.services.event_service import get_event, update_event
from platebook.migrations.runner import applied_versions, migration_files, run_migrations
from platebook.schemas.plate_schema import setup_events_db, setup_plate_events_db


def _columns(db_path, table):
    conn = sqlite3.connect(db_path)
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    finally:
        conn.close()


def test_migration_files_are_ordered():
    files = migration_files()
    assert files
    assert [v for v, _ in files] == sorted(v for v, _ in files)
    assert all(v.isdigit() for v, _ in files)


def test_migration_applies_to_fresh_db_and_is_idempotent(tmp_path):
    db_path = str(tmp_path / "fresh.db")
    cfg = SimpleNamespace(db_path=db_path, events_table_name="events",
                          plate_events_table_name="plate_events")
    setup_events_db(cfg)
    setup_plate_events_db(cfg)
    assert "direction" not in _columns(db_path, "events")

    assert run_migrations(cfg) == ["001", "002"]
    assert "direction" in _columns(db_path, "events")

    # Re-running on every startup is a no-op.
    assert run_migrations(cfg) == []
    conn = sqlite3.connect(db_path)
    try:
        assert applied_versions(conn) == {"001", "002"}
    finally:
        conn.close()


def test_migration_applies_to_legacy_db_without_backfill(tmp_path):
    db_path = str(tmp_path / "legacy.db")
    cfg = SimpleNamespace(db_path=db_path, events_table_name="events",
                          plate_events_table_name="plate_events")
    conn = sqlite3.connect(db_path)
    conn.execute("""CREATE TABLE events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE,
        vehicle_in_detection_zone INTEGER DEFAULT 0, message TEXT,
        camera_name TEXT, finished_at TEXT, event_processing INTEGER DEFAULT 0,
        zone TEXT, plate_found INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT
    )""")
    conn.execute(
        "INSERT INTO events (event_id, camera_name, created_at, updated_at) VALUES (?,?,?,?)",
        ("old-event", "outside_gate", "2026-12-29 10:00:00", "2026-12-29 10:00:00"),
    )
    conn.commit()
    conn.close()
    setup_plate_events_db(cfg)

    assert run_migrations(cfg) == ["001", "002"]
    assert "direction" in _columns(db_path, "events")
    assert get_event(cfg, "old-event")["direction"] is None


def test_update_event_persists_direction(tmp_path):
    db_path = str(tmp_path / "events.db")
    cfg = SimpleNamespace(db_path=db_path, events_table_name="events",
                          plate_events_table_name="plate_events")
    setup_events_db(cfg)
    setup_plate_events_db(cfg)
    run_migrations(cfg)

    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO events (event_id, created_at, updated_at) VALUES (?,?,?)",
        ("new-event", "2026-12-30 11:00:00", "2026-12-30 11:00:00"),
    )
    conn.commit()
    conn.close()

    update_event(cfg, "new-event", direction="entering")
    assert get_event(cfg, "new-event")["direction"] == "entering"
    update_event(cfg, "new-event", direction="exiting")
    assert get_event(cfg, "new-event")["direction"] == "exiting"


def test_failed_migration_rolls_back(tmp_path):
    db_path = str(tmp_path / "fail.db")
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "001_bad.sql").write_text(
        "ALTER TABLE events ADD COLUMN x TEXT;\nALTER TABLE nonexistent ADD COLUMN y TEXT;"
    )
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE events (event_id TEXT UNIQUE)")
    conn.commit()
    conn.close()

    cfg = SimpleNamespace(db_path=db_path)
    with pytest.raises(sqlite3.OperationalError):
        run_migrations(cfg, directory=str(migrations))
    assert "x" not in _columns(db_path, "events")
    conn = sqlite3.connect(db_path)
    try:
        assert applied_versions(conn) == set()
    finally:
        conn.close()
