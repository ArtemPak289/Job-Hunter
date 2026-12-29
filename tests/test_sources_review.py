from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from src.sources.hh_poller import HHPoller
from src.sources.linkedin_alerts import Alerts, parse_mail
from src.sources.tg_folder import MonitoredChat, TGFolderListener
from tests.test_review import vacancy


def message(i):
    return SimpleNamespace(
        id=i,
        raw_text="Junior Java Backend\nSalary: 1000 - 2000 USD\nhttps://hh.uz/vacancy/777",
        date=datetime.now(UTC),
        out=False,
    )


async def test_backfill_after_gap_advances_oldest_first(pipe):
    pipe.c.tg_backfill = 2
    tg = TGFolderListener(pipe.c, AsyncMock(), pipe.db)
    tg._monitored_chats = {-1: MonitoredChat(-1, "Jobs")}
    tg.authorized = True

    async def messages(chat, *, min_id, limit, reverse=False):
        ids = sorted(range(min_id + 1, 8), reverse=not reverse)
        return [message(k) for k in ids[:limit]]

    tg._client = SimpleNamespace(is_connected=lambda: True, get_messages=messages)
    await pipe.db.put("tg:-1", "2")
    for _ in range(3):
        await tg.poll_once()
    assert [call.args[0].external_id for call in tg.on_vacancy.await_args_list] == [
        f"-1:{n}" for n in range(3, 8)
    ]
    assert await pipe.db.value("tg:-1") == "7"


async def test_tg_incoming_and_edited_only(pipe):
    emit = AsyncMock()
    tg = TGFolderListener(pipe.c, emit, pipe.db)
    tg._monitored_chats = {-1: MonitoredChat(-1, "Jobs", "jobs")}
    msg = message(11)
    event = SimpleNamespace(chat_id=-1, message=msg)
    msg.out = True
    await tg._handle_new_message(event)
    emit.assert_not_awaited()
    msg.out = False
    await tg._handle_new_message(event)
    v = emit.call_args.args[0]
    assert (v.salary_min, v.salary_max, v.currency) == (1000, 2000, "USD")
    assert (
        v.url == "https://t.me/jobs/11"
        and v.application_url == "https://hh.uz/vacancy/777"
    )


async def test_hh_reposted_first_then_archived(pipe):
    await pipe.process(
        vacancy(
            "post",
            "tg",
            url="https://t.me/jobs/10",
            application_url="https://hh.uz/vacancy/17",
        )
    )
    assert await pipe.apps.approve(1, 1)
    async with httpx.AsyncClient(
        base_url="https://api.hh.ru",
        transport=httpx.MockTransport(lambda r: httpx.Response(404)),
    ) as client:
        hh = HHPoller(pipe.c, pipe.db, pipe.filters, pipe.enqueue, client)
        assert not await hh.refresh(1)
    row = await pipe.db.one(
        "SELECT phase,status FROM workflow JOIN applications USING(id)"
    )
    assert tuple(row) == ("filtered", "CANCELLED")
    assert not await pipe.apps.approve(1, 1)


async def test_hh_changes_invalidate_stale_letter(pipe):
    d = {
        "id": "11",
        "name": "Junior Java",
        "archived": False,
        "has_test": False,
        "area": {"name": "Tashkent"},
        "description": "Java",
    }

    def handler(r):
        if r.url.path == "/vacancies":
            return httpx.Response(200, json={"pages": 1, "items": [d]})
        return httpx.Response(200, json=d)

    async with httpx.AsyncClient(
        base_url="https://api.hh.ru", transport=httpx.MockTransport(handler)
    ) as client:
        hh = HHPoller(pipe.c, pipe.db, pipe.filters, pipe.enqueue, client)
        await hh.poll_once()
        await pipe.drain()
        assert await pipe.apps.approve(1, 1)
        assert await hh.refresh(1)
        d["has_test"] = True
        assert not await hh.refresh(1)
        assert not (await pipe.db.one("SELECT approved FROM letters"))[0]
        await pipe.drain()
        assert (await pipe.db.one("SELECT revision FROM applications"))[0] == 2
        assert (await pipe.db.get_vacancy(1)).has_test


def test_nested_html_mail():
    raw = b'Content-Type: text/html\n\n<article><a href="https://www.linkedin.com/jobs/view/engineer-7?x=1"><b>Java</b> Engineer</a><p>Acme</p><p>Tashkent</p><time datetime="2026-01-01T00:00:00Z">January</time></article>'
    (v,) = parse_mail(raw)
    assert v.company == "Acme" and v.location == "Tashkent"
    assert v.published == "2026-01-01T00:00:00Z"


async def test_local_mail_one_bad_file_does_not_block_others(pipe, tmp_path):
    (tmp_path / "malformed.eml").write_bytes(b"No vacancies")
    (tmp_path / "jobs.eml").write_bytes(
        b"Content-Type: text/plain\n\nJunior Java\nABC\nTashkent\nhttps://www.linkedin.com/jobs/view/1234"
    )
    source = Alerts(tmp_path, pipe.db, pipe.enqueue)
    for _ in range(2):
        with pytest.raises(ValueError):
            await source.poll_once()
    assert len(await pipe.db.list_vacancies()) == 1


async def test_hh_rate_limit_shared_with_manual_refresh(pipe, monkeypatch):
    monkeypatch.setattr("src.sources.hh_poller._REQUEST_THROTTLE_SECONDS", 0)
    await pipe.process(vacancy())
    handler = AsyncMock(return_value=httpx.Response(429, headers={"Retry-After": "90"}))
    async with httpx.AsyncClient(
        base_url="https://api.hh.ru", transport=httpx.MockTransport(handler)
    ) as client:
        hh = HHPoller(pipe.c, pipe.db, pipe.filters, pipe.enqueue, client)
        with pytest.raises(httpx.HTTPStatusError):
            await hh.poll_once()
        with pytest.raises(httpx.HTTPStatusError):
            await hh.refresh(1)
    handler.assert_awaited_once()


async def test_hh_pagination_and_individual_malformed_listing(pipe, monkeypatch):
    monkeypatch.setattr("src.sources.hh_poller._REQUEST_THROTTLE_SECONDS", 0)

    def handler(req):
        if req.url.path == "/vacancies":
            key = "bad" if req.url.params["page"] == "0" else "17"
            return httpx.Response(200, json={"items": [{"id": key}], "pages": 2})
        return httpx.Response(
            200,
            json={
                "id": "17",
                "name": "Junior Java",
                "archived": False,
                "alternate_url": "https://hh.ru/vacancy/22",
                "work_format": [{"name": "Remote"}],
            },
        )

    async with httpx.AsyncClient(
        base_url="https://api.hh.ru", transport=httpx.MockTransport(handler)
    ) as client:
        hh = HHPoller(pipe.c, pipe.db, pipe.filters, pipe.enqueue, client)
        with pytest.raises(ValueError):
            await hh.poll_once()
    assert (await pipe.db.get_vacancy(1)).url == "https://hh.ru/vacancy/17"
    assert (await pipe.db.one("SELECT raw->>'work_format' FROM workflow"))[
        0
    ] == "Remote"


def test_plain_part_used_when_html_is_tracking_only():
    from email.message import EmailMessage

    m = EmailMessage()
    m.set_content(
        "Junior Java\nABC\nTashkent\nhttps://www.linkedin.com/jobs/view/123?tracking=remove"
    )
    m.add_alternative(
        '<a href="https://example.org/redirect">Apply</a>', subtype="html"
    )
    (job,) = parse_mail(m.as_bytes())
    assert job.external_id == "123" and "tracking" not in job.raw_text
