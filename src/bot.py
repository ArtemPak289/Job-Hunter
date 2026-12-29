from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from src.config import Settings
from src.cover_letter import CoverLetterGenerator, extract_requirements_summary
from src.db import Database
from src.models import VacancyRecord, VacancySource, VacancyStatus

if TYPE_CHECKING:
    from src.appliers.hh_playwright import HHPlaywrightApplier
    from src.sources.hh_poller import HHPoller
    from src.sources.tg_folder import TGFolderListener

logger = logging.getLogger(__name__)

_TELEGRAM_MSG_LIMIT = 4096


class VacancyCallback(CallbackData, prefix="vac"):
    action: str  # "apply" | "regen" | "skip"
    vacancy_id: int


def _is_safe_http_url(url: str | None) -> bool:
    return bool(url and (url.startswith("https://") or url.startswith("http://")))


def format_vacancy_card(
    vacancy: VacancyRecord,
    *,
    source_name: str | None = None,
    status_note: str | None = None,
) -> str:
    if vacancy.source == VacancySource.HH:
        source_label = "hh.uz"
    else:
        source_label = f"Telegram · {html.escape(source_name)}" if source_name else "Telegram"

    lines: list[str] = [f"📌 <b>{source_label}</b>"]

    if vacancy.status == VacancyStatus.APPLIED:
        lines.append("✅ <b>Отклик отправлен</b>")
    if status_note:
        lines.append(f"<i>{html.escape(status_note)}</i>")

    lines.append(f"<b>{html.escape(vacancy.title)}</b>")
    if vacancy.company:
        lines.append(f"🏢 {html.escape(vacancy.company)}")
    if vacancy.salary:
        lines.append(f"💰 {html.escape(vacancy.salary)}")
    if vacancy.has_test:
        lines.append("⚠️ <b>Есть тест</b>")

    summary = extract_requirements_summary(vacancy.raw_text, max_len=420)
    if summary:
        lines.append("")
        lines.append(f"<b>Кратко:</b>\n{html.escape(summary)}")

    cover_escaped = html.escape(vacancy.cover_letter or "")
    lines.append("")
    lines.append("<b>Сопроводительное (тап для копирования):</b>")
    letter_block = f"<code>{cover_escaped}</code>"
    lines.append(letter_block)

    text = "\n".join(lines)
    if len(text) <= _TELEGRAM_MSG_LIMIT:
        return text

    # Trim summary first to fit inside Telegram's 4096-character limit
    overflow = len(text) - _TELEGRAM_MSG_LIMIT + 40
    if summary and overflow < len(summary):
        trimmed_summary = summary[: max(40, len(summary) - overflow)].rstrip() + "…"
        lines_no_summary = [
            ln if not ln.startswith("<b>Кратко:</b>") else f"<b>Кратко:</b>\n{html.escape(trimmed_summary)}"
            for ln in lines
        ]
        text = "\n".join(lines_no_summary)
    if len(text) > _TELEGRAM_MSG_LIMIT:
        text = text[: _TELEGRAM_MSG_LIMIT - 20] + "…"
    return text


def format_collapsed_card(vacancy: VacancyRecord) -> str:
    title = html.escape(vacancy.title)
    if vacancy.company:
        return f"❌ <i>Пропущено:</i> <b>{title}</b> — {html.escape(vacancy.company)}"
    return f"❌ <i>Пропущено:</i> <b>{title}</b>"


def build_vacancy_keyboard(
    vacancy: VacancyRecord,
    *,
    can_auto_apply: bool,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    if vacancy.status == VacancyStatus.NEW:
        if vacancy.source == VacancySource.HH and not vacancy.has_test and can_auto_apply:
            builder.button(
                text="🚀 Откликнуться на hh",
                callback_data=VacancyCallback(action="apply", vacancy_id=vacancy.id),
            )
        builder.button(
            text="🔄 Перегенерировать письмо",
            callback_data=VacancyCallback(action="regen", vacancy_id=vacancy.id),
        )
        builder.button(
            text="❌ Пропустить",
            callback_data=VacancyCallback(action="skip", vacancy_id=vacancy.id),
        )

    if _is_safe_http_url(vacancy.url):
        builder.button(text="🔗 Открыть", url=vacancy.url)

    # Compact layout: 1 button per row for action buttons, keeps labels readable on mobile
    builder.adjust(1)
    return builder.as_markup()


def _format_poll_time(dt: datetime | None) -> str:
    if dt is None:
        return "ещё не выполнялся"
    local_dt = dt.astimezone() if dt.tzinfo else dt.replace(tzinfo=timezone.utc).astimezone()
    return local_dt.strftime("%Y-%m-%d %H:%M:%S")


class JobRadarBot:
    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        cover_letter_gen: CoverLetterGenerator,
        hh_poller: HHPoller | None = None,
        hh_applier: HHPlaywrightApplier | None = None,
        tg_listener: TGFolderListener | None = None,
    ) -> None:
        if not settings.bot_token.strip():
            raise ValueError("BOT_TOKEN is required to start JobRadarBot.")

        self.settings = settings
        self.db = db
        self.cover_letter_gen = cover_letter_gen
        self.hh_poller = hh_poller
        self.hh_applier = hh_applier
        self.tg_listener = tg_listener

        self.bot = Bot(
            token=settings.bot_token.strip(),
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        self._send_lock = asyncio.Lock()
        self._last_send_at: float = 0.0
        self.dp = Dispatcher()
        self.router = Router(name="job_radar")
        self._register_handlers()
        self.dp.include_router(self.router)

    def _is_authorized(self, chat_id: int | None) -> bool:
        if self.settings.my_chat_id is None:
            return False
        return chat_id == self.settings.my_chat_id

    def _can_auto_apply(self) -> bool:
        return self.hh_applier is not None and self.hh_applier.is_available()

    def _register_handlers(self) -> None:
        self.router.message.register(self.cmd_start, Command("start", "help"))
        self.router.message.register(self.cmd_status, Command("status"))
        self.router.message.register(self.cmd_sync_folder, Command("sync_folder"))
        self.router.callback_query.register(
            self.on_vacancy_action,
            VacancyCallback.filter(F.action.in_({"apply", "regen", "skip"})),
        )

    async def cmd_start(self, message: Message) -> None:
        chat_id = message.chat.id
        if self.settings.my_chat_id is None:
            await message.answer(
                "Привет! Бот запущен.\n"
                f"Ваш реальный <code>message.chat.id</code>: <code>{chat_id}</code>\n"
                "Добавьте его как <code>MY_CHAT_ID</code> в <code>.env</code> и перезапустите бота."
            )
            return
        if not self._is_authorized(chat_id):
            await message.answer(
                f"Ваш реальный <code>message.chat.id</code>: <code>{chat_id}</code>\n"
                "⚠️ Он не совпадает с <code>MY_CHAT_ID</code> в <code>.env</code>. "
                "Проверьте значение и перезапустите бота."
            )
            return
        await message.answer(
            "🤖 <b>Job Radar активен</b>\n"
            f"Ваш <code>message.chat.id</code>: <code>{chat_id}</code> (совпадает с MY_CHAT_ID ✅)\n\n"
            "Команды:\n"
            "/status — статус источников и статистика вакансий\n"
            f"/sync_folder — перечитать папку <code>{html.escape(self.settings.tg_folder_name)}</code>"
        )

    async def cmd_status(self, message: Message) -> None:
        if not self._is_authorized(message.chat.id):
            return

        stats = await self.db.get_stats()

        # TG folder status
        if self.tg_listener is None or not self.settings.tg_enabled:
            tg_status = "выключен (не заданы TG_API_ID / TG_API_HASH)"
        elif not self.tg_listener.authorized:
            tg_status = "не авторизован (запустите scripts/auth_tg.py)"
        else:
            tg_status = (
                f"активен · каналов/чатов: <b>{self.tg_listener.monitored_count}</b> "
                f"(папка <code>{html.escape(self.settings.tg_folder_name)}</code>)"
            )

        # hh.uz status
        if self.hh_poller is None:
            hh_status = "выключен"
        else:
            last_poll = _format_poll_time(self.hh_poller.last_poll_at)
            mode_map = {
                "api": "public API",
                "html_fallback": "HTML fallback",
                "idle": "ожидает запуска",
            }
            mode_label = mode_map.get(self.hh_poller.last_poll_mode, self.hh_poller.last_poll_mode)
            if self._can_auto_apply():
                apply_label = f"включён (Playwright, {html.escape(self.settings.resolved_hh_state_path.name)})"
            else:
                apply_label = "выключен (нет hh_state.json — ручной режим)"
            err_line = (
                f"\n  Последняя ошибка: <code>{html.escape(self.hh_poller.last_poll_error)}</code>"
                if self.hh_poller.last_poll_error
                else ""
            )
            hh_status = (
                f"последний опрос: <b>{html.escape(last_poll)}</b> "
                f"(+{self.hh_poller.last_poll_found}, режим: <code>{html.escape(mode_label)}</code>)\n"
                f"  Автоотклик: <b>{apply_label}</b>"
                f"{err_line}"
            )

        text = (
            "📊 <b>Статус Job Radar</b>\n\n"
            f"<b>Telegram-папка:</b> {tg_status}\n"
            f"<b>hh.uz:</b> {hh_status}\n"
            f"<b>LLM:</b> <code>{html.escape(self.cover_letter_gen.provider_label)}</code>\n\n"
            "<b>Вакансии в БД:</b>\n"
            f"• Всего: <b>{stats['total']}</b> (TG: {stats['tg']}, hh: {stats['hh']})\n"
            f"• Новые: <b>{stats['new']}</b>\n"
            f"• Отклик отправлен: <b>{stats['applied']}</b>\n"
            f"• Пропущено: <b>{stats['skipped']}</b>\n"
            f"• Ошибка отправки: <b>{stats['send_failed']}</b>"
        )
        await message.answer(text)

    async def cmd_sync_folder(self, message: Message) -> None:
        if not self._is_authorized(message.chat.id):
            return

        if self.tg_listener is None or not self.settings.tg_enabled:
            await message.answer("Telethon не настроен (не заданы TG_API_ID / TG_API_HASH).")
            return
        if not self.tg_listener.authorized:
            await message.answer(
                "Telethon не авторизован. Выполните <code>python scripts/auth_tg.py</code>."
            )
            return

        chats = await self.tg_listener.sync_folder()
        folder = html.escape(self.settings.tg_folder_name)
        if not chats:
            await message.answer(
                f"Папка <code>{folder}</code> не найдена или пуста. Проверьте логи бота."
            )
            return

        preview = "\n".join(f"• {html.escape(chat.display_name)}" for chat in chats[:30])
        suffix = f"\n… и ещё {len(chats) - 30}" if len(chats) > 30 else ""
        await message.answer(
            f"✅ Папка <code>{folder}</code> обновлена: <b>{len(chats)}</b> каналов/чатов\n\n"
            f"{preview}{suffix}"
        )

    async def send_vacancy_card(self, vacancy: VacancyRecord, source_name: str = "") -> Message | None:
        if self.settings.my_chat_id is None:
            logger.warning("MY_CHAT_ID is not set — skipping Telegram card delivery.")
            return None

        can_apply = vacancy.source == VacancySource.HH and self._can_auto_apply()

        text = format_vacancy_card(vacancy, source_name=source_name or None)
        keyboard = build_vacancy_keyboard(vacancy, can_auto_apply=can_apply)
        async with self._send_lock:
            loop = asyncio.get_running_loop()
            min_interval = 1.1
            elapsed = loop.time() - self._last_send_at
            if self._last_send_at > 0 and elapsed < min_interval:
                await asyncio.sleep(min_interval - elapsed)
            try:
                msg = await self.bot.send_message(
                    chat_id=self.settings.my_chat_id,
                    text=text,
                    reply_markup=keyboard,
                    disable_web_page_preview=True,
                )
            except TelegramRetryAfter as exc:
                logger.warning(
                    "Telegram FloodWait (%ss) while sending card id=%d — waiting and retrying once.",
                    exc.retry_after,
                    vacancy.id,
                )
                await asyncio.sleep(exc.retry_after + 1)
                msg = await self.bot.send_message(
                    chat_id=self.settings.my_chat_id,
                    text=text,
                    reply_markup=keyboard,
                    disable_web_page_preview=True,
                )
            self._last_send_at = loop.time()
            return msg

    async def _safe_edit_message(
        self,
        message: Message,
        text: str,
        reply_markup: InlineKeyboardMarkup | None,
    ) -> None:
        try:
            await message.edit_text(
                text=text,
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            raise

    async def on_vacancy_action(
        self,
        callback: CallbackQuery,
        callback_data: VacancyCallback,
    ) -> None:
        if not self._is_authorized(callback.message.chat.id if callback.message else None):
            await callback.answer("Недостаточно прав.", show_alert=True)
            return

        vacancy = await self.db.get_vacancy(callback_data.vacancy_id)
        if vacancy is None:
            await callback.answer("Вакансия не найдена в БД.", show_alert=True)
            return

        action = callback_data.action
        msg = callback.message

        if action == "skip":
            await self.db.update_status(vacancy.id, VacancyStatus.SKIPPED)
            updated = await self.db.get_vacancy(vacancy.id) or vacancy
            if isinstance(msg, Message):
                keyboard = build_vacancy_keyboard(updated, can_auto_apply=False)
                await self._safe_edit_message(msg, format_collapsed_card(updated), keyboard)
            await callback.answer("Помечено как пропущенное.")
            return

        if action == "regen":
            await callback.answer("Перегенерирую письмо…")
            new_letter = await self.cover_letter_gen.generate(
                title=vacancy.title,
                company=vacancy.company,
                raw_text=vacancy.raw_text,
                regenerate=True,
            )
            await self.db.update_cover_letter(vacancy.id, new_letter)
            updated = await self.db.get_vacancy(vacancy.id)
            if updated is not None and isinstance(msg, Message):
                can_apply = updated.source == VacancySource.HH and self._can_auto_apply()
                text = format_vacancy_card(updated)
                keyboard = build_vacancy_keyboard(updated, can_auto_apply=can_apply)
                await self._safe_edit_message(msg, text, keyboard)
            return

        if action == "apply":
            if vacancy.source != VacancySource.HH:
                await callback.answer("Автоотклик доступен только для hh.uz.", show_alert=True)
                return
            if vacancy.has_test:
                await callback.answer("У вакансии есть тест — откликнитесь на сайте.", show_alert=True)
                return
            if not self._can_auto_apply() or self.hh_applier is None:
                await callback.answer(
                    "hh_state.json не найден. Запустите scripts/login_hh.py.",
                    show_alert=True,
                )
                return

            await callback.answer("Запускаю отклик через Playwright…")
            vacancy_url = vacancy.url or f"https://tashkent.hh.uz/vacancy/{vacancy.external_id}"
            result = await self.hh_applier.apply_to_vacancy(
                vacancy_url=vacancy_url,
                cover_letter=vacancy.cover_letter,
            )
            if result.ok:
                await self.db.update_status(vacancy.id, VacancyStatus.APPLIED)
                updated = await self.db.get_vacancy(vacancy.id)
                if updated is not None and isinstance(msg, Message):
                    note = "Уже был отклик ранее" if result.already_applied else None
                    text = format_vacancy_card(updated, status_note=note)
                    keyboard = build_vacancy_keyboard(updated, can_auto_apply=False)
                    await self._safe_edit_message(msg, text, keyboard)
            else:
                if isinstance(msg, Message):
                    await msg.answer(
                        f"⚠️ Не удалось откликнуться на <b>{html.escape(vacancy.title)}</b>:\n"
                        f"{html.escape(result.message)}"
                    )
            return

    async def start_polling(self) -> None:
        logger.info("Starting aiogram bot polling...")
        await self.dp.start_polling(
            self.bot,
            handle_signals=False,
            allowed_updates=self.dp.resolve_used_update_types(),
        )

    async def stop_polling(self) -> None:
        try:
            await self.dp.stop_polling()
        except RuntimeError:
            # Polling may not have been started yet or already stopped
            pass

    async def close(self) -> None:
        await self.bot.session.close()
