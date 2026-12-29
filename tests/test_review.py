"""Regression scenarios from the second review of PR #1."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from src.db import Database
from src.models import RawVacancy


def vacancy(key="1", source="hh", **options):
    defaults = dict(
        title="Junior Java Backend",
        company="Example Co",
        raw_text="Java Spring Boot",
        url=f"https://hh.uz/vacancy/{key}",
        published=datetime.now(UTC).isoformat(),
        availability="open",
        eligible=True,
    )
    return RawVacancy(source, key, **(defaults | options))


def adapter():
    return SimpleNamespace(
        verify=AsyncMock(return_value=True), submit=AsyncMock(return_value="confirmed")
    )


async def test_expiry_checked_again_at_submission(pipe):
    pipe.c.dry_run = False
    await pipe.process(
        vacancy(published=(datetime.now(UTC) - timedelta(hours=5)).isoformat())
    )
    assert await pipe.apps.approve(1, 1)
    pipe.c.vacancy_max_age_hours = 1
    con = adapter()
    await pipe.apps.apply(1, 1, con)
    con.submit.assert_not_awaited()
    assert (await pipe.db.one("SELECT status FROM applications"))[0] == "CANCELLED"


async def test_discover_cannot_write_application_history(pipe):
    await pipe.process(vacancy())
    pipe.c.app_mode = "discover"
    assert not await pipe.apps.track(1, "cancelled")


async def test_cancel_revokes_approval(pipe):
    await pipe.process(vacancy())
    assert await pipe.apps.approve(1, 1)
    assert await pipe.apps.track(1, "cancelled")
    assert not (await pipe.db.one("SELECT approved FROM letters"))[0]


async def test_verification_must_return_explicit_true(pipe):
    await pipe.process(vacancy())
    pipe.c.dry_run = False
    assert await pipe.apps.approve(1, 1)
    con = adapter()
    con.verify.return_value = "error"
    await pipe.apps.apply(1, 1, con)
    con.submit.assert_not_awaited()


async def test_recheck_before_claim_when_pause_is_pressed(pipe):
    await pipe.process(vacancy())
    pipe.c.dry_run = False
    assert await pipe.apps.approve(1, 1)

    async def verify(*args):
        await pipe.db.put("paused", "1")
        return True

    con = adapter()
    con.verify.side_effect = verify
    await pipe.apps.apply(1, 1, con)
    con.submit.assert_not_awaited()
    assert not await pipe.db.one("SELECT * FROM reservations")


async def test_rate_limit_cannot_be_bypassed_by_rediscovery(pipe):
    error = RuntimeError("retry later")
    error.retry_after = 100
    pipe.send_card = AsyncMock(side_effect=error)
    v = vacancy()
    await pipe.process(v)
    await pipe.process(v)
    pipe.send_card.assert_awaited_once()


async def test_edit_while_provider_is_waiting(pipe):
    started, release = asyncio.Event(), asyncio.Event()

    async def generate(*_):
        started.set()
        await release.wait()
        return '["Java"]'

    pipe.gen.provider = SimpleNamespace(name="mock", generate=generate)
    v = vacancy(source="tg")
    original = asyncio.create_task(pipe.process(v))
    await asyncio.wait_for(started.wait(), 3)
    v.title = "Senior Java Backend"
    try:
        await pipe.process(v)
    finally:
        release.set()
        await original
    await pipe.drain()
    row = await pipe.db.one("SELECT phase,raw FROM workflow")
    assert json.loads(row["raw"])["title"] == v.title
    assert row["phase"] == "filtered"
    assert not await pipe.db.one("SELECT * FROM letters")


async def test_no_stale_approval_after_handoff_edit(pipe):
    v = vacancy(source="tg")
    await pipe.process(v)
    await pipe.apps.approve(1, 1)
    assert await pipe.apps.apply(1, 1) == "REQUIRES_MANUAL_ACTION"
    v.title = "Junior Java Backend (updated)"
    await pipe.process(v)
    assert not (await pipe.db.one("SELECT approved FROM letters WHERE revision=1"))[0]
    assert not await pipe.apps.approve(1, 1)


async def test_skip_prevents_notification_retry(pipe):
    await pipe.process(vacancy())
    await pipe.db.update_status(1, "skipped")
    pipe.send_card = AsyncMock(return_value=True)
    await pipe.drain()
    pipe.send_card.assert_not_awaited()


async def test_v2_upgrade_preserves_pending_approval_and_unknown(tmp_path):
    import sqlite3
    from dataclasses import asdict
    from pathlib import Path

    from src.db import _SCHEMA_SQL

    path = tmp_path / "v2.db"
    with sqlite3.connect(path) as con:
        con.executescript(_SCHEMA_SQL)
        con.executescript(Path("src/schema.sql").read_text())
        for key in ("1", "2"):
            v = vacancy(key)
            con.execute(
                "INSERT INTO intake VALUES(?,?,?)", (json.dumps(asdict(v)), v.url, None)
            )
            con.execute(
                "INSERT INTO letters(id,revision,content) VALUES(?,1,'draft')",
                (int(key),),
            )
        con.execute("UPDATE applications SET status='UNKNOWN' WHERE id=2")
        con.execute("PRAGMA user_version=2")
    for _ in range(2):
        async with Database(path) as db:
            assert (await db.one("PRAGMA user_version"))[0] == 3
            assert [
                r[0]
                for r in await db.rows("SELECT status FROM applications ORDER BY id")
            ] == ["PENDING_APPROVAL", "UNKNOWN"]
            assert len(await db.rows("SELECT * FROM letters")) == 2
            assert not await db.rows("PRAGMA foreign_key_check")


async def test_parallel_limit_is_reserved_once(pipe):
    pipe.c.max_applications_per_day = 1
    for i in (1, 2):
        await pipe.process(vacancy(str(i)))
        assert await pipe.apps.approve(i, 1)
    outcomes = await asyncio.gather(*(pipe.apps.apply(i, 1) for i in (1, 2)))
    assert outcomes.count("REQUIRES_MANUAL_ACTION") == 1
    assert len(await pipe.db.rows("SELECT * FROM reservations")) == 1
    assert await pipe.apps.track(
        outcomes.index("REQUIRES_MANUAL_ACTION") + 1, "cancelled"
    )
    assert len(await pipe.db.rows("SELECT * FROM reservations")) == 1


async def test_legacy_update_must_not_change_a_versioned_letter(pipe):
    await pipe.process(vacancy())
    assert await pipe.apps.approve(1, 1)
    original = (await pipe.db.get_vacancy(1)).cover_letter
    assert not await pipe.db.update_cover_letter(1, "unversioned replacement")
    assert (await pipe.db.get_vacancy(1)).cover_letter == original


async def test_confirmed_non_submission_reconciles_without_retry(pipe):
    await pipe.process(vacancy())
    pipe.c.dry_run = False
    assert await pipe.apps.approve(1, 1)
    con = adapter()
    con.submit.side_effect = TimeoutError()
    assert await pipe.apps.apply(1, 1, con) == "UNKNOWN"
    assert not await pipe.apps.track(1, "cancelled")
    assert await pipe.apps.track(1, "not_sent")
    assert not await pipe.apps.approve(1, 1)
    await pipe.apps.apply(1, 1, con)
    con.submit.assert_awaited_once()
    assert (await pipe.db.one("SELECT status FROM applications"))[0] == "FAILED"


async def test_approval_locked_while_expired_card_is_still_in_queue(pipe):
    await pipe.process(vacancy())
    pipe.send_card = AsyncMock(return_value=True)
    await pipe.db.conn.execute(
        """UPDATE workflow SET raw=json_set(raw,'$.published','2000-01-01T00:00:00Z')"""
    )
    await pipe.drain()
    pipe.send_card.assert_not_awaited()
    assert not await pipe.apps.approve(1, 1)


async def test_do_not_revive_stale_notifications_after_completed_handoff(pipe):
    await pipe.process(vacancy())
    assert await pipe.apps.approve(1, 1)
    assert await pipe.apps.apply(1, 1) == "REQUIRES_MANUAL_ACTION"
    assert await pipe.apps.track(1, "submitted")
    pipe.send_card = AsyncMock(return_value=True)
    await pipe.drain()
    pipe.send_card.assert_not_awaited()
