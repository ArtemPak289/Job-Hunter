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
    assert "Откликов 1" in digest and "собеседований 1" in digest
    assert "собрано 0" in digest


async def test_daily_schedule_and_restart(pipe, bot):
    zone = ZoneInfo("Asia/Tashkent")
    await bot.digest(datetime(2026, 5, 12, 8, 59, tzinfo=zone))
    bot.send.assert_not_awaited()
    await bot.digest(datetime(2026, 5, 12, 9, tzinfo=zone))
    await pipe.db.close()
    await pipe.db.connect()
    await bot.digest(datetime(2026, 5, 12, 10, tzinfo=zone))
    bot.send.assert_awaited_once()
    assert "Подходящих вакансий пока нет" in bot.send.call_args.args[0]


async def test_no_action_button_for_closed_or_submitted(pipe, bot):
    await pipe.process(vacancy())
    await bot.action(action())
    await bot.command(message("/track 1 submitted"))
    await bot.command(message("/card 1"))
    markup = bot.send.call_args.kwargs["reply_markup"]
    assert not any(b.text == "Apply" for row in markup.inline_keyboard for b in row)
    await bot.command(message("/history 1"))
    assert "Отклик отправлен" in bot.send.call_args.args[0]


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
    q.answer.assert_awaited_once_with("Нет доступа")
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
    q.answer.assert_awaited_once_with("Карточка устарела")
    await bot.action(action("save", 2))
    assert (await pipe.db.get_vacancy(1)).status == "saved"
    bot.send.reset_mock()
    legacy = action("review", 2)
    await bot.action(legacy)
    bot.send.assert_not_awaited()
    assert "/card 1" in legacy.answer.call_args.args[0]
    assert legacy.answer.call_args.kwargs["show_alert"]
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


def buttons(bot):
    markup = bot.send.call_args.kwargs["reply_markup"]
    return [b for row in markup.inline_keyboard for b in row]


async def test_manual_only_card_and_owner_confirmation(pipe, bot):
    v = vacancy(
        company="A & B <tag>",
        salary="1000 USD",
        work_format="Remote",
        location="Tashkent",
    )
    await pipe.process(v)
    pipe.apps.apply = AsyncMock()
    await bot.command(message("/card 1"))
    text = bot.send.call_args.args[0]
    assert "A &amp; B &lt;tag&gt;" in text and "1000 USD" in text
    assert "Ташкент · удалённо" in text and "Сопроводительное письмо" in text
    assert "?" not in text and "PENDING_APPROVAL" not in text
    assert any(b.url == v.url for b in buttons(bot))
    assert not any((b.callback_data or "").startswith("apply") for b in buttons(bot))
    assert any(b.callback_data == "confirm:1:1" for b in buttons(bot))
    await bot.action(action("confirm"))
    assert (await bot.details(1))["status"] == "PENDING_APPROVAL"
    assert any(b.callback_data == "submitted:1:1" for b in buttons(bot))
    q = action("submitted")
    q.from_user.id = 999
    await bot.action(q)
    assert (await bot.details(1))["status"] == "PENDING_APPROVAL"
    for _ in range(2):
        await bot.action(action("submitted"))
    assert (
        len(await pipe.db.rows("SELECT * FROM history WHERE status='SUBMITTED'")) == 1
    )
    assert not await pipe.db.rows("SELECT * FROM reservations")
    pipe.apps.apply.assert_not_called()
    await bot.command(message("/vacancies"))
    assert "пусто" in bot.send.call_args.args[0]
    await bot.command(message("/applications"))
    assert "Отклик отправлен" in bot.send.call_args.args[0]
    await bot.command(message("/card 1"))
    assert not any(b.callback_data == "confirm:1:1" for b in buttons(bot))


async def test_owner_menu_scope_and_listing_pagination(bot, pipe):
    bot.bot.set_my_commands = AsyncMock(side_effect=[TimeoutError, True])
    await bot.register_menu()
    await bot.command(message("/start"))
    assert bot.bot.set_my_commands.call_args.kwargs["scope"].chat_id == 10
    assert {"vacancies", "translate", "letter", "saved"} <= {
        c.command for c in bot.bot.set_my_commands.call_args.args[0]
    }
    assert bot.send.call_args.kwargs["reply_markup"].is_persistent
    for n in range(1, 11):
        await pipe.process(vacancy(str(n), title=f"Java разработчик {n}"))
    await pipe.process(vacancy("11", title="Senior Java"))
    await bot.action(action("skip"))
    await bot.command(message("💼 Вакансии"))
    assert "/card 11 " not in bot.send.call_args.args[0]
    await bot.command(message("/search РАЗРАБОТЧИК"))
    assert "/card 10 " in bot.send.call_args.args[0]
    assert all(len(b.callback_data.encode()) <= 64 for b in buttons(bot))
    q = action()
    q.data = buttons(bot)[-1].callback_data
    await bot.action(q)
    assert (
        "/card 2 " in bot.send.call_args.args[0]
        and "/card 1 " not in bot.send.call_args.args[0]
    )
    q.data = buttons(bot)[0].callback_data
    await bot.action(q)
    assert "разработчик 2" in bot.send.call_args.args[0]
    await bot.command(message("/search"))
    assert "/search Java" in bot.send.call_args.args[0]
    await bot.command(message("/track 2 submitted"))
    assert (await bot.details(2))["status"] == "SUBMITTED"


async def test_card_translation_delivery_and_source_buttons(pipe, bot):
    from src.sources.tg_folder import MonitoredChat, TGFolderListener

    pipe.send_card = bot.send_vacancy_card
    tg = TGFolderListener(pipe.c, pipe.process, pipe.db)
    bot.translator.tg = SimpleNamespace(
        translate_post=AsyncMock(
            return_value="Требуется Java-разработчик\n" + "Описание\n" * 75
        )
    )
    msg = SimpleNamespace(
        id=45,
        date=datetime.now(ZoneInfo("UTC")),
        entities=[
            SimpleNamespace(
                url="https://www.linkedin.com/jobs/view/dev-709?tracking=1"
            ),
            SimpleNamespace(url="https://malicious.invalid/"),
        ],
    )
    body = "Java dasturchi kerak\nTalablar: Java\nhttps://hh.uz/vacancy/112?ref=x"
    await tg.consume(MonitoredChat(-100123, "Test", "jobs"), msg, body)
    assert {b.url for b in buttons(bot) if b.url} == {
        "https://www.linkedin.com/jobs/view/709",
        "https://t.me/jobs/45",
        "https://hh.uz/vacancy/112",
    }
    assert "Требуется Java-разработчик" in bot.send.call_args.args[0]
    assert any(b.callback_data == "translate:1:1" for b in buttons(bot))
    await bot.action(action("translate"))
    assert bot.send.call_args.args[0].count("Описание") == 75
    await bot.command(message("/translate 1"))
    bot.translator.tg.translate_post.assert_awaited_once()
    await bot.action(action("description"))
    header, original = bot.send.call_args.args[0].split("\n\n", 1)
    assert original == body
    assert "https://t.me/jobs/45" in header
    assert "https://hh.uz/vacancy/112" in header
    assert "https://www.linkedin.com/jobs/view/709" in header
    assert "malicious" not in header and "?ref" not in header
    await bot.command(message("/letter 1"))
    assert "Здравствуйте!" in bot.send.call_args.args[0]
    await bot.action(action("explain"))
    assert "Стек" in bot.send.call_args.args[0]


async def test_alias_link_after_hh_refresh_and_letter_copy(pipe, bot):
    await pipe.process(vacancy())
    await pipe.process(
        vacancy(
            "post",
            "tg",
            url="https://t.me/c/100/42",
            application_url="https://hh.ru/vacancy/1",
        )
    )
    await bot.command(message("/edit 1 1 Здравствуйте!"))
    await bot.command(message("/card 1"))
    assert {b.url for b in buttons(bot) if b.url} == {
        "https://hh.uz/vacancy/1",
        "https://t.me/c/100/42",
    }
    assert [b.copy_text.text for b in buttons(bot) if b.copy_text] == ["Здравствуйте!"]
    await bot.action(action("description", 2))
    text = bot.send.call_args.args[0]
    assert "https://t.me/c/100/42" in text and "https://hh.uz/vacancy/1" in text
    await bot.action(action("submitted", 1))
    assert (await bot.details(1))["status"] == "PENDING_APPROVAL"
    await bot.action(action("skip", 2))
    await bot.action(action("submitted", 2))
    assert (await bot.details(1))["status"] == "PENDING_APPROVAL"


async def test_help_health_and_no_translation(pipe, bot):
    await pipe.process(vacancy(title="Java dasturchi kerak"))
    await pipe.db.put("source.tg", "HEALTHY last success 2026-01-01T00:30:00+00:00")
    for cmd, expected in [
        ("/settings", "Ташкент"),
        ("/sources", "05:30"),
        ("/menu", "Job Hunter"),
        ("/help", "/letter"),
        ("/sync_folder", "выключено"),
        ("/card 1", "недоступен"),
        ("/translate 1", "недоступен"),
    ]:
        await bot.command(message(cmd))
        assert expected in bot.send.call_args.args[0]


async def test_skip_during_translation_drops_obsolete_card(pipe, bot):
    async def skip(_):
        await pipe.db.update_status(1, "skipped")
        return "Ищем разработчика"

    bot.translator.russian = skip
    pipe.send_card = bot.send_vacancy_card
    await pipe.process(vacancy(source="tg", title="Java dasturchi kerak"))
    bot.send.assert_not_called()
    assert (await pipe.db.one("SELECT delivery FROM workflow"))[0] == "idle"


async def test_linkedin_mail_to_owner_card(pipe, bot):
    from src.sources.linkedin_alerts import parse_mail

    pipe.send_card = bot.send_vacancy_card
    (job,) = parse_mail(
        b"Content-Type: text/plain\n\nJunior Java Developer\nABC\nTashkent\nhttps://www.linkedin.com/jobs/view/5123?tracking=1"
    )
    await pipe.process(job)
    assert [b.url for b in buttons(bot) if b.url] == [
        "https://www.linkedin.com/jobs/view/5123"
    ]
    assert "ABC" in bot.send.call_args.args[0]
    assert "Hello" in bot.send.call_args.args[0]


async def test_copy_button_has_exact_saved_letter_no_callback(pipe, bot):
    pipe.send_card = bot.send_vacancy_card
    v = await pipe.process(vacancy())
    (btn,) = [b for b in buttons(bot) if "Получить письмо" in b.text]
    assert btn.model_dump(exclude_none=True) == {
        "text": "📋 Получить письмо",
        "copy_text": {"text": v.cover_letter},
    }
    assert not any((b.callback_data or "").startswith("review:") for b in buttons(bot))
    assert len(v.cover_letter.encode("utf-16-le")) <= 512
    bot.send.assert_awaited_once()
    await bot.action(action("regenerate"))
    new = (await bot.details(1))["content"]
    assert new != v.cover_letter
    assert [b.copy_text.text for b in buttons(bot)] == [new]
    assert new not in bot.send.call_args.args[0]
    await bot.command(message("/edit 1 2 Привет! <Java> & Go\nВторая строка"))
    assert [b.copy_text.text for b in buttons(bot)] == [
        "Привет! <Java> & Go\nВторая строка"
    ]
    await bot.command(message("/card 1"))
    assert [b.copy_text.text for b in buttons(bot) if b.copy_text] == [
        "Привет! <Java> & Go\nВторая строка"
    ]
    assert "&lt;Java&gt; &amp;" in bot.send.call_args.args[0]


@pytest.mark.parametrize(
    "letter", ["я" * 256, "Я" * 255 + "🙂" + "B" * 256, "Z" * 2500]
)
async def test_old_or_owner_letter_preserved(pipe, bot, letter):
    await pipe.process(vacancy())
    await bot.command(message("/edit 1 1 " + letter))
    await bot.command(message("/card 1"))
    copy = [b for b in buttons(bot) if b.copy_text]
    assert all(
        not b.callback_data and 0 < len(b.copy_text.text.encode("utf-16-le")) <= 512
        for b in copy
    )
    assert "".join(b.copy_text.text for b in copy) == letter
    if len(letter) == 256:
        assert len(copy) == 1 and "Получить письмо" in copy[0].text
    else:
        assert len(copy) > 1 and "часть 1/" in copy[0].text
        assert "/letter 1" in bot.send.call_args.args[0]


async def test_linked_telegram_recipient_and_private_post(pipe, bot):
    from src.sources.tg_folder import MonitoredChat, TGFolderListener

    pipe.send_card = bot.send_vacancy_card
    tg = TGFolderListener(pipe.c, pipe.process, pipe.db)
    prefix = "  💼 Junior Java Developer\nJava, Spring Boot\n📩 Резюме отправлять "
    original = prefix + "сюда\nДля рекламы @advertising\n<b>not HTML</b>"
    msg = SimpleNamespace(
        id=89,
        date=datetime.now(ZoneInfo("UTC")),
        raw_text=original,
        entities=[
            SimpleNamespace(
                url="https://t.me/talent_team",
                offset=len(prefix.encode("utf-16-le")) // 2,
                length=4,
            )
        ],
    )
    await tg.consume(MonitoredChat(-100443, "Jobs"), msg, original.strip())
    card = bot.send.call_args.args[0]
    assert '<a href="https://t.me/talent_team">@talent_team</a>' in card
    assert "@advertising" not in card
    assert any(b.url == "https://t.me/c/443/89" for b in buttons(bot))
    await bot.action(action("description"))
    text = bot.send.call_args.args[0]
    assert text.endswith(original.strip())
    assert "https://t.me/c/443/89" in text and "@talent_team" in text
    assert "parse_mode" not in bot.send.call_args.kwargs


async def test_old_record_still_shows_original_contacts_without_resending(pipe, bot):
    pipe.send_card = bot.send_vacancy_card
    v = vacancy(
        source="tg",
        url="https://t.me/devjobs/21",
        raw_text="Java\nМой стек: Java\nОтклик: @talent_team",
    )
    await pipe.process(v)
    await pipe.db.conn.execute("UPDATE workflow SET raw=json_remove(raw,'$.contacts')")
    await pipe.process(v)
    bot.send.assert_awaited_once()
    await bot.command(message("/card 1"))
    assert "@talent_team" in bot.send.call_args.args[0]
    denied = action("description")
    denied.from_user.id = 9
    bot.send.reset_mock()
    await bot.action(denied)
    denied.answer.assert_awaited_once_with("Нет доступа")
    bot.send.assert_not_awaited()


async def test_legacy_keyboard_upgrades_in_place_only_for_owner_and_current_version(
    pipe, bot
):
    from aiogram.types import Message

    v = await pipe.process(vacancy())
    bot.bot.edit_message_reply_markup = AsyncMock()
    q = action("review")
    q.message = Message.model_validate(
        {
            "message_id": 123,
            "date": 1,
            "chat": {"id": 10, "type": "private"},
            "reply_markup": {
                "inline_keyboard": [
                    [{"text": "Описание", "callback_data": "description:1:1"}],
                    [
                        {"text": "Получить письмо", "callback_data": "review:1:1"},
                        {"text": "Копировать", "copy_text": {"text": "old"}},
                    ],
                ]
            },
        }
    )
    q.from_user.id = 100
    await bot.action(q)
    q.from_user.id = 10
    q.data = "review:1:2"
    await bot.action(q)
    bot.bot.edit_message_reply_markup.assert_not_called()
    q.data = "review:1:1"
    await bot.action(q)
    kwargs = bot.bot.edit_message_reply_markup.call_args.kwargs
    assert (kwargs["chat_id"], kwargs["message_id"]) == (10, 123)
    first, second = kwargs["reply_markup"].inline_keyboard
    assert first[0].callback_data == "description:1:1"
    assert len(second) == 1 and second[0].copy_text.text == v.cover_letter
    bot.bot.edit_message_reply_markup.side_effect = TimeoutError
    await bot.action(q)
    assert "/card 1" in q.answer.call_args.args[0]
    bot.send.assert_not_called()


async def test_channel_report_owner_only(pipe, bot):
    from datetime import UTC

    from src.sources.tg_folder import HistoryCheck, MonitoredChat, TGFolderListener

    pipe.c.tg_api_id = 1
    pipe.c.tg_api_hash = "test"
    bot.tg = TGFolderListener(pipe.c, pipe.enqueue, pipe.db)
    bot.tg.authorized = True
    bot.tg._monitored_chats = {-i: MonitoredChat(-i, f"Jobs {i}") for i in range(1, 4)}
    bot.tg.checks = {
        -1: HistoryCheck(datetime.now(UTC), 0),
        -2: HistoryCheck(datetime.now(UTC), 0, "ChannelPrivateError"),
    }
    await bot.command(message("/channels", user=11))
    bot.send.assert_not_awaited()
    await bot.command(message("/channels"))
    report = bot.send.await_args.args[0]
    assert "Успешно · 1 · Ошибок · 1 · В очереди · 1" in report
    assert "Jobs 1" in report and "+0" in report and "ChannelPrivateError" in report
    pipe.c.tg_backfill = 0
    await bot.command(message("/channels"))
    assert "отключена" in bot.send.await_args.args[0]
