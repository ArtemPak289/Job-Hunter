import sqlite3
from pathlib import Path

import pytest

from scripts.board import export
from src.db import Database


async def test_private_snapshot(tmp_path: Path) -> None:
    source = tmp_path / "live#1.db"
    output = tmp_path / "vacancies.html"
    async with Database(source) as db:
        await db.conn.executemany(
            """INSERT INTO vacancies(source,external_id,title,raw_text,cover_letter)
               VALUES('tg',?,?,'private-body','private-letter')""",
            [("1", "old-role"), ("2", "</summary><script>alert(1)</script>")],
        )
        await db.conn.execute("""INSERT INTO workflow(id,raw,evaluation)
            VALUES(2,'{}','{"score":85,"matched":["<img>"]}')""")
        export(source, output, 1)
        row = await db.one("SELECT count(*) FROM vacancies")
        assert row is not None and row[0] == 2
    html = output.read_text()
    assert 'data-score="85"' in html and "/card 2" in html
    assert all(
        x not in html
        for x in (
            "old-role",
            "private-body",
            "private-letter",
            "<script>alert",
            "<img>",
        )
    )
    assert "&lt;img&gt;" in html and output.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        export(source, output)


def test_cannot_create_or_overwrite_database(tmp_path: Path) -> None:
    source = tmp_path / "missing.db"
    with pytest.raises(ValueError):
        export(source, source)
    with pytest.raises(sqlite3.OperationalError):
        export(source, tmp_path / "board.html")
    assert not source.exists()
