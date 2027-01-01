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


async def test_history_scan_isolates_private_channel_and_retries(pipe):
    from telethon.errors import ChannelPrivateError

    from src.sources.tg_folder import PartialScanError

    tg = TGFolderListener(pipe.c, AsyncMock(), pipe.db)
    tg._monitored_chats = {-i: MonitoredChat(-i, str(i)) for i in range(1, 41)}
    tg.authorized = True
    await pipe.db.put("tg:-20", "5")
    blocked = True

    async def messages(chat, *, min_id, **kwargs):
        if chat == -20 and blocked:
            raise ChannelPrivateError(request=None)
        return [message(6)] if min_id < 6 else []

    tg._client = SimpleNamespace(is_connected=lambda: True, get_messages=messages)
    with pytest.raises(PartialScanError):
        await tg.poll_once()
    assert len(tg.checks) == 40
    assert tg.checks[-20].error == "ChannelPrivateError"
    assert await pipe.db.value("tg:-20") == "5"
    assert await pipe.db.value("tg:-40") == "6"
    assert tg.on_vacancy.await_count == 39
    blocked = False
    await tg.poll_once()
    assert tg.on_vacancy.await_count == 40
    assert tg.checks[-40].posts == 0
    assert not tg.checks[-20].error
    assert await pipe.db.value("tg:-20") == "6"


async def test_history_wait_stops_then_resumes_fairly(pipe):
    from telethon.errors import FloodWaitError

    from src.main import classify

    tg = TGFolderListener(pipe.c, AsyncMock(), pipe.db)
    tg._monitored_chats = {-i: MonitoredChat(-i, str(i)) for i in range(1, 4)}
    tg.authorized = True
    history = AsyncMock(side_effect=[[], FloodWaitError(None, capture=200), [], [], []])
    tg._client = SimpleNamespace(is_connected=lambda: True, get_messages=history)
    with pytest.raises(FloodWaitError) as err:
        await tg.poll_once()
    assert classify(err.value) == "RATE_LIMITED"
    assert history.await_count == 2
    await tg.poll_once()
    assert [c.args[0] for c in history.await_args_list] == [-1, -2, -3, -1, -2]


async def test_metadata_failure_keeps_peer_and_refreshes_membership(pipe):
    from unittest.mock import Mock

    from telethon.tl.types import InputPeerChannel, InputPeerChat, InputPeerUser

    peer = InputPeerChannel(1, 12345)
    folder = SimpleNamespace(
        title=pipe.c.tg_folder_name,
        pinned_peers=[peer],
        include_peers=[peer, InputPeerUser(9, 0)],
        exclude_peers=[],
    )
    client = AsyncMock(return_value=[folder])
    client.is_connected = Mock(return_value=True)
    client.get_entity.side_effect = ValueError("private error")
    client.get_messages.return_value = []
    tg = TGFolderListener(pipe.c, AsyncMock(), pipe.db)
    tg.authorized = True
    tg._client = client
    await tg.poll_once()
    assert tg.monitored_count == 1
    assert client.get_messages.await_args.args == (peer,)
    assert "12345" not in repr(tg.monitored_chats)
    assert tg.monitored_chats[0].metadata_error == "ValueError"
    folder.pinned_peers = []
    folder.include_peers = [InputPeerChat(3)]
    tg._refresh_at = 0
    await tg.poll_once()
    assert list(tg.checks) == [-3]


async def test_folder_batches_channel_titles_and_isolates_bad_batch():
    from telethon.tl.types import Channel, ChatPhotoEmpty, InputPeerChannel

    from src.sources.tg_folder import resolve_folder_peers

    peers = [InputPeerChannel(i, 123) for i in range(1, 41)]
    folder = SimpleNamespace(title="Jobs", include_peers=peers)
    client = AsyncMock(return_value=[folder])
    entities = [Channel(i, f"Jobs {i}", ChatPhotoEmpty(), None) for i in range(1, 41)]
    client.get_entity.return_value = entities[::-1]
    chats, _ = await resolve_folder_peers(client, "Jobs")
    assert [chat.title for chat in chats] == [e.title for e in entities]
    client.get_entity.assert_awaited_once_with(peers)
    client.get_entity.side_effect = [ValueError(), ValueError(), *entities[1:]]
    chats, _ = await resolve_folder_peers(client, "Jobs")
    assert len(chats) == 40 and chats[0].metadata_error == "ValueError"
    assert chats[-1].title == "Jobs 40"
