import sqlite3


def _connect(config):
    db_path = getattr(config, "db_path", None)
    if not db_path:
        raise ValueError("config.db_path is not set")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def insert_into_table(config, columns=None, values=None, table=None):
    if not columns or not table:
        return
    cols = ", ".join(columns.split(",")) if isinstance(columns, str) else ", ".join(columns)
    placeholders = ", ".join("?" for _ in values) if values else ""
    sql = f"INSERT INTO {table} ({cols}) VALUES ({placeholders})"
    conn = _connect(config)
    try:
        conn.execute(sql, values or [])
        conn.commit()
    finally:
        conn.close()


class Record(dict):
    """Dict with attribute-style access (row["col"] and row.col both work)."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)


def select_from_table(config, where=None, table=None, return_list=False):
    if not table:
        return [] if return_list else None
    sql = f"SELECT * FROM {table}"
    if where:
        sql += f" WHERE {where}"
    conn = _connect(config)
    try:
        cur = conn.execute(sql)
        rows = cur.fetchall()
    finally:
        conn.close()
    if return_list:
        return [Record(r) for r in rows] if rows else []
    return Record(rows[0]) if rows else None


def select_from_table_dict(config, where=None, table=None, return_list=False):
    if not table:
        return [] if return_list else None
    sql = f"SELECT * FROM {table}"
    if where:
        sql += f" WHERE {where}"
    conn = _connect(config)
    try:
        cur = conn.execute(sql)
        rows = cur.fetchall()
    finally:
        conn.close()
    if not rows:
        return [] if return_list else None
    result = [dict(r) for r in rows]
    if return_list:
        return result
    return result[0]


def update_table(config, set_clause=None, where=None, params=None, table=None):
    if not set_clause or not table:
        return
    sql = f"UPDATE {table} SET {set_clause}"
    if where:
        sql += f" WHERE {where}"
    conn = _connect(config)
    try:
        conn.execute(sql, params or [])
        conn.commit()
    finally:
        conn.close()


def update_table_conditional(config, set_clause=None, where=None, params=None, table=None):
    """Atomic conditional UPDATE. Returns the number of rows changed.

    Used to claim events for processing: only one caller can flip 0 → 1.
    """
    if not set_clause or not table:
        return 0
    sql = f"UPDATE {table} SET {set_clause}"
    if where:
        sql += f" WHERE {where}"
    conn = _connect(config)
    try:
        cur = conn.execute(sql, params or [])
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def delete_from_table(config, where=None, params=None, table=None):
    if not where or not table:
        return
    sql = f"DELETE FROM {table} WHERE {where}"
    conn = _connect(config)
    try:
        conn.execute(sql, params or [])
        conn.commit()
    finally:
        conn.close()
