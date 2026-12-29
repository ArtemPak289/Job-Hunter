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


@pytest.fixture
def icloud_client(monkeypatch):
    from unittest.mock import MagicMock

    from src.sources import icloud

    client = MagicMock()
    client.select.return_value = ("OK", [b"1"])
    client.response.return_value = ("UIDVALIDITY", [b"9"])
    factory = MagicMock()
    factory.return_value.__enter__.return_value = client
    monkeypatch.setattr(icloud.imaplib, "IMAP4_SSL", factory)
    return client


async def test_icloud_read_only_and_resumption(pipe, icloud_client):
    from src.sources.icloud import ICloudAlerts

    client = icloud_client
    client.uid.side_effect = [
        ("OK", [b"7"]),
        ("OK", [(b"body", ALERT)]),
        ("OK", [b"7"]),
    ]
    source = ICloudAlerts(pipe.c, pipe.db, pipe.enqueue)
    assert await source.poll_once() == 1
    client.select.assert_called_once_with("JobHunter", readonly=True)
    assert client.uid.call_args.args == ("FETCH", "7", "(BODY.PEEK[]<0.2000001>)")
    assert await pipe.db.value(source.key) == "9:7"
    assert await source.poll_once() == 0
    client.uid.assert_called_with("SEARCH", "UID", "8:*")
    await pipe.drain()
    assert (await pipe.db.get_vacancy(1)).source == "linkedin"
    client.store.assert_not_called()
    client.expunge.assert_not_called()


async def test_icloud_checkpoint_after_success_only(pipe, icloud_client):
    from src.sources.icloud import ICloudAlerts

    source = ICloudAlerts(pipe.c, pipe.db, AsyncMock(side_effect=RuntimeError()))
    await pipe.db.put(source.key, "8:100")
    icloud_client.uid.side_effect = [("OK", [b"1"]), ("OK", [(b"body", ALERT)])]
    with pytest.raises(RuntimeError):
        await source.poll_once()
    assert await pipe.db.value(source.key) == "8:100"
    assert icloud_client.uid.call_args_list[0].args == ("SEARCH", "UID", "1:*")


async def test_icloud_denial_isolated(pipe, icloud_client):
    import imaplib

    from src.sources.icloud import ICloudAlerts

    source = ICloudAlerts(pipe.c, pipe.db, AsyncMock())
    icloud_client.login.side_effect = imaplib.IMAP4.error("private")
    with pytest.raises(PermissionError):
        await source.poll_once()
    assert "private" not in await pipe.db.value("icloud:last_result")
    icloud_client.login.side_effect = None
    icloud_client.select.return_value = ("NO", [])
    with pytest.raises(FileNotFoundError):
        await source.poll_once()
    icloud_client.uid.assert_not_called()


async def test_icloud_setup(tmp_path, monkeypatch, capsys, icloud_client):
    path = tmp_path / ".env"
    answers = iter(["", "name@icloud.com"])
    monkeypatch.setattr(
        connect_sources,
        "sys",
        SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True)),
    )
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(connect_sources, "getpass", lambda _: "fake-test-only-here")
    await connect_sources.setup(path, icloud=True)
    c = Settings(_env_file=path)
    assert c.icloud_enabled and not c.apple_mail_enabled
    assert "fake-test" not in capsys.readouterr().out + repr(c)
    icloud_client.uid.assert_not_called()
    with pytest.raises(ValueError):
        Settings(_env_file=path, apple_mail_enabled=True)


def test_native_background_service(tmp_path, monkeypatch, capsys):
    import plistlib

    from scripts import mac_service as mac

    root = tmp_path / "Test Jobs"
    (root / ".venv/bin").mkdir(parents=True)
    (root / ".venv/bin/python").touch()
    (root / ".env").write_text("PRIVATE=hidden")
    monkeypatch.setattr(
        mac, "load_settings", lambda: SimpleNamespace(resolved_db_path=root / "jobs.db")
    )
    monkeypatch.setattr(mac.time, "sleep", lambda _: None)
    monkeypatch.setattr(mac, "healthy", lambda: True)
    run = Mock(side_effect=[False, True, True, True, True])
    monkeypatch.setattr(mac, "launch", run)
    mac.manage("start", root, tmp_path)
    plist = tmp_path / "Library/LaunchAgents" / f"{mac.LABEL}.plist"
    config = plistlib.loads(plist.read_bytes())
    assert config["ProgramArguments"] == [
        str(root / ".venv/bin/python"),
        "-m",
        "src.main",
    ]
    assert "hidden" not in str(config)
    mac.manage("status", root, tmp_path)
    assert "Бот работает" in capsys.readouterr().out
    mac.manage("stop", root, tmp_path)
    assert not plist.exists() and (root / ".env").exists()
    assert run.call_args.args[0] == "bootout"
