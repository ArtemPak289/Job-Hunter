from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from scripts import connect_sources
from src.config import Settings
from src.sources import apple_mail as mail
from src.sources.hh_poller import hh_headers
from src.sources.linkedin_alerts import parse_mail

ALERT = b"""From: LinkedIn <jobs-noreply@linkedin.com>
Content-Type: text/html

<table><tr><td><a href="https://www.linkedin.com/comm/jobs/view/123?trk=xx">Junior Java Backend</a>
<span>Acme</span><span>Tashkent</span></td></tr></table>"""


async def test_apple_mail_to_draft_and_restart(pipe, monkeypatch):
    read = Mock(
        side_effect=[
            b"9,7",
            ALERT.replace(b"@linkedin.com", b"@linkedin.com.evil"),
            ALERT,
            b"9,7",
        ]
    )
    monkeypatch.setattr(mail, "_read", read)
    source = mail.AppleMail(pipe.db, pipe.enqueue)
    assert await source.poll_once() == 1
    assert read.call_args.args == (mail._SOURCE, "9")
    await pipe.drain()
    v = await pipe.db.get_vacancy(1)
    assert v.company == "Acme" and "Acme" in v.cover_letter
    assert v.url == "https://www.linkedin.com/jobs/view/123"
    assert "trk" not in v.raw_text
    await pipe.db.close()
    await pipe.db.connect()
    assert await source.poll_once() == 0
    assert read.call_count == 4


async def test_apple_mail_errors_and_limit(pipe, monkeypatch):
    read = Mock(
        side_effect=[b"MISSING", b"", b"bad", b"1,2,3,4,5,6,7,8,9,10,11", ALERT]
    )
    monkeypatch.setattr(mail, "_read", read)
    source = mail.AppleMail(pipe.db, AsyncMock(side_effect=RuntimeError))
    with pytest.raises(FileNotFoundError):
        await source.poll_once()
    assert await source.poll_once() == 0
    with pytest.raises(ValueError):
        await source.poll_once()
    with pytest.raises(RuntimeError):
        await source.poll_once()
    assert read.call_args.args == (mail._SOURCE, "2")
    assert not await pipe.db.value("apple_mail:last_id")


def test_mail_permission_error_no_content(monkeypatch):
    monkeypatch.setattr(mail, "sys", SimpleNamespace(platform="darwin"))
    run = Mock(return_value=SimpleNamespace(returncode=1, stderr=b"private -1743"))
    monkeypatch.setattr(mail.subprocess, "run", run)
    with pytest.raises(PermissionError) as e:
        mail._read(mail._IDS)
    assert "private" not in str(e.value)
    assert run.call_args.args[0][0] == "/usr/bin/osascript"


def test_direct_links_only():
    assert not list(
        parse_mail(ALERT.replace(b"linkedin.com/comm", b"linkedin.com.evil/comm"))
    )
    assert not list(parse_mail(ALERT.replace(b"comm/jobs/view", b"redirect")))


async def test_local_setup_preserves_existing_config(monkeypatch, tmp_path, capsys):
    path = tmp_path / ".env"
    path.write_text("TG_FOLDER_NAME=Test\nHH_TOKEN=private\nHH_ENABLED=false\n")
    answers = iter(["contact@example.org", "да"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(connect_sources, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(connect_sources, "message_ids", AsyncMock(return_value=[1]))
    monkeypatch.setattr(connect_sources, "check_hh", AsyncMock(return_value="ok"))
    await connect_sources.setup(path)
    settings = Settings(_env_file=path)
    assert (
        settings.tg_folder_name == "Test"
        and settings.apple_mail_enabled
        and settings.hh_enabled
    )
    assert (
        hh_headers(settings)["HH-User-Agent"] == "JobHunter/1.0 (contact@example.org)"
    )
    assert hh_headers(settings)["Authorization"] == "Bearer private"
    assert "private" not in capsys.readouterr().out
    assert path.stat().st_mode & 0o777 == 0o600
    original = path.read_bytes()
    with pytest.raises(ValueError):
        connect_sources.save(path, {"HH_USER_AGENT": ""})
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "status,expected",
    [(200, "Поиск доступен"), (401, "HH_TOKEN"), (403, "HH_TOKEN"), (429, "Лимит")],
)
async def test_hh_probe(monkeypatch, status, expected):
    get = AsyncMock(
        return_value=httpx.Response(
            status,
            request=httpx.Request("GET", "https://api.hh.ru/vacancies"),
            json={"items": [], "found": 0},
        )
    )
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    assert expected in await connect_sources.check_hh(Settings(_env_file=None))
    get.assert_awaited_once()
