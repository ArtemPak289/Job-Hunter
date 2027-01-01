import asyncio
import csv
import io
import json
from datetime import datetime

import httpx
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.types import InlineKeyboardButton as Button

from src.cover_letter import detect_language
from src.listings import uzbek
from src.matching import digest
from src.models import RawVacancy
from src.presentation import (
    COMMANDS,
    HELP,
    MENU,
    SOURCES,
    STAGES,
    WELCOME,
    card,
    chunks,
    clip,
    description,
    explanation,
    letter_buttons,
    local_label,
    local_time,
    main_menu,
)
from src.presentation import build_vacancy_keyboard as build_vacancy_keyboard
from src.reporting import activity, timeline
from src.translation import Translator


def authorized(owner, user, chat):
    return bool(owner and owner == user == chat and owner > 0)


class JobRadarBot:
    def __init__(self, pipeline, tg, *, refresh=None):
        self.refresh = refresh
        self.p = pipeline
        self.db = pipeline.db
        self.apps = pipeline.apps
        self.c = pipeline.c
        self.tg = tg
        self.translator = Translator(self.db, self.c, tg, pipeline.gen.provider)
        self.bot = Bot(self.c.bot_token)
        self.dp = Dispatcher()
        self.dp.message.register(self.command)
        self.dp.callback_query.register(self.action)
        self.lock = asyncio.Lock()
        self.regenerating: set[int] = set()

    async def send(self, text, **kwargs):
        async with self.lock:
            parts = [text] if kwargs.get("parse_mode") == "HTML" else list(chunks(text))
            msg = None
            for index, part in enumerate(parts):
                msg = await self.bot.send_message(
                    self.c.my_chat_id,
                    part,
                    disable_web_page_preview=True,
                    **(kwargs if index == len(parts) - 1 else {}),
                )
                await asyncio.sleep(1)
            return msg

    async def details(self, i):
        return await self.db.one(
            """SELECT raw,evaluation,revision,a.status,provider,content,phase,w.error,a.stage FROM workflow w
        LEFT JOIN applications a USING(id) LEFT JOIN letters USING(id,revision) WHERE w.id=?""",
            i,
        )

    async def register_menu(self):
        try:
            await self.bot.set_my_commands(
                [
                    BotCommand(command=key, description=label)
                    for key, label in COMMANDS.items()
                ],
                scope=BotCommandScopeChat(chat_id=self.c.my_chat_id),
            )
        except (TelegramAPIError, TimeoutError) as exc:
            # Keep polling if the owner has not yet started the private chat.
            await self.db.put("menu_error", type(exc).__name__)
        else:
            await self.db.put("menu_error", "")

    async def source_urls(self, i: int, raw: RawVacancy):
        urls = [raw.url, raw.application_url, *raw.post_links]
        urls.extend(
            row[0]
            for row in await self.db.rows(
                "SELECT original_url FROM aliases WHERE id=? ORDER BY discovered DESC",
                i,
            )
        )
        return urls

    async def send_vacancy_card(self, v, source_name=None):
        r = await self.details(v.id)
        if not r:
            return await self.send(f"Архив · #{v.id} {v.title}")
        m = json.loads(r["evaluation"] or "{}")
        raw = RawVacancy(**json.loads(r["raw"]))
        editable = (
            r["phase"] == "done"
            and r["status"] in {"PENDING_APPROVAL", "APPROVED"}
            and self.c.app_mode != "discover"
            and v.status not in {"skipped", "applied"}
        )
        urls = await self.source_urls(v.id, raw)
        translation = None
        if self.c.app_mode != "discover" and uzbek(raw.title + "\n" + raw.raw_text):
            translation = await self.translator.russian(raw)
            # An edit, skip or manual confirmation can arrive during translation.
            if source_name is not None and not await self.db.one(
                """SELECT 1 FROM workflow w JOIN applications a USING(id)
                   WHERE id=? AND phase='done' AND delivery='sending' AND revision=?
                   AND a.status IN ('PENDING_APPROVAL','APPROVED')""",
                v.id,
                r["revision"],
            ):
                return None
        markup = build_vacancy_keyboard(
            v,
            revision=r["revision"],
            editable=editable,
            urls=urls,
            show_translation=translation is not None,
            letter=r["content"],
            can_track=editable or r["status"] == "REQUIRES_MANUAL_ACTION",
        )
        text = card(
            v,
            raw,
            m,
            r,
            self.c.app_timezone,
            translation,
            any(b.url for b in markup.inline_keyboard[0]),
        )
        return await self.send(text, parse_mode="HTML", reply_markup=markup)

    async def translation(self, r):
        if self.c.app_mode == "discover":
            return await self.send("В режиме сбора перевод выключен.")
        result = await self.translator.russian(RawVacancy(**json.loads(r["raw"])))
        if result:
            return await self.send(
                "🇷🇺 Машинный перевод · сверь условия с оригиналом\n\n" + result
            )
        return await self.send(
            (await self.db.value("translation") or "Перевод недоступен")
            + ". Оригинал доступен в карточке."
        )

    async def listings(self, cmd: str, arg: str = "", page: int = 0):
        if (
            cmd not in {"/vacancies", "/search", "/today", "/applications", "/saved"}
            or not 0 <= page <= 999999
        ):
            return
        if cmd == "/search" and not arg:
            return await self.send(
                "Выбери технологию или напиши должность или компанию, например /search Java",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            Button(text=name, callback_data=f"list:/search:0:{name}")
                            for name in ("Java", "Go", "Spring")
                        ],
                        [
                            Button(text=name, callback_data=f"list:/search:0:{name}")
                            for name in ("Junior", "Стаж", "Intern")
                        ],
                    ]
                ),
            )
        if len(arg.encode()) > 36:
            return await self.send("Сократи запрос до 36 байт, например /search Java")
        rows = await self.db.rows(
            """SELECT v.id,v.title,w.evaluation->>'score' score,coalesce(stage,a.status,'') progress
               FROM vacancies v JOIN workflow w USING(id) LEFT JOIN applications a USING(id)
               WHERE (?1='' OR instr(casefold(v.title||' '||v.company),?1)>0)
               AND CASE ?2
               WHEN '/applications' THEN a.submitted IS NOT NULL OR a.status IN ('UNKNOWN','REQUIRES_MANUAL_ACTION','ALREADY_APPLIED','FAILED')
                    OR (w.phase='done' AND a.status IN ('PENDING_APPROVAL','APPROVED') AND v.status!='skipped')
               WHEN '/saved' THEN v.status='saved'
               ELSE w.phase='done' AND w.evaluation->>'score'>=60
                    AND v.status IN ('new','saved','send_failed')
                    AND a.status IN ('PENDING_APPROVAL','APPROVED')
                    AND (?2!='/today' OR unixepoch(v.created_at)>=?3)
                    AND coalesce(unixepoch(w.raw->>'published'),unixepoch())>=unixepoch()-?4
               END
               ORDER BY v.id DESC LIMIT 9 OFFSET ?5""",
            arg.casefold(),
            cmd,
            self.apps.midnight(),
            self.c.vacancy_max_age_hours * 3600,
            page * 8,
        )
        if not rows:
            return await self.send(
                "Здесь пока пусто. Проверь /sources или открой /vacancies."
            )
        lines = [f"💼 {COMMANDS[cmd[1:]]} · стр. {page + 1}"]
        buttons = []
        for row in rows[:8]:
            title = clip(row["title"], 65)
            detail = (
                STAGES.get(row["progress"], "")
                if cmd == "/applications"
                else f"{row['score'] or 0}/100"
            )
            lines.append(f"\n/card {row['id']} · {detail}\n{title}")
            buttons.append(
                [
                    Button(
                        text=f"#{row['id']} · {clip(title, 38)}",
                        callback_data=f"open:{row['id']}",
                    )
                ]
            )
        nav = []
        for target, label in [(page - 1, "← Назад"), (page + 1, "Ещё →")]:
            if target >= 0 and (target < page or len(rows) > 8):
                nav.append(
                    Button(text=label, callback_data=f"list:{cmd}:{target}:{arg}")
                )
        if nav:
            buttons.append(nav)
        return await self.send(
            "\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
        )

    async def action(self, q: CallbackQuery):
        if not q.message or not authorized(
            self.c.my_chat_id, q.from_user.id, q.message.chat.id
        ):
            return await q.answer("Нет доступа")
        try:
            data = q.data or ""
            if data.startswith("open:"):
                index = int(data[5:])
                if not 0 < index < 2**63:
                    return await q.answer("Неверный номер")
                await q.answer()
                vacancy = await self.db.get_vacancy(index)
                if vacancy:
                    return await self.send_vacancy_card(vacancy)
                return await self.send("Вакансия не найдена")
            if data.startswith("list:"):
                _, cmd, page, arg = data.split(":", 3)
                page_number = int(page)
                await q.answer()
                return await self.listings(cmd, arg, page_number)
            action, key, rev = data.split(":")
            i, n = int(key), int(rev)
        except ValueError:
            return await q.answer("Неверная кнопка")
        if self.c.app_mode == "discover" or not 0 < i < 2**63:
            return await q.answer("Недоступно")
        r = await self.details(i)
        if not r or (r["revision"] or 0) != n:
            return await q.answer("Карточка устарела")
        if action == "review":
            return await self.upgrade_copy_button(q, i, r["content"])
        await q.answer()
        if action == "description":
            raw = RawVacancy(**json.loads(r["raw"]))
            return await self.send(description(raw, await self.source_urls(i, raw)))
        if action == "translate":
            return await self.translation(r)
        if action == "explain":
            return await self.send(explanation(json.loads(r["evaluation"] or "{}")))
        if not n:
            return
        if action == "confirm":
            return await self.send(
                f"Ты уже отправил отклик по вакансии #{i}? Эта кнопка только обновит историю.",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            Button(
                                text="Да, уже отправил",
                                callback_data=f"submitted:{i}:{n}",
                            ),
                            Button(text="Назад", callback_data=f"open:{i}"),
                        ]
                    ]
                ),
            )
        if action == "submitted":
            ok = await self.apps.record_manual(i, n)
            return await self.send(
                "✅ Отклик записан" if ok else "Уже отмечено или карточка устарела"
            )
        if await self.db.value("paused") == "1":
            return await self.send("На паузе. Продолжить — /resume.")
        if action in {"apply", "regenerate", "edit"} and r["phase"] != "done":
            return await self.send("Вакансия изменилась. Открой свежую карточку.")
        # Legacy keyboards can only request a manual handoff. No connector.
        if action == "apply":
            if r["status"] not in {"PENDING_APPROVAL", "APPROVED"}:
                return await self.send(
                    "Уже есть запись • " + r["status"] + ". Проверь историю."
                )
            if self.refresh:
                try:
                    if not await self.refresh(i):
                        return await self.send("Условия изменились. Проверь оригинал.")
                except (
                    httpx.HTTPError,
                    TimeoutError,
                    PermissionError,
                    ValueError,
                    TypeError,
                    AttributeError,
                ):
                    return await self.send("Не удалось проверить вакансию. Открой HH.")
            await self.apps.approve(i, n)
            outcome = await self.apps.apply(i, n)
            if outcome != "REQUIRES_MANUAL_ACTION":
                return await self.send(outcome)
            return await self.send(
                outcome
                + " • Ничего не отправлено. Откликнись самостоятельно и затем укажи /track "
                + key
                + " submitted"
            )
        if action in {"save", "skip"}:
            result = await self.db.one(
                """UPDATE vacancies SET status=? WHERE id=?
                AND status IN ('saved','new','send_failed','skipped')
                AND EXISTS(SELECT 1 FROM applications WHERE id=? AND revision=?
                  AND status IN ('PENDING_APPROVAL','APPROVED'))
                AND NOT EXISTS(SELECT 1 FROM state WHERE name='paused' AND value='1')
                RETURNING id""",
                "saved" if action == "save" else "skipped",
                i,
                i,
                n,
            )
            if not result:
                return await self.send("Карточка устарела или закрыта")
            return await self.send(
                "⭐ Сохранено в /saved" if action == "save" else "Пропущено"
            )
        if action == "edit":
            return await self.send(
                f"Скопируй команду и замени текст письма целиком.\n\n/edit {i} {n} Новый текст письма"
            )
        if action == "regenerate":
            if i in self.regenerating or r["status"] not in {
                "PENDING_APPROVAL",
                "APPROVED",
            }:
                return
            self.regenerating.add(i)
            try:
                letter = await self.p.gen.compose(
                    RawVacancy(**json.loads(r["raw"])),
                    json.loads(r["evaluation"] or '{"matched":[]}'),
                    self.db,
                    self.c,
                    True,
                )
                if await self.apps.revise(i, n, letter):
                    await self.letter_updated(i, n + 1, letter[0])
                else:
                    await self.send("Карточка устарела или закрыта")

            finally:
                self.regenerating.discard(i)

    async def upgrade_copy_button(self, q: CallbackQuery, i: int, content: str):
        # A legacy callback cannot access the clipboard. Replace its old row
        # in place so the next tap is handled entirely by the Telegram client.
        msg = q.message
        if content and isinstance(msg, Message) and msg.reply_markup:
            rows = list(msg.reply_markup.inline_keyboard)
            for index, row in enumerate(rows):
                if any(button.callback_data == q.data for button in row):
                    rows[index : index + 1] = letter_buttons(content)
                    try:
                        async with asyncio.timeout(4):
                            await self.bot.edit_message_reply_markup(
                                chat_id=self.c.my_chat_id,
                                message_id=msg.message_id,
                                reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
                            )
                    except (TelegramAPIError, TimeoutError):
                        break
                    return await q.answer(
                        "Кнопка обновлена. Нажми ещё раз для копирования."
                    )
        return await q.answer(
            f"Открой /card {i} для копирования письма.",
            show_alert=True,
        )

    async def letter_updated(self, i: int, version: int, content: str):
        await self.send(
            f"Письмо обновлено · v{version} · /card {i}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=letter_buttons(content)),
        )

    async def stats(self, since: float = 0) -> str:
        return await activity(self.db, self.c, since) + "\n" + await self.health()

    async def digest(self, now: datetime) -> None:
        day = now.date().isoformat()
        if (
            self.c.app_mode == "discover"
            or now.hour < 9
            or await self.db.value("paused") == "1"
        ):
            return
        if await self.db.value("digest") == day:
            return
        previous = float(await self.db.value("digest_at", str(now.timestamp() - 86400)))
        await self.send(await self.stats(previous))
        await self.db.conn.execute(
            """INSERT OR REPLACE INTO state VALUES('digest_at',?),('digest',?)""",
            (str(int(now.timestamp()) + 1), day),
        )

    def channel_report(self):
        if not self.tg.authorized:
            return "Нет подключения к Telegram. Проверь /sources."
        chats = self.tg.monitored_chats
        rows = []
        ok = errors = 0
        for chat in chats:
            name = " ".join(chat.title.split())[:55]
            if chat.metadata_error:
                name += f" (нет названия · {chat.metadata_error})"
            check = self.tg.checks.get(chat.chat_id)
            if not self.c.tg_backfill:
                rows.append(f"📡 {name}")
            elif check is None:
                rows.append(f"⏳ {name} · ожидает проверки")
            else:
                stamp = local_time(check.at.isoformat(), self.c.app_timezone)
                if check.error:
                    errors += 1
                    rows.append(f"⚠️ {name} · {stamp} · {check.error}")
                else:
                    ok += 1
                    rows.append(f"✅ {name} · {stamp} · +{check.posts}")
        header = [f"Каналов и групп · {len(chats)}"]
        if self.c.tg_backfill:
            header.extend(
                [
                    f"Успешно · {ok} · Ошибок · {errors} · В очереди · {len(chats) - ok - errors}",
                    "Последняя проверка истории каждого чата. +N — сообщений до фильтра вакансий.",
                ]
            )
        else:
            header.append("Только новые события. Проверка истории отключена.")
        return "\n".join([*header, "", *rows, "", "/sync_folder · /sources"])

    async def health(self):
        labels = {
            "HEALTHY": "🟢 работает",
            "DISABLED": "⚪ выключен",
            "AUTH_REQUIRED": "🔑 проверь доступ",
            "RATE_LIMITED": "🕒 лимит запросов",
            "DEGRADED": "🟡 есть ошибки",
            "UNAVAILABLE": "🔴 нет связи",
        }
        lines = ["📡 Источники и сервисы"]
        for key, value in await self.db.rows(
            "SELECT * FROM state WHERE name LIKE 'source.%' ORDER BY name"
        ):
            name = key.removeprefix("source.")
            state, *parts = value.split()
            stamp = local_time(parts[-1], self.c.app_timezone) if parts else ""
            suffix = f" · {stamp}" if stamp and stamp != "дата неизвестна" else ""
            lines.append(
                f"{SOURCES.get(name, name)} · {labels.get(state, state)}{suffix}"
            )
        if self.tg and self.c.tg_enabled:
            lines.append(f"Каналов и групп · {self.tg.monitored_count} · /channels")
        if self.c.icloud_enabled:
            mail = await self.db.value("icloud:last_result", "Ожидаю первую проверку")
            lines.append("📬 iCloud · " + mail)
        if self.c.apple_mail_enabled:
            mail = await self.db.value(
                "apple_mail:last_result", "Ожидаю первую проверку"
            )
            lines.append("📬 Apple Mail · " + mail)
        if last := await self.db.value("translation"):
            lines.append("🇷🇺 " + last)
        if await self.db.value("menu_error"):
            lines.append("Команды не установлены. Повтори /menu.")
        return "\n".join(lines)

    async def command(self, msg: Message):
        if not msg.from_user or not authorized(
            self.c.my_chat_id, msg.from_user.id, msg.chat.id
        ):
            return
        text = (msg.text or "").strip()
        cmd, _, arg = MENU.get(text, text).partition(" ")
        arg = arg.strip()
        cmd = cmd.split("@")[0]
        if cmd in {"/start", "/menu"}:
            if await self.db.value("menu_error"):
                await self.register_menu()
            return await self.send(WELCOME, reply_markup=main_menu())
        if cmd in {"/pause", "/resume"}:
            await self.db.put("paused", "1" if cmd == "/pause" else "0")
        if cmd == "/settings":
            return await self.send(
                f"⚙️ Job Hunter · только ручные отклики\n"
                f"📍 {local_label(self.c.candidate_cities[0])} · переезд {'разрешён' if self.c.allow_relocation else 'исключён'}\n"
                f"Вакансии до {self.c.vacancy_max_age_hours} ч · от 60 баллов\n"
                f"Модель · {self.c.llm_provider if self.p.gen.provider else 'выключена'} · лимит {self.c.request_limit} в день\n"
                f"Перевод через модель · {'включён' if self.c.translate_uz_with_llm and self.p.gen.provider else 'выключен'}\n"
                f"Сводка · 09:00 {self.c.app_timezone}\n\n/sources · /sync_folder · /pause · /resume"
            )
        if cmd in {"/pause", "/resume", "/status"}:
            state = (
                "⏸ Рекомендации на паузе. Сбор продолжается. /resume"
                if await self.db.value("paused") == "1"
                else "🟢 Рекомендации включены"
            )
            if self.c.app_mode == "discover":
                state = "Только сбор вакансий"
            return await self.send(
                state + " · Отклики вручную\n\n" + await self.stats()
            )
        if cmd == "/sources":
            return await self.send(await self.health())
        if cmd == "/stats":
            return await self.send(await self.stats())
        if cmd in {"/sync_folder", "/channels"}:
            if not self.tg or not self.c.tg_enabled:
                return await self.send("Чтение Telegram выключено.")
            if cmd == "/channels":
                return await self.send(self.channel_report())
            try:
                async with asyncio.timeout(self.c.request_timeout):
                    count = len(await self.tg.sync_folder())
            except Exception as exc:
                return await self.send(
                    f"Не удалось обновить папку · {type(exc).__name__}"
                )
            return await self.send(f"Каналов и чатов в списке · {count} · /channels")
        if cmd == "/export":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["id", "source", "status", "stage", "submitted"])
            writer.writerows(
                await self.db.rows(
                    "SELECT id,source,a.status,stage,submitted FROM vacancies JOIN applications a USING(id)"
                )
            )
            return await msg.answer_document(
                BufferedInputFile(buf.getvalue().encode(), filename="tracker.csv")
            )
        if cmd in {"/card", "/history", "/track", "/edit", "/translate", "/letter"}:
            try:
                key, *args = arg.split(maxsplit=2)
                i = int(key)
                v = await self.db.get_vacancy(i)
                if not v:
                    return await self.send("Вакансия не найдена")
                if cmd == "/history":
                    return await self.send(
                        await timeline(self.db, i, self.c.app_timezone)
                    )
                if cmd == "/card":
                    return await self.send_vacancy_card(v)
                if cmd == "/translate":
                    record = await self.details(i)
                    if record:
                        return await self.translation(record)
                    return await self.send("Описание недоступно")
                if cmd == "/letter":
                    return await self.send(v.cover_letter or "Письмо ещё не готово")
                if cmd == "/track" and args and args[0] == "submitted":
                    record = await self.details(i)
                    ok = bool(
                        record and await self.apps.record_manual(i, record["revision"])
                    )
                    if not ok:
                        ok = await self.apps.track(i, "submitted")
                elif cmd == "/track":
                    ok = await self.apps.track(i, args[0])
                else:
                    revision, body = args
                    ok = await self.apps.revise(
                        i,
                        int(revision),
                        [
                            body,
                            detect_language("", body),
                            "owner",
                            "",
                            "manual",
                            digest(self.p.gen.load_profile()),
                        ],
                    )
                    if ok:
                        return await self.letter_updated(i, int(revision) + 1, body)
                return await self.send(
                    "Готово" if ok else "Проверь номер, версию и статус"
                )
            except (ValueError, IndexError, OverflowError):
                return await self.send(HELP)
        if cmd in {"/search", "/today", "/vacancies", "/saved", "/applications"}:
            return await self.listings(cmd, arg)
        await self.send(HELP, reply_markup=main_menu())
