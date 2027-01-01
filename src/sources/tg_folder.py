"""Strictly READ-ONLY Telethon listener for a Telegram dialog folder.

SAFETY GUARANTEE:
This module never sends messages, edits or deletes messages, adds reactions,
marks dialogs as read, or joins/leaves chats on the user's personal account.
It only reads dialog filters, resolves peer metadata, and subscribes to
incoming messages (`events.NewMessage(incoming=True)`).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from telethon import TelegramClient, events, utils
from telethon.errors import FloodError, UnauthorizedError
from telethon.tl.functions.messages import GetDialogFiltersRequest, TranslateTextRequest
from telethon.tl.types import (
    Channel,
    Chat,
    DialogFilter,
    InputPeerChannel,
    InputPeerChat,
    PeerChannel,
    PeerChat,
)

from src.config import Settings
from src.contacts import recipient_link
from src.listings import post_reason, role_line
from src.matching import canonical
from src.models import RawVacancy, VacancySource

logger = logging.getLogger(__name__)

VacancyCallback = Callable[[RawVacancy], Awaitable[Any]]

_MARKDOWN_NOISE_RE = re.compile(r"[*_`~]+")
_LEADING_DECOR_RE = re.compile(r"^[\s#🔥🚀💼👨‍💻🧑‍💻📌⚡️📢⭐️✅❗•\-—]+")


class PartialScanError(LookupError):
    """Retry unavailable chats at the regular scan interval."""


@dataclass(slots=True)
class HistoryCheck:
    at: datetime
    posts: int
    error: str = ""


@dataclass(slots=True)
class MonitoredChat:
    chat_id: int  # Telethon marked chat_id (matches event.chat_id)
    title: str
    username: str | None = None
    is_channel: bool = True
    peer: Any = field(default=None, repr=False)
    metadata_error: str = ""

    @property
    def display_name(self) -> str:
        if self.username:
            return f"{self.title} (@{self.username})"
        return self.title


def extract_filter_title(dialog_filter: Any) -> str | None:
    """Extract plain folder title from DialogFilter.title (str or TextWithEntities)."""
    raw_title = getattr(dialog_filter, "title", None)
    if raw_title is None:
        return None
    if isinstance(raw_title, str):
        return raw_title.strip()
    text_attr = getattr(raw_title, "text", None)
    if isinstance(text_attr, str):
        return text_attr.strip()
    return str(raw_title).strip()


async def fetch_dialog_filters(client: TelegramClient) -> list[Any]:
    """Handle both messages.DialogFilters (.filters) and raw list return types."""
    result = await client(GetDialogFiltersRequest())
    filters = getattr(result, "filters", None)
    if filters is not None:
        return list(filters)
    if isinstance(result, list):
        return result
    return []


def _peer_chat_id(peer: Any) -> int | None:
    if isinstance(peer, InputPeerChannel):
        return utils.get_peer_id(PeerChannel(peer.channel_id))
    if isinstance(peer, InputPeerChat):
        return utils.get_peer_id(PeerChat(peer.chat_id))
    if isinstance(peer, (PeerChannel, PeerChat)):
        return utils.get_peer_id(peer)
    return None


async def resolve_folder_peers(
    client: TelegramClient,
    folder_name: str,
    extra: tuple[int, ...] = (),
    cached: dict[int, MonitoredChat] | None = None,
) -> tuple[list[MonitoredChat], list[str]]:
    """Find a folder by name and resolve its channels/group chats.

    Returns (monitored_chats, all_available_folder_names).
    """
    dialog_filters = await fetch_dialog_filters(client)
    available_names: list[str] = []
    target_filter: Any | None = None
    target_key = folder_name.strip().casefold()

    for df in dialog_filters:
        title = extract_filter_title(df)
        if not title:
            continue
        available_names.append(title)
        if title.casefold() == target_key:
            target_filter = df

    if target_filter is None:
        logger.warning(
            "Telegram folder %r not found. Available folders: %s",
            folder_name,
            ", ".join(available_names) if available_names else "(none)",
        )

    # Collect include_peers + pinned_peers, excluding exclude_peers
    excluded_ids: set[int] = set()
    for peer in getattr(target_filter, "exclude_peers", None) or []:
        cid = _peer_chat_id(peer)
        if cid is not None:
            excluded_ids.add(cid)

    candidate_peers: list[tuple[int, Any]] = []
    seen_ids: set[int] = set()
    for attr in ("pinned_peers", "include_peers"):
        for peer in getattr(target_filter, attr, None) or []:
            cid = _peer_chat_id(peer)
            if cid is None or cid in excluded_ids or cid in seen_ids:
                continue
            seen_ids.add(cid)
            candidate_peers.append((cid, peer))

    for cid in extra:
        if cid < 0 and cid not in seen_ids and cid not in excluded_ids:
            seen_ids.add(cid)
            candidate_peers.append((cid, cid))

    # Resolve channel names in one Telegram request for typical large folders.
    # If Telegram rejects the batch, isolate the inaccessible peer below.
    cached = cached or {}
    channels = [
        peer
        for cid, peer in candidate_peers
        if isinstance(peer, InputPeerChannel)
        and (cid not in cached or cached[cid].metadata_error)
    ]
    names: dict[int, Channel] = {}
    if len(channels) > 1:
        try:
            names = {
                utils.get_peer_id(item): item
                for item in await client.get_entity(channels)
                if isinstance(item, Channel)
            }
        except (FloodError, UnauthorizedError):
            raise
        except Exception:
            logger.warning("Telegram channel batch unavailable, resolving individually")

    monitored: list[MonitoredChat] = []
    for chat_id, peer in candidate_peers:
        previous = cached.get(chat_id)
        if previous and not previous.metadata_error:
            monitored.append(replace(previous, peer=peer))
            continue
        # The folder already supplies the marked ID and an input peer.
        # A title lookup is optional for history and event matching.
        try:
            entity = names.get(chat_id) or await client.get_entity(peer)
            if not isinstance(entity, (Channel, Chat)):
                raise LookupError()
        except (FloodError, UnauthorizedError):
            raise
        except Exception as exc:
            monitored.append(
                MonitoredChat(
                    chat_id, str(chat_id), peer=peer, metadata_error=type(exc).__name__
                )
            )
        else:
            monitored.append(
                MonitoredChat(
                    chat_id,
                    entity.title,
                    getattr(entity, "username", None),
                    bool(getattr(entity, "broadcast", False)),
                    peer,
                )
            )
    if isinstance(target_filter, DialogFilter):
        logger.info(
            "Resolved Telegram folder %r: %d channel(s)/chat(s).",
            folder_name,
            len(monitored),
        )
    return monitored, available_names


def build_tg_message_url(chat: MonitoredChat, message_id: int) -> str | None:
    if chat.username:
        return f"https://t.me/{chat.username}/{message_id}"
    chat_id_str = str(chat.chat_id)
    if chat_id_str.startswith("-100"):
        internal_id = chat_id_str[4:]
        return f"https://t.me/c/{internal_id}/{message_id}"
    return None


def _linked_contacts(message, raw_text: str) -> list[str]:
    # Telegram entity offsets refer to the untrimmed UTF-16 message.
    text = (getattr(message, "raw_text", None) or raw_text).encode("utf-16-le")
    result = []
    for entity in getattr(message, "entities", None) or []:
        url = getattr(entity, "url", None)
        offset = getattr(entity, "offset", None)
        length = getattr(entity, "length", None)
        if (
            not isinstance(url, str)
            or not isinstance(offset, int)
            or not isinstance(length, int)
        ):
            continue
        end = 2 * (offset + length)
        if offset < 0 or length <= 0 or end > len(text):
            continue
        line = text[:end].decode("utf-16-le", errors="replace").rsplit("\n", 1)[-1]
        if contact := recipient_link(line, url):
            result.append(contact)
    return result[:3]


def extract_tg_title(raw_text: str, max_len: int = 120) -> str:
    """Pick the first meaningful line from a Telegram post as vacancy title."""
    for raw_line in raw_text.splitlines():
        line = _MARKDOWN_NOISE_RE.sub("", raw_line).strip()
        if not line:
            continue
        # Skip hashtag-only lines and horizontal separators
        stripped_tags = re.sub(r"#\S+", "", line).strip()
        if not stripped_tags or re.fullmatch(r"[\-_=•*·\s]+", stripped_tags):
            continue
        cleaned = _LEADING_DECOR_RE.sub("", line).strip()
        if not cleaned:
            continue
        if len(cleaned) > max_len:
            return cleaned[: max_len - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
        return cleaned
    return "Вакансия из Telegram"


def parse_salary(label: str | None) -> tuple[int | None, int | None, str | None]:
    """Extract explicit ranges only. Leave ambiguous rates and shorthand intact."""
    m = re.fullmatch(
        r"(?:(from|от|до|up to)\s+)?([0-9][0-9 ]*)(?:[-–—]\s*([0-9][0-9 ]*))?\s*(USD|UZS|RUB|EUR)",
        label or "",
        re.I,
    )
    if not m:
        return None, None, None
    low = int(m[2].replace(" ", ""))
    high = int(m[3].replace(" ", "")) if m[3] else None
    qualifier = (m[1] or "").lower()
    if qualifier in ("до", "up to"):
        return None, low, m[4].upper()
    return low, high if high or qualifier else low, m[4].upper()


class TGFolderListener:
    """Strictly read-only listener for a configured Telegram folder."""

    def __init__(
        self, settings: Settings, on_vacancy: VacancyCallback, db=None
    ) -> None:
        self._translate_after = 0.0
        self._sync_lock = asyncio.Lock()
        self._refresh_at: float | None = None
        self._resume_id: int | None = None
        self.checks: dict[int, HistoryCheck] = {}
        self.db = db
        self.settings = settings
        self.on_vacancy = on_vacancy
        self._client: TelegramClient | None = None
        self._monitored_chats: dict[int, MonitoredChat] = {}
        self._handler_registered = False
        self.connected = False
        self.authorized = False

    @property
    def monitored_chats(self) -> list[MonitoredChat]:
        return list(self._monitored_chats.values())

    @property
    def monitored_count(self) -> int:
        return len(self._monitored_chats)

    async def start(self) -> None:
        if not self.settings.tg_enabled:
            logger.info(
                "TG_API_ID/TG_API_HASH not configured — Telegram folder listener disabled."
            )
            return

        assert self.settings.tg_api_id is not None
        session_path = str(self.settings.resolved_tg_session_path)
        client = TelegramClient(
            session_path,
            self.settings.tg_api_id,
            self.settings.tg_api_hash,
            sequential_updates=True,
            flood_sleep_threshold=0,
        )
        self._client = client

        await client.connect()
        self.connected = True

        if not await client.is_user_authorized():
            self.authorized = False
            logger.warning(
                "Telethon session %s is not authorized. Run `python -m scripts.auth_tg` first. "
                "Telegram folder listener will stay idle.",
                session_path,
            )
            return

        self.authorized = True
        if not self._handler_registered:
            client.add_event_handler(
                self._handle_new_message,
                events.NewMessage(incoming=True),
            )
            client.add_event_handler(
                self._handle_new_message, events.MessageEdited(incoming=True)
            )
            self._handler_registered = True
        await self.sync_folder()

        logger.info(
            "Telethon read-only listener active for folder %r (%d chat(s)).",
            self.settings.tg_folder_name,
            self.monitored_count,
        )

    async def sync_folder(self, *, automatic: bool = False) -> list[MonitoredChat]:
        async with self._sync_lock:
            if self._client is None or not self.authorized:
                return []
            chats, _ = await resolve_folder_peers(
                self._client,
                self.settings.tg_folder_name,
                tuple(self.settings.tg_channels),
                self._monitored_chats if automatic else None,
            )
            self._monitored_chats = {chat.chat_id: chat for chat in chats}
            self.checks = {
                k: v for k, v in self.checks.items() if k in self._monitored_chats
            }
            self._refresh_at = time.monotonic() + 900
            return chats

    async def _handle_new_message(self, event: events.NewMessage.Event) -> None:
        chat_id = event.chat_id
        if chat_id is None:
            return
        chat = self._monitored_chats.get(chat_id)
        if chat is None:
            return

        message = event.message
        if getattr(message, "out", False):
            return
        raw_text = (getattr(message, "raw_text", None) or "").strip()
        if not raw_text:
            return

        await self.consume(chat, message, raw_text)

    async def poll_once(self):
        if not self._client or not self._client.is_connected() or not self.authorized:
            if self._client:
                await self.stop()
            self._handler_registered = False
            await self.start()
        if self._client is None or not self.authorized:
            raise PermissionError()
        if not self.monitored_count or (
            self._refresh_at is not None and time.monotonic() >= self._refresh_at
        ):
            await self.sync_folder(automatic=True)
            if not self.monitored_count:
                raise LookupError("Empty folder")
        if not self.settings.tg_backfill:
            return
        chats = self.monitored_chats
        start = next(
            (i for i, c in enumerate(chats) if c.chat_id == self._resume_id), 0
        )
        chats = chats[start:] + chats[:start]
        failed = False
        for index, chat in enumerate(chats):
            if chat.chat_id not in self._monitored_chats:
                continue
            check = HistoryCheck(datetime.now(UTC), 0)
            try:
                await self._read_history(chat, check)
            except UnauthorizedError:
                self.authorized = False
                raise
            except FloodError as exc:
                check.error = type(exc).__name__
                self.checks[chat.chat_id] = check
                # The supervisor waits before resuming. Avoid starving the tail.
                self._resume_id = chats[(index + 1) % len(chats)].chat_id
                raise
            except Exception as exc:
                check.error = type(exc).__name__
                failed = True
            if chat.chat_id in self._monitored_chats:
                self.checks[chat.chat_id] = check
        self._resume_id = None
        if failed:
            raise PartialScanError("Some Telegram chats are unavailable")

    async def _read_history(self, chat: MonitoredChat, check: HistoryCheck) -> None:
        assert self._client is not None
        key = f"tg:{chat.chat_id}"
        checkpoint = int(await self.db.value(key, "0"))
        async with asyncio.timeout(self.settings.request_timeout):
            messages = await self._client.get_messages(
                chat.peer or chat.chat_id,
                limit=self.settings.tg_backfill,
                min_id=checkpoint,
                reverse=checkpoint > 0,
            )
        for msg in sorted(messages, key=lambda m: m.id):
            if chat.chat_id not in self._monitored_chats:
                return
            if msg.id <= checkpoint:
                continue
            if msg.raw_text and not msg.out:
                await self.consume(chat, msg, msg.raw_text.strip())
            await self.db.put(key, str(msg.id))
            check.posts += 1

    async def consume(self, chat, message, raw_text):
        def field(pattern):
            m = re.search(
                r"(?im)^[^\w\n]*(?:" + pattern + r")[ \t]*[:–—-][ \t]*(.+)$",
                _MARKDOWN_NOISE_RE.sub("", raw_text),
            )
            return m[1].strip() if m else None

        urls = re.findall(r"https://[^\s<>]+", raw_text)
        urls.extend(
            e.url
            for e in (getattr(message, "entities", None) or [])
            if getattr(e, "url", None)
        )
        jobs: dict[str, str] = {}
        for url in urls:
            clean = url.rstrip(".,);").partition("?")[0].partition("#")[0]
            key = canonical(clean)
            if key and not key.startswith("https://t.me/"):
                jobs.setdefault(key, clean)
        salary = field(
            "salary|зарплата|вилка|зп|maosh|oylik(?: maosh)?|ish haqi|ойлик|маош"
        )
        lower, upper, currency = parse_salary(salary)
        title = extract_tg_title(raw_text)
        if not post_reason(title, raw_text):
            title = field(
                "вакансия|позиция|должность|role|position|lavozim|вакансия номи|лавозим"
            ) or extract_tg_title(role_line(title) or role_line(raw_text) or title)
        work_format = field(
            "format|формат(?: работы)?|work format|ish (?:turi|formati)|иш тури"
        )
        if not work_format:
            mode = re.search(
                r"\b(?:remote|hybrid|on-site|удал[её]н(?:но|ка|ная)|гибрид|masofaviy|gibrid|масофавий)\b",
                raw_text,
                re.I,
            )
            work_format = mode[0] if mode else None
        url = build_tg_message_url(chat, int(message.id))
        external_id = f"{chat.chat_id}:{message.id}"

        vacancy = RawVacancy(
            source=VacancySource.TG,
            external_id=external_id,
            title=title,
            company=field("company|компания|работодатель|kompaniya|tashkilot|ташкилот")
            or "",
            location=field("location|город|локация|manzil|hudud|shahar|манзил|ҳудуд"),
            contacts=_linked_contacts(message, raw_text),
            post_links=list(jobs.values()) if len(jobs) > 1 else [],
            application_url=next(iter(jobs.values())) if len(jobs) == 1 else None,
            salary_min=lower,
            salary_max=upper,
            currency=currency,
            work_format=work_format,
            seniority=field("level|уровень|грейд"),
            published=message.date.isoformat(),
            salary=salary,
            url=url,
            raw_text=raw_text,
            has_test=bool(
                re.search(
                    "тестовое задание|screening questionnaire|coding test",
                    raw_text,
                    re.I,
                )
            ),
            source_name=chat.display_name,
        )
        await self.on_vacancy(vacancy)

    async def translate_post(self, external_id: str) -> str:
        """Read Telegram's translation of one monitored post, without forwarding it."""
        if (
            not self.authorized
            or not self._client
            or time.monotonic() < self._translate_after
        ):
            return ""
        peer, post = map(int, external_id.split(":"))
        if peer not in self._monitored_chats or post <= 0:
            return ""
        try:
            result = await self._client(
                TranslateTextRequest(to_lang="ru", peer=peer, id=[post]),
                flood_sleep_threshold=0,
            )
            return result.result[0].text if result.result else ""
        except Exception as exc:
            self._translate_after = time.monotonic() + max(
                30, getattr(exc, "seconds", 0)
            )
            raise

    async def stop(self) -> None:
        if self._client is not None:
            try:
                if self._client.is_connected():
                    result = self._client.disconnect()
                    if inspect.isawaitable(result):
                        await result
            except Exception as exc:
                logger.warning("Error while disconnecting Telethon: %s", exc)
        self.connected = False
        self._client = None
        self.authorized = False
        self._handler_registered = False
        self._monitored_chats.clear()
        self.checks.clear()
