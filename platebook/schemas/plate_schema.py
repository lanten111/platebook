import sqlite3


def _connect(config):
    db_path = getattr(config, "db_path", None)
    if not db_path:
        raise ValueError("config.db_path is not set")
    conn = sqlite3.connect(db_path)
    return conn


def setup_events_db(config):
    sql = """
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT UNIQUE,
        vehicle_in_detection_zone INTEGER DEFAULT 0,
        message TEXT,
        camera_name TEXT,
        finished_at TEXT,
        event_processing INTEGER DEFAULT 0,
        zone TEXT,
        plate_found INTEGER DEFAULT 0,
        created_at TEXT,
        updated_at TEXT
    )
    """
    conn = _connect(config)
    try:
        conn.execute(sql)
        conn.commit()
    finally:
        conn.close()


def setup_plate_events_db(config):
    sql = """
    CREATE TABLE IF NOT EXISTS plate_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plate_event_id TEXT UNIQUE,
        event_id TEXT,
        plate_id TEXT,
        detected_plate TEXT,
        fuzzy_score REAL,
        confidence TEXT,
        direction TEXT,
        identified INTEGER DEFAULT 0,
        mqtt_message_sent INTEGER DEFAULT 0,
        detected_at TEXT,
        identified_at TEXT,
        created_at TEXT,
        updated_at TEXT
    )
    """
    conn = _connect(config)
    try:
        conn.execute(sql)
        conn.commit()
    finally:
        conn.close()


def setup_plates_db(config):
    sql = """
    CREATE TABLE IF NOT EXISTS plates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plate_id TEXT UNIQUE,
        vehicle_brand TEXT,
        vehicle_model TEXT,
        vehicle_owner TEXT,
        number TEXT,
        enabled INTEGER DEFAULT 1,
        access_level TEXT,
        is_guest INTEGER DEFAULT 0,
        expires_at TEXT,
        last_seen_at TEXT,
        created_at TEXT,
        updated_at TEXT
    )
    """
    conn = _connect(config)
    try:
        conn.execute(sql)
        # Migrate databases created before guest plates existed.
        existing = {row[1] for row in conn.execute("PRAGMA table_info(plates)").fetchall()}
        if "is_guest" not in existing:
            conn.execute("ALTER TABLE plates ADD COLUMN is_guest INTEGER DEFAULT 0")
        if "expires_at" not in existing:
            conn.execute("ALTER TABLE plates ADD COLUMN expires_at TEXT")
        conn.commit()
    finally:
        conn.close()
