import asyncio
import logging
import signal
import time
from datetime import UTC, datetime

import pytest

from src import main
from src.config import Settings
from src.health import healthy


def test_worker_lock(tmp_path):
    path = tmp_path / "nested/db"
    with main.worker_lock(path):
        with pytest.raises(RuntimeError, match="active"):
            with main.worker_lock(path):
                pytest.fail("second active worker")
    with main.worker_lock(path):
        assert path.parent.exists()


def test_health_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "absent.db"))
    assert not healthy()


async def test_heartbeat(monkeypatch, pipe):
    monkeypatch.setenv("DB_PATH", pipe.db.path)
    for value in ("invalid", str(time.time() + 3600), str(time.time() - 200)):
        await pipe.db.put("heartbeat", value)
        assert not healthy()
    await pipe.db.put("heartbeat", str(time.time()))
    assert healthy()


async def test_application_lifecycle(monkeypatch, tmp_path):
    file = tmp_path / "runtime.db"
    monkeypatch.setenv("DB_PATH", str(file))
    c = Settings(
        _env_file=None,
        db_path=str(file),
        hh_enabled=False,
        tg_api_id=None,
        tg_api_hash="",
        bot_token="",
        my_chat_id=None,
        alert_dir="",
    )
    monkeypatch.setattr(main, "load_settings", lambda: c)
    handlers = {}
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        loop,
        "add_signal_handler",
        lambda sig, callback: handlers.update({sig: callback}),
    )
    task = asyncio.create_task(main.run())
    try:
        async with asyncio.timeout(5):
            while not file.exists() or not healthy():
                await asyncio.sleep(0.02)
        handlers[signal.SIGTERM]()
        await asyncio.wait_for(task, 5)
        assert not healthy()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_library_log_hides_parameters_and_private_text():
    record = logging.LogRecord(
        "httpx",
        logging.ERROR,
        "",
        0,
        "private message %s",
        ("private credential",),
        None,
    )
    assert "private" not in main.SafeLog().format(record)


async def test_supervisor_records_poll_success(pipe):
    done = asyncio.Event()

    async def operation():
        done.set()

    task = asyncio.create_task(main.supervise(pipe.db, "test", operation, 50))
    try:
        await asyncio.wait_for(done.wait(), 3)
        async with asyncio.timeout(3):
            while "HEALTHY" not in await pipe.db.value("source.test"):
                await asyncio.sleep(0.01)
        assert datetime.fromisoformat(await pipe.db.value("last.test")).tzinfo == UTC
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
