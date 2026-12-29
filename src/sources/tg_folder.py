"""Strictly READ-ONLY Telethon listener for a Telegram dialog folder.

SAFETY GUARANTEE:
This module never sends messages, edits or deletes messages, adds reactions,
marks dialogs as read, or joins/leaves chats on the user's personal account.
It only reads dialog filters, resolves peer metadata, and subscribes to
incoming messages (`events.NewMessage(incoming=True)`).
"""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from telethon import TelegramClient, events, utils
from telethon.tl.functions.messages import GetDialogFiltersRequest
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
from src.models import RawVacancy, VacancySource

logger = logging.getLogger(__name__)

VacancyCallback = Callable[[RawVacancy], Awaitable[Any]]

_MARKDOWN_NOISE_RE = re.compile(r"[*_`~]+")
_LEADING_DECOR_RE = re.compile(r"^[\s#🔥🚀💼👨‍💻🧑‍💻📌⚡️📢⭐️✅❗•\-—]+")


@dataclass(slots=True)
class MonitoredChat:
    chat_id: int  # Telethon marked chat_id (matches event.chat_id)
    title: str
    username: str | None = None
    is_channel: bool = True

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
        return [], available_names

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

    monitored: list[MonitoredChat] = []
    for chat_id, peer in candidate_peers:
        try:
            entity = await client.get_entity(peer)
        except Exception as exc:
            logger.warning("Could not resolve Telegram peer %s: %s", chat_id, exc)
            continue
        if isinstance(entity, Channel):
            monitored.append(
                MonitoredChat(
                    chat_id=utils.get_peer_id(entity),
                    title=getattr(entity, "title", str(chat_id)),
                    username=getattr(entity, "username", None),
                    is_channel=bool(getattr(entity, "broadcast", False)),
                )
            )
        elif isinstance(entity, Chat):
            monitored.append(
                MonitoredChat(
                    chat_id=utils.get_peer_id(entity),
                    title=getattr(entity, "title", str(chat_id)),
                    username=None,
                    is_channel=False,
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


class TGFolderListener:
    """Strictly read-only listener for a configured Telegram folder."""

    def __init__(
        self, settings: Settings, on_vacancy: VacancyCallback, db=None
    ) -> None:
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
        await self.sync_folder()

        if not self._handler_registered:
            client.add_event_handler(
                self._handle_new_message,
                events.NewMessage(incoming=True),
            )
            client.add_event_handler(
                self._handle_new_message, events.MessageEdited(incoming=True)
            )
            self._handler_registered = True

        logger.info(
            "Telethon read-only listener active for folder %r (%d chat(s)).",
            self.settings.tg_folder_name,
            self.monitored_count,
        )

    async def sync_folder(self) -> list[MonitoredChat]:
        if self._client is None or not self.authorized:
            return []
        chats, _ = await resolve_folder_peers(
            self._client,
            self.settings.tg_folder_name,
        )
        for channel in self.settings.tg_channels:
            if channel >= 0:
                continue
            entity = await self._client.get_entity(channel)
            if isinstance(entity, (Channel, Chat)):
                chats.append(
                    MonitoredChat(
                        channel, entity.title, getattr(entity, "username", None)
                    )
                )
        self._monitored_chats = {chat.chat_id: chat for chat in chats}
        return chats

    async def _handle_new_message(self, event: events.NewMessage.Event) -> None:
        chat_id = event.chat_id
        if chat_id is None:
            return
        chat = self._monitored_chats.get(chat_id)
        if chat is None:
            return

        message = event.message
        raw_text = (getattr(message, "raw_text", None) or "").strip()
        if not raw_text:
            return

        await self.consume(chat, message, raw_text)

    async def poll_once(self):
        if not self._client or not self._client.is_connected():
            self._handler_registered = False
            await self.start()
        if self._client is None or not self.authorized:
            raise PermissionError()
        if not self.monitored_chats:
            await self.sync_folder()
            if not self.monitored_chats:
                raise LookupError("Empty folder")
        if self.settings.tg_backfill:
            for chat in self.monitored_chats:
                checkpoint = int(await self.db.value(f"tg:{chat.chat_id}", "0"))
                messages = await self._client.get_messages(
                    chat.chat_id, limit=self.settings.tg_backfill, min_id=checkpoint
                )
                for msg in reversed(messages):
                    if msg.raw_text and not msg.out:
                        await self.consume(chat, msg, msg.raw_text.strip())
                    await self.db.put(f"tg:{chat.chat_id}", str(msg.id))

    async def consume(self, chat, message, raw_text):
        def field(pattern):
            m = re.search(r"(?im)^(?:" + pattern + r")\s*[:–-]\s*(.+)$", raw_text)
            return m[1].strip() if m else None

        link = re.search(r"https://[\w.-]+/(?:vacancy|jobs/view)/\d+", raw_text)
        title = extract_tg_title(raw_text)
        url = build_tg_message_url(chat, int(message.id))
        external_id = f"{chat.chat_id}:{message.id}"

        vacancy = RawVacancy(
            source=VacancySource.TG,
            external_id=external_id,
            title=title,
            company=field("company|компания") or "",
            location=field("location|город|локация"),
            application_url=link[0] if link else None,
            published=message.date.isoformat(),
            salary=field("salary|зарплата|вилка"),
            url=url,
            raw_text=raw_text,
            has_test=False,
            source_name=chat.display_name,
        )
        await self.on_vacancy(vacancy)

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
