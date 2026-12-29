from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Self

import aiosqlite

from src.matching import canonical, fingerprint
from src.models import RawVacancy, VacancyRecord, VacancySource, VacancyStatus

_VALID_STATUSES = {status.value for status in VacancyStatus}

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS vacancies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    salary TEXT,
    url TEXT,
    raw_text TEXT NOT NULL,
    has_test INTEGER NOT NULL DEFAULT 0,
    cover_letter TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE(source, external_id)
);

CREATE INDEX IF NOT EXISTS idx_vacancies_status ON vacancies(status);
CREATE INDEX IF NOT EXISTS idx_vacancies_created_at ON vacancies(created_at DESC);
"""


def _row_to_vacancy(row: aiosqlite.Row) -> VacancyRecord:
    return VacancyRecord(
        id=int(row["id"]),
        source=str(row["source"]),
        external_id=str(row["external_id"]),
        title=str(row["title"]),
        company=str(row["company"]),
        salary=row["salary"],
        url=row["url"],
        raw_text=str(row["raw_text"]),
        has_test=bool(row["has_test"]),
        cover_letter=str(row["cover_letter"]),
        status=str(row["status"]),
        created_at=str(row["created_at"]),
    )


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._conn: aiosqlite.Connection | None = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected. Call connect() first.")
        return self._conn

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def connect(self) -> None:
        if self._conn is not None:
            return
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self.path, isolation_level=None)
        conn.row_factory = aiosqlite.Row
        await conn.create_function("casefold", 1, str.casefold, deterministic=True)
        if self.path != ":memory:":
            await conn.execute("PRAGMA journal_mode=WAL;")
            await conn.execute("PRAGMA busy_timeout=5000;")
        await conn.execute("PRAGMA foreign_keys=ON")
        try:
            version = list(await conn.execute_fetchall("PRAGMA user_version"))[0][0]
            if version > 3:
                raise RuntimeError("Unsupported schema")
            if version == 0:
                await conn.executescript(_SCHEMA_SQL)
            if version < 2:
                schema = Path(__file__).with_name("schema.sql").read_text()
                if version == 1:
                    schema = schema.replace(
                        "BEGIN IMMEDIATE;",
                        "BEGIN IMMEDIATE; DROP TRIGGER IF EXISTS ingest; DROP INDEX IF EXISTS content;",
                    )
                await conn.executescript(schema)
                if version == 0:
                    await self._import_legacy(conn)
                else:
                    await conn.execute(
                        "INSERT INTO reservations(id,at) SELECT id,approved FROM applications WHERE approved IS NOT NULL AND status!='APPROVED'"
                    )
                await conn.execute("PRAGMA user_version=2")
                await conn.execute("COMMIT")
            if version < 3:
                await conn.executescript(
                    Path(__file__).with_name("migration_3.sql").read_text()
                )
        except BaseException:
            await conn.close()
            raise
        await conn.commit()
        self._conn = conn

    @staticmethod
    async def _import_legacy(conn: aiosqlite.Connection) -> None:
        # Preserve original letters and sent history. Only retry previously failed sends.
        async with conn.execute("SELECT * FROM vacancies") as cursor:
            async for row in cursor:
                v = _row_to_vacancy(row)
                raw = RawVacancy(
                    v.source,
                    v.external_id,
                    v.title,
                    v.company,
                    v.salary,
                    v.url,
                    v.raw_text,
                    v.has_test,
                )
                url = canonical(v.url)
                if url and await conn.execute_fetchall(
                    "SELECT 1 FROM workflow WHERE canonical=?", (url,)
                ):
                    url = None
                await conn.execute(
                    "INSERT INTO workflow(id,raw,canonical,fingerprint,phase) VALUES(?,?,?,?,?)",
                    (
                        v.id,
                        json.dumps(asdict(raw)),
                        url,
                        fingerprint(raw),
                        "pending" if v.status == "send_failed" else "legacy",
                    ),
                )
                await conn.execute(
                    "INSERT INTO aliases VALUES(?,?,?)", (v.source, v.external_id, v.id)
                )
                if v.cover_letter and v.status not in ("applied", "skipped"):
                    await conn.execute(
                        "INSERT INTO letters(id,revision,content,provider,created) VALUES(?,1,?,'legacy',unixepoch(?))",
                        (v.id, v.cover_letter, v.created_at),
                    )
                    await conn.execute(
                        "UPDATE workflow SET delivery=? WHERE id=?",
                        ("pending" if v.status == "send_failed" else "sent", v.id),
                    )

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def vacancy_exists(
        self,
        source: VacancySource | str,
        external_id: str,
        *,
        include_send_failed: bool = False,
    ) -> bool:
        src = str(source)
        if include_send_failed:
            query = (
                "SELECT 1 FROM vacancies WHERE source = ? AND external_id = ? LIMIT 1"
            )
            params: tuple[object, ...] = (src, external_id)
        else:
            query = (
                "SELECT 1 FROM vacancies "
                "WHERE source = ? AND external_id = ? AND status != ? LIMIT 1"
            )
            params = (src, external_id, VacancyStatus.SEND_FAILED.value)
        async with self.conn.execute(query, params) as cursor:
            row = await cursor.fetchone()
        return row is not None

    async def add_vacancy(
        self,
        *,
        source: VacancySource | str,
        external_id: str,
        title: str,
        company: str = "",
        salary: str | None = None,
        url: str | None = None,
        raw_text: str = "",
        has_test: bool = False,
        cover_letter: str = "",
        status: VacancyStatus | str = VacancyStatus.NEW,
    ) -> VacancyRecord | None:
        status_str = str(status)
        if status_str not in _VALID_STATUSES:
            raise ValueError(f"Invalid vacancy status: {status_str!r}")
        cursor = await self.conn.execute(
            """
            INSERT OR IGNORE INTO vacancies (
                source, external_id, title, company, salary, url,
                raw_text, has_test, cover_letter, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(source),
                external_id,
                title,
                company,
                salary,
                url,
                raw_text,
                int(has_test),
                cover_letter,
                status_str,
            ),
        )
        await self.conn.commit()
        if cursor.rowcount == 0 or cursor.lastrowid is None:
            return None
        return await self.get_vacancy(cursor.lastrowid)

    async def get_vacancy(self, vacancy_id: int) -> VacancyRecord | None:
        async with self.conn.execute(
            "SELECT * FROM vacancies WHERE id = ?",
            (vacancy_id,),
        ) as cursor:
            row = await cursor.fetchone()
        return _row_to_vacancy(row) if row is not None else None

    async def get_vacancy_by_external_id(
        self,
        source: VacancySource | str,
        external_id: str,
    ) -> VacancyRecord | None:
        async with self.conn.execute(
            "SELECT * FROM vacancies WHERE source = ? AND external_id = ?",
            (str(source), external_id),
        ) as cursor:
            row = await cursor.fetchone()
        return _row_to_vacancy(row) if row is not None else None

    async def update_status(self, vacancy_id: int, status: VacancyStatus | str) -> bool:
        status_str = str(status)
        if status_str not in _VALID_STATUSES:
            raise ValueError(f"Invalid vacancy status: {status_str!r}")
        cursor = await self.conn.execute(
            "UPDATE vacancies SET status = ? WHERE id = ?",
            (status_str, vacancy_id),
        )
        await self.conn.commit()
        return cursor.rowcount > 0

    async def update_cover_letter(self, vacancy_id: int, cover_letter: str) -> bool:
        cursor = await self.conn.execute(
            """UPDATE vacancies SET cover_letter=? WHERE id=?
            AND NOT EXISTS(SELECT 1 FROM workflow WHERE id=?)""",
            (cover_letter, vacancy_id, vacancy_id),
        )
        await self.conn.commit()
        return cursor.rowcount > 0

    async def delete_vacancy(self, vacancy_id: int) -> bool:
        cursor = await self.conn.execute(
            "DELETE FROM vacancies WHERE id = ?",
            (vacancy_id,),
        )
        await self.conn.commit()
        return cursor.rowcount > 0

    async def list_vacancies(
        self,
        *,
        status: VacancyStatus | str | None = None,
        limit: int = 50,
    ) -> list[VacancyRecord]:
        if status is not None:
            status_str = str(status)
            if status_str not in _VALID_STATUSES:
                raise ValueError(f"Invalid vacancy status: {status_str!r}")
            query = "SELECT * FROM vacancies WHERE status = ? ORDER BY id DESC LIMIT ?"
            params: tuple[object, ...] = (status_str, limit)
        else:
            query = "SELECT * FROM vacancies ORDER BY id DESC LIMIT ?"
            params = (limit,)
        async with self.conn.execute(query, params) as cursor:
            rows = await cursor.fetchall()
        return [_row_to_vacancy(row) for row in rows]

    async def get_stats(self) -> dict[str, int]:
        stats = {
            "total": 0,
            "new": 0,
            "applied": 0,
            "skipped": 0,
            "send_failed": 0,
            "tg": 0,
            "hh": 0,
        }
        async with self.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM vacancies GROUP BY status"
        ) as cursor:
            for row in await cursor.fetchall():
                st = str(row["status"])
                cnt = int(row["cnt"])
                stats["total"] += cnt
                if st in stats:
                    stats[st] = cnt
        async with self.conn.execute(
            "SELECT source, COUNT(*) AS cnt FROM vacancies GROUP BY source"
        ) as cursor:
            for row in await cursor.fetchall():
                src = str(row["source"])
                if src in stats:
                    stats[src] = int(row["cnt"])
        return stats

    async def rows(self, sql: str, *args: object) -> list[aiosqlite.Row]:
        async with self.conn.execute(sql, args) as cur:
            return list(await cur.fetchall())

    async def one(self, sql: str, *args: object):
        rows = await self.rows(sql, *args)
        return rows[0] if rows else None

    async def put(self, key: str, value: str):
        await self.conn.execute(
            "INSERT OR REPLACE INTO state VALUES(?,?)", (key, value)
        )

    async def value(self, key: str, default: str = "") -> str:
        row = await self.one("SELECT value FROM state WHERE name=?", key)
        return row[0] if row else default

    async def close_listing(self, external_id: str, state: str) -> None:
        """Archive a known HH identity, including reposts first seen in Telegram."""
        await self.conn.execute(
            """UPDATE workflow SET
          raw=json_set(raw,'$.availability',?,'$.verified',strftime('%Y-%m-%dT%H:%M:%SZ','now')),
          evaluation=json_set(coalesce(evaluation,'{}'),'$.score',0,'$.category','Low',
              '$.reject',json_array(?),'$.explanation',?),
          phase='filtered',generation=generation+1,delivery='idle'
          WHERE canonical=? OR id IN
             (SELECT id FROM aliases WHERE source='hh' AND external=?)""",
            (state, state, state, f"https://hh.ru/vacancy/{external_id}", external_id),
        )
