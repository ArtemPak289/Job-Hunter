from __future__ import annotations

from pathlib import Path

import pytest

from src.cover_letter import CoverLetterGenerator
from src.db import Database
from src.filters import VacancyFilter
from src.models import RawVacancy, VacancySource, VacancyStatus
from src.pipeline import VacancyPipeline


@pytest.fixture
async def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test_job_radar.db")
    await database.connect()
    yield database
    await database.close()


async def test_add_and_deduplicate_vacancies(db: Database) -> None:
    first = await db.add_vacancy(
        source=VacancySource.HH,
        external_id="12345",
        title="Junior Java Developer",
        company="ANORBANK",
        salary="10 000 000 UZS",
        url="https://hh.uz/vacancy/12345",
        raw_text="Spring Boot, Java 21",
        has_test=False,
        cover_letter="Привет! Пишу на Java 21...",
    )
    assert first is not None
    assert first.id > 0
    assert first.source == "hh"
    assert first.external_id == "12345"
    assert first.status == "new"
    assert first.has_test is False

    # Duplicate (same source + external_id) returns None
    dup = await db.add_vacancy(
        source=VacancySource.HH,
        external_id="12345",
        title="Duplicate Title",
        raw_text="ignored",
    )
    assert dup is None

    # Same external_id from a DIFFERENT source is allowed
    tg_rec = await db.add_vacancy(
        source=VacancySource.TG,
        external_id="12345",
        title="Go Developer",
        raw_text="Gin, MongoDB",
        has_test=True,
    )
    assert tg_rec is not None
    assert tg_rec.source == "tg"
    assert tg_rec.has_test is True

    assert await db.vacancy_exists(VacancySource.HH, "12345") is True
    assert await db.vacancy_exists(VacancySource.TG, "12345") is True
    assert await db.vacancy_exists(VacancySource.HH, "99999") is False


async def test_get_update_list_and_stats(db: Database) -> None:
    rec1 = await db.add_vacancy(
        source=VacancySource.HH,
        external_id="1",
        title="Java Dev",
        raw_text="Spring",
    )
    rec2 = await db.add_vacancy(
        source=VacancySource.TG,
        external_id="2",
        title="Go Dev",
        raw_text="Gin",
    )
    rec3 = await db.add_vacancy(
        source=VacancySource.HH,
        external_id="3",
        title="Backend Dev",
        raw_text="Camunda",
    )
    assert rec1 and rec2 and rec3

    fetched = await db.get_vacancy_by_external_id("tg", "2")
    assert fetched is not None
    assert fetched.id == rec2.id
    assert fetched.title == "Go Dev"

    # Update status & cover letter
    assert await db.update_status(rec1.id, VacancyStatus.APPLIED) is True
    assert await db.update_status(rec2.id, VacancyStatus.SKIPPED) is True
    assert await db.update_status(99999, VacancyStatus.SKIPPED) is False
    assert await db.update_cover_letter(rec3.id, "Новое письмо") is True

    with pytest.raises(ValueError):
        await db.update_status(rec3.id, "invalid_status")

    rec3_fresh = await db.get_vacancy(rec3.id)
    assert rec3_fresh is not None
    assert rec3_fresh.cover_letter == "Новое письмо"

    applied_list = await db.list_vacancies(status=VacancyStatus.APPLIED)
    assert [v.id for v in applied_list] == [rec1.id]

    all_list = await db.list_vacancies()
    assert [v.id for v in all_list] == [rec3.id, rec2.id, rec1.id]

    stats = await db.get_stats()
    assert stats == {
        "total": 3,
        "new": 1,
        "applied": 1,
        "skipped": 1,
        "send_failed": 0,
        "tg": 1,
        "hh": 2,
    }


async def test_schema_has_no_oauth_tokens_table(db: Database) -> None:
    async with db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
    ) as cursor:
        tables = {str(row["name"]) for row in await cursor.fetchall()}
    assert "vacancies" in tables
    assert "oauth_tokens" not in tables


async def test_send_failed_status_and_retry(db: Database, tmp_path: Path) -> None:
    rec = await db.add_vacancy(
        source=VacancySource.HH,
        external_id="555",
        title="Junior Java Developer",
        raw_text="Java 21, Spring Boot",
        status=VacancyStatus.SEND_FAILED,
    )
    assert rec is not None
    # Default vacancy_exists excludes send_failed so pollers retry undelivered items
    assert await db.vacancy_exists(VacancySource.HH, "555") is False
    assert (
        await db.vacancy_exists(VacancySource.HH, "555", include_send_failed=True)
        is True
    )

    stats = await db.get_stats()
    assert stats["send_failed"] == 1
    assert await db.delete_vacancy(rec.id) is True
    assert await db.get_vacancy(rec.id) is None


async def test_pipeline_marks_send_failed_and_retries(
    db: Database, tmp_path: Path
) -> None:
    vf = VacancyFilter(include=["Java", "Spring"])
    cl_gen = CoverLetterGenerator(
        profile_path=tmp_path / "missing_profile.md", provider=None
    )

    raw = RawVacancy(
        source=VacancySource.HH,
        external_id="777",
        title="Junior Java Developer",
        company="TestCorp",
        raw_text="Java 21, Spring Boot",
    )

    # 1. Failing send_card raises -> vacancy marked send_failed, returns None
    async def failing_sender(record, source_name):
        raise RuntimeError("Telegram 429")

    pipeline_fail = VacancyPipeline(
        db=db,
        vacancy_filter=vf,
        cover_letter_gen=cl_gen,
        send_card=failing_sender,
    )
    result_fail = await pipeline_fail.process(raw)
    assert result_fail is None

    saved = await db.get_vacancy_by_external_id(VacancySource.HH, "777")
    assert saved is not None
    assert saved.status == VacancyStatus.SEND_FAILED.value

    # 2. Retry with working send_card -> reuses record, updates status to new
    sent_ids: list[int] = []

    async def ok_sender(record, source_name):
        sent_ids.append(record.id)
        return object()

    pipeline_ok = VacancyPipeline(
        db=db,
        vacancy_filter=vf,
        cover_letter_gen=cl_gen,
        send_card=ok_sender,
    )
    result_ok = await pipeline_ok.process(raw)
    assert result_ok is not None
    assert result_ok.id == saved.id
    assert result_ok.status == VacancyStatus.NEW.value
    assert sent_ids == [saved.id]

    # 3. Calling process() again now skips as duplicate
    result_dup = await pipeline_ok.process(raw)
    assert result_dup is None
    assert sent_ids == [saved.id]


async def test_pipeline_marks_send_failed_when_sender_returns_none(
    db: Database,
    tmp_path: Path,
) -> None:
    vf = VacancyFilter(include=["Java"])
    cl_gen = CoverLetterGenerator(
        profile_path=tmp_path / "missing_profile.md", provider=None
    )

    async def none_sender(record, source_name):
        return None

    pipeline = VacancyPipeline(
        db=db,
        vacancy_filter=vf,
        cover_letter_gen=cl_gen,
        send_card=none_sender,
    )
    raw = RawVacancy(
        source=VacancySource.HH,
        external_id="888",
        title="Java Developer",
        raw_text="Java 21",
    )
    assert await pipeline.process(raw) is None
    saved = await db.get_vacancy_by_external_id(VacancySource.HH, "888")
    assert saved is not None
    assert saved.status == VacancyStatus.SEND_FAILED.value
