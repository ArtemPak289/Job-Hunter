"""Read-only process heartbeat and database check for Docker and local use."""

import sqlite3
import time
from contextlib import closing

from src.config import load_settings


def healthy() -> bool:
    path = load_settings().resolved_db_path
    try:
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)
        ) as conn:
            row = conn.execute(
                "SELECT value FROM state WHERE name='heartbeat'"
            ).fetchone()
            return bool(
                row
                and 0 <= time.time() - float(row[0]) < 180
                and conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            )
    except (sqlite3.Error, ValueError, TypeError):
        return False


if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
