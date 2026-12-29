import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from src.bot import JobRadarBot
from tests.test_review import vacancy


@pytest.fixture
async def bot(pipe):
    pipe.c.bot_token = "123456:unit"
    pipe.c.my_chat_id = 10
    app = JobRadarBot(pipe, None)
    app.send = AsyncMock(return_value=True)
    yield app
    await app.bot.session.close()


def message(text, user=10, chat=10):
    return SimpleNamespace(
        text=text,
        from_user=SimpleNamespace(id=user),
        chat=SimpleNamespace(id=chat),
        answer_document=AsyncMock(),
    )


def action(key="apply", revision=1):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=10),
        message=message(""),
        data=f"{key}:1:{revision}",
        answer=AsyncMock(),
    )


async def test_digest_counts_events_on_older_jobs(pipe, bot):
    await pipe.process(vacancy())
    await pipe.db.conn.execute("UPDATE vacancies SET created_at='2020-01-01T00:00:00Z'")
    await pipe.apps.approve(1, 1)
    await pipe.apps.apply(1, 1)
    assert await pipe.apps.track(1, "submitted")
    assert await pipe.apps.track(1, "interview")
    digest = await bot.stats(time.time() - 3600)
    assert "submitted 1" in digest and "interviews 1" in digest
    assert "total 0" in digest


async def test_daily_schedule_and_restart(pipe, bot):
    zone = ZoneInfo("Asia/Tashkent")
    await bot.digest(datetime(2026, 5, 12, 8, 59, tzinfo=zone))
    bot.send.assert_not_awaited()
    await bot.digest(datetime(2026, 5, 12, 9, tzinfo=zone))
    await pipe.db.close()
    await pipe.db.connect()
    await bot.digest(datetime(2026, 5, 12, 10, tzinfo=zone))
    bot.send.assert_awaited_once()
    assert "No relevant vacancies" in bot.send.call_args.args[0]


async def test_no_action_button_for_closed_or_submitted(pipe, bot):
    await pipe.process(vacancy())
    await bot.action(action())
    await bot.command(message("/track 1 submitted"))
    await bot.command(message("/card 1"))
    markup = bot.send.call_args.kwargs["reply_markup"]
    assert not any(b.text == "Apply" for row in markup.inline_keyboard for b in row)
    await bot.command(message("/history 1"))
    assert "SUBMITTED" in bot.send.call_args.args[0]


async def test_regeneration_locked_after_handoff(pipe, bot):
    await pipe.process(vacancy())
    await bot.action(action())
    pipe.gen.compose = AsyncMock()
    await bot.action(action("regenerate"))
    pipe.gen.compose.assert_not_awaited()


async def test_unauthorized_commands_and_callback_chat(pipe, bot):
    await pipe.process(vacancy())
    for text in ("/pause", "/export", "/edit 1 1 Other", "/track 1 cancelled"):
        msg = message(text, user=9)
        await bot.command(msg)
        msg.answer_document.assert_not_awaited()
        await bot.command(message(text, chat=-1))
    q = action()
    q.message.chat.id = -1
    await bot.action(q)
    q.answer.assert_awaited_once_with("Denied")
    bot.send.assert_not_awaited()
    assert not await pipe.db.value("paused")
    assert (await pipe.db.one("SELECT status FROM applications"))[
        0
    ] == "PENDING_APPROVAL"


async def test_owner_edit_skip_and_stale_card(pipe, bot):
    await pipe.process(vacancy())
    await bot.command(message("/edit 1 1 New text"))
    q = action("skip")
    await bot.action(q)
    q.answer.assert_awaited_once_with("Stale revision")
    await bot.action(action("save", 2))
    assert (await pipe.db.get_vacancy(1)).status == "saved"
    await bot.action(action("review", 2))
    bot.send.assert_awaited_with("New text")
    await bot.action(action("skip", 2))
    assert (await pipe.db.get_vacancy(1)).status == "skipped"


async def test_telegram_unicode_limits(pipe, bot):
    bot.bot.send_message = AsyncMock()
    text = "🙂" * 5000
    await JobRadarBot.send(bot, text)
    chunks = [a.args[1] for a in bot.bot.send_message.await_args_list]
    assert "".join(chunks) == text
    assert max(len(x.encode("utf-16-le")) // 2 for x in chunks) <= 4096


async def test_deny_when_refresh_fails(pipe, bot):
    await pipe.process(vacancy())
    bot.refresh = AsyncMock(side_effect=PermissionError())
    await bot.action(action())
    assert (await pipe.db.one("SELECT status FROM applications"))[
        0
    ] == "PENDING_APPROVAL"
