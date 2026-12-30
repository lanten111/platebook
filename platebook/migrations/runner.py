"""Versioned SQLite migrations, applied once on startup.

Migration files live in this directory as ``<version>_<name>.sql`` (e.g.
``001_events_direction.sql``). They run in filename order, each inside a
transaction, and the version is recorded in ``schema_migrations`` so a
migration never runs twice. Re-running the runner on every startup is safe.
"""
import os
import re
import sqlite3
from datetime import datetime

from platebook.logger import setup_logger

logger = setup_logger(__name__)

MIGRATIONS_DIR = os.path.dirname(os.path.abspath(__file__))
_FILENAME_RE = re.compile(r"^(\d+)_[a-z0-9_]+\.sql$")


def _connect(config):
    db_path = getattr(config, "db_path", None)
    if not db_path:
        raise ValueError("config.db_path is not set")
    return sqlite3.connect(db_path)


def migration_files(directory=MIGRATIONS_DIR):
    """Return ``[(version, path), ...]`` in ascending version order."""
    found = []
    for name in os.listdir(directory):
        match = _FILENAME_RE.match(name)
        if match:
            found.append((match.group(1), os.path.join(directory, name)))
    return sorted(found, key=lambda item: item[0])


def _statements(sql):
    """Strip ``--`` comments and split into individual SQL statements."""
    lines = [line for line in sql.splitlines() if not line.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def applied_versions(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    conn.commit()
    return {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}


def run_migrations(config, directory=MIGRATIONS_DIR):
    """Apply any pending migrations to ``config.db_path``."""
    conn = _connect(config)
    try:
        applied = applied_versions(conn)
        pending = [(v, p) for v, p in migration_files(directory) if v not in applied]
        for version, path in pending:
            with open(path, "r") as f:
                statements = _statements(f.read())
            logger.info(f"Applying migration {version}: {os.path.basename(path)}")
            try:
                conn.execute("BEGIN")
                for statement in statements:
                    conn.execute(statement)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, datetime.now().isoformat(timespec="seconds")),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return [v for v, _ in pending]
    finally:
        conn.close()
