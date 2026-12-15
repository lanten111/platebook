import sqlite3

from modules.configuration.settings import Config, apply_config_updates, config_to_dict
from modules.services.plates_service import (
    create_plate,
    expire_guest_plates,
    get_plates,
    update_plate,
)
from platebook.schemas.plate_schema import setup_plates_db


def _config(tmp_path, **overrides):
    cfg = Config(
        db_path=str(tmp_path / "test.db"),
        plates_table_name="plates",
        guest_plate_expiry_hours=24,
        guest_plate_expiry_action="disable",
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def test_setup_plates_db_migrates_old_schema_without_guest_columns(tmp_path):
    cfg = _config(tmp_path)
    db_path = cfg.db_path
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE plates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            plate_id TEXT UNIQUE,
            vehicle_brand TEXT,
            vehicle_model TEXT,
            vehicle_owner TEXT,
            number TEXT,
            enabled INTEGER DEFAULT 1,
            access_level TEXT,
            last_seen_at TEXT,
            created_at TEXT,
            updated_at TEXT
        )
        """
    )
    conn.commit()
    conn.close()

    setup_plates_db(cfg)

    conn = sqlite3.connect(db_path)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(plates)").fetchall()}
    conn.close()
    assert "is_guest" in columns
    assert "expires_at" in columns


def test_guest_plate_expires_and_is_disabled(tmp_path):
    cfg = _config(tmp_path)
    setup_plates_db(cfg)

    create_plate(cfg, "Toyota", "Camry", "Guest", "GUEST1", is_guest=1, guest_expiry_hours=1)
    create_plate(cfg, "Honda", "Civic", "Owner", "REG1")
    guest = get_plates(cfg)[0] if get_plates(cfg)[0]["number"] == "GUEST1" else get_plates(cfg)[1]
    assert guest["is_guest"] == 1
    assert guest["expires_at"]
    assert get_plates(cfg)[0]["is_guest"] + get_plates(cfg)[1]["is_guest"] == 1

    # Force expiry into the past, then run the expiry sweep.
    update_plate(cfg, guest["plate_id"], expires_at="2020-01-01 00:00:00.000000")
    expired = expire_guest_plates(cfg)
    assert expired == [guest["plate_id"]]
    refreshed = get_plates(cfg, guest["plate_id"])
    assert refreshed["enabled"] == 0
    # Regular plate untouched.
    regular = [p for p in get_plates(cfg) if p["number"] == "REG1"][0]
    assert regular["enabled"] == 1


def test_guest_plate_expires_and_is_deleted(tmp_path):
    cfg = _config(tmp_path, guest_plate_expiry_action="delete")
    setup_plates_db(cfg)

    create_plate(cfg, "Toyota", "Camry", "Guest", "GUEST2", is_guest=1)
    guest = [p for p in get_plates(cfg) if p["number"] == "GUEST2"][0]
    update_plate(cfg, guest["plate_id"], expires_at="2020-01-01 00:00:00.000000")

    assert expire_guest_plates(cfg) == [guest["plate_id"]]
    assert get_plates(cfg) == []


def test_guest_expiry_config_defaults_and_round_trip(tmp_path):
    cfg = Config()
    assert cfg.guest_plate_expiry_hours == 24
    assert cfg.guest_plate_expiry_action == "disable"

    data = config_to_dict(cfg)["plate_recogniser"]
    assert data["guest_plate_expiry_hours"] == 24
    assert data["guest_plate_expiry_action"] == "disable"

    apply_config_updates(cfg, {
        "plate_recogniser": {
            "guest_plate_expiry_hours": 12,
            "guest_plate_expiry_action": "delete",
        }
    })
    assert cfg.guest_plate_expiry_hours == 12
    assert cfg.guest_plate_expiry_action == "delete"

    # Invalid values fall back to safe defaults.
    apply_config_updates(cfg, {
        "plate_recogniser": {
            "guest_plate_expiry_hours": -5,
            "guest_plate_expiry_action": "bogus",
        }
    })
    assert cfg.guest_plate_expiry_hours == 24
    assert cfg.guest_plate_expiry_action == "disable"



