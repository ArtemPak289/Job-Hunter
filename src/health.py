import sqlite3
import time

from src.config import load_settings


def healthy():
    path = load_settings().resolved_db_path
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
        row = conn.execute("SELECT value FROM state WHERE name='heartbeat'").fetchone()
        return bool(
            row
            and time.time() - float(row[0]) < 180
            and conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        )


if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
