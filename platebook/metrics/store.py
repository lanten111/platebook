"""SQLite store for per-event benchmark metrics.

Kept in a separate `metrics.db` so benchmark rows never bloat or migrate the
operational events database. The file lives in config_dir, which is persisted
by the Docker volume. Each row also snapshots the models and settings that
produced the numbers, so runs remain comparable over time.
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta

from platebook.logger import setup_logger

logger = setup_logger(__name__)

DB_NAME = "metrics.db"
PAGE_SIZE = 20


def _db_path(config):
    config_dir = getattr(config, "config_dir", None) or "config"
    return os.path.join(config_dir, DB_NAME)


def init_metrics_db(config):
    """Create the metrics table. No migration: this DB is not released yet."""
    try:
        os.makedirs(os.path.dirname(_db_path(config)) or ".", exist_ok=True)
        with sqlite3.connect(_db_path(config)) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS event_metrics (
                    event_id TEXT PRIMARY KEY,
                    detected_at TEXT NOT NULL,
                    event_type TEXT,
                    mode TEXT,
                    camera TEXT,
                    status TEXT,
                    headroom REAL,
                    plate_detector_model TEXT,
                    ocr_model TEXT,
                    vehicle_model TEXT,
                    settings TEXT,
                    details TEXT NOT NULL
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_event_metrics_detected_at "
                "ON event_metrics(detected_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_event_metrics_event_type "
                "ON event_metrics(event_type, detected_at)"
            )
    except Exception as exc:
        logger.warning(f"Could not initialise metrics DB: {exc}")


def save_event_metrics(config, event_id, mode, camera, detected_at, timings, assessment,
                       event_type="frigate", models=None, settings=None, extra=None):
    """Persist one event's benchmark. Never raises into the detection path."""
    if detected_at is None:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
    elif isinstance(detected_at, datetime):
        stamp = detected_at.strftime("%Y-%m-%d %H:%M:%S.%f")
    else:
        stamp = str(detected_at)
    models = models or {}
    settings = settings or {}
    try:
        with sqlite3.connect(_db_path(config)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO event_metrics "
                "(event_id, detected_at, event_type, mode, camera, status, headroom, "
                "plate_detector_model, ocr_model, vehicle_model, settings, details) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event_id,
                    stamp,
                    event_type,
                    mode,
                    camera,
                    assessment.get("status"),
                    timings.get("headroom"),
                    models.get("plate_detector_model"),
                    models.get("ocr_model"),
                    models.get("vehicle_model"),
                    json.dumps(settings) if settings else None,
                    json.dumps({"timings": timings, "assessment": assessment, "extra": extra or {}}),
                ),
            )
    except Exception as exc:
        logger.warning(f"Could not save metrics for {event_id}: {exc}")


def get_metrics_for_events(config, event_ids):
    """Return {event_id: {'timings':..., 'assessment':..., ...}} for given ids."""
    event_ids = [eid for eid in (event_ids or []) if eid]
    if not event_ids:
        return {}
    try:
        placeholders = ",".join("?" for _ in event_ids)
        with sqlite3.connect(_db_path(config)) as conn:
            rows = conn.execute(
                f"SELECT event_id, detected_at, event_type, mode, camera, plate_detector_model, "
                f"ocr_model, vehicle_model, settings, details FROM event_metrics "
                f"WHERE event_id IN ({placeholders})",
                event_ids,
            ).fetchall()
        result = {}
        for (event_id, detected_at, event_type, mode, camera, detector, ocr, vehicle, settings, details) in rows:
            try:
                payload = json.loads(details)
            except (TypeError, ValueError):
                continue
            payload["detected_at"] = detected_at
            payload["event_type"] = event_type
            payload["mode"] = mode
            payload["camera"] = camera
            payload["models"] = {
                "plate_detector_model": detector,
                "ocr_model": ocr,
                "vehicle_model": vehicle,
            }
            try:
                payload["settings"] = json.loads(settings) if settings else {}
            except (TypeError, ValueError):
                payload["settings"] = {}
            result[event_id] = payload
        return result
    except Exception as exc:
        logger.warning(f"Could not read event metrics: {exc}")
        return {}


def list_metrics(config, event_type=None, limit=PAGE_SIZE, offset=0):
    """Paginated summary rows, newest first, for the debug-run list."""
    try:
        where = "WHERE event_type = ?" if event_type else ""
        params = [event_type] if event_type else []
        query = (
            "SELECT event_id, detected_at, event_type, camera, status, headroom, "
            "ocr_model, plate_detector_model, settings FROM event_metrics "
            f"{where} ORDER BY detected_at DESC LIMIT ? OFFSET ?"
        )
        with sqlite3.connect(_db_path(config)) as conn:
            rows = conn.execute(query, params + [limit, offset]).fetchall()
        out = []
        for row in rows:
            try:
                settings = json.loads(row[8]) if row[8] else {}
            except (TypeError, ValueError):
                settings = {}
            out.append({
                "event_id": row[0], "detected_at": row[1], "event_type": row[2],
                "camera": row[3], "status": row[4], "headroom": row[5],
                "ocr_model": row[6], "plate_detector_model": row[7],
                "settings": {"debug_mode": settings.get("debug_mode")} if settings else {},
            })
        return out
    except Exception as exc:
        logger.warning(f"Could not list event metrics: {exc}")
        return []


def count_metrics(config, event_type=None):
    try:
        with sqlite3.connect(_db_path(config)) as conn:
            if event_type:
                row = conn.execute(
                    "SELECT COUNT(*) FROM event_metrics WHERE event_type = ?", (event_type,)
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) FROM event_metrics").fetchone()
        return row[0] if row else 0
    except Exception as exc:
        logger.warning(f"Could not count event metrics: {exc}")
        return 0


def prune_metrics(config, days, keep_event_ids=None):
    """Drop rows older than `days` (same retention as media).

    ``keep_event_ids`` are additionally retained regardless of age (the
    newest-events retention floor).
    """
    try:
        days = int(float(days))
    except (TypeError, ValueError):
        return
    if days <= 0:
        return
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S.%f")
    keep = [str(eid) for eid in (keep_event_ids or []) if eid]
    try:
        with sqlite3.connect(_db_path(config)) as conn:
            if keep:
                placeholders = ",".join("?" for _ in keep)
                conn.execute(
                    f"DELETE FROM event_metrics WHERE detected_at < ? "
                    f"AND event_id NOT IN ({placeholders})",
                    [cutoff] + keep,
                )
            else:
                conn.execute("DELETE FROM event_metrics WHERE detected_at < ?", (cutoff,))
    except Exception as exc:
        logger.warning(f"Could not prune metrics: {exc}")


def delete_event_metrics(config, event_id):
    """Remove one event's benchmark row."""
    try:
        with sqlite3.connect(_db_path(config)) as conn:
            conn.execute("DELETE FROM event_metrics WHERE event_id = ?", (event_id,))
    except Exception as exc:
        logger.warning(f"Could not delete metrics for {event_id}: {exc}")
