"""Read a dedicated iCloud Mail folder via TLS, without flags, moves or deletes."""

import asyncio
import imaplib
import ssl
from contextlib import contextmanager
from typing import Iterator

from src.config import Settings
from src.matching import digest
from src.models import RawVacancy
from src.sources.linkedin_alerts import linkedin_message


@contextmanager
def _folder(settings: Settings) -> Iterator[imaplib.IMAP4_SSL]:
    with imaplib.IMAP4_SSL(
        "imap.mail.me.com",
        993,
        ssl_context=ssl.create_default_context(),
        timeout=settings.request_timeout,
    ) as client:
        try:
            client.login(settings.icloud_user, settings.icloud_app_password)
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            raise PermissionError("iCloud authentication failed") from None
        result, _ = client.select("JobHunter", readonly=True)
        if result != "OK":
            raise FileNotFoundError("Missing iCloud JobHunter folder")
        yield client


def probe(settings: Settings) -> None:
    """Confirm authorization and folder access without downloading messages."""
    with _folder(settings):
        pass


def _fetch(settings: Settings, checkpoint: str) -> list[tuple[str, list[RawVacancy]]]:
    with _folder(settings) as client:
        _, values = client.response("UIDVALIDITY")
        if not values or not isinstance(values[0], bytes) or not values[0].isdigit():
            raise ValueError("Missing IMAP UIDVALIDITY")
        epoch = values[0].decode("ascii")
        prefix, _, position = checkpoint.partition(":")
        last = int(position) if prefix == epoch and position.isdecimal() else 0
        status, data = client.uid("SEARCH", "UID", f"{last + 1}:*")
        if status != "OK" or not data or not isinstance(data[0], bytes):
            raise OSError("iCloud search failed")
        # IMAP can include the previous last UID when a range starts above '*'.
        ids = sorted(uid for uid in map(int, data[0].split()) if uid > last)
        batch = []
        for uid in ids[:10] if last else ids[-10:]:
            status, parts = client.uid("FETCH", str(uid), "(BODY.PEEK[]<0.2000001>)")
            if status != "OK":
                raise OSError("iCloud fetch failed")
            payload = next(
                (
                    part[1]
                    for part in parts
                    if isinstance(part, tuple) and isinstance(part[1], bytes)
                ),
                None,
            )
            if payload is None:
                raise OSError("iCloud missing message")
            batch.append((f"{epoch}:{uid}", linkedin_message(payload)))
        return batch


class ICloudAlerts:
    def __init__(self, settings: Settings, db, emit):
        self.settings = settings
        self.db = db
        self.emit = emit
        self.key = "icloud:uid:" + digest(settings.icloud_user.casefold())

    async def poll_once(self) -> int:
        try:
            batch = await asyncio.to_thread(
                _fetch, self.settings, await self.db.value(self.key)
            )
        except FileNotFoundError:
            await self.db.put(
                "icloud:last_result", "Создай папку JobHunter в iCloud Mail"
            )
            raise
        except PermissionError:
            await self.db.put(
                "icloud:last_result", "Проверь логин и пароль приложения Apple"
            )
            raise
        except (imaplib.IMAP4.error, OSError, ValueError):
            await self.db.put("icloud:last_result", "Проверь доступ к IMAP iCloud")
            raise
        count = 0
        for checkpoint, jobs in batch:
            for job in jobs:
                await self.emit(job)
                count += 1
            await self.db.put(self.key, checkpoint)
        if batch:
            result = f"Последняя загрузка · писем {len(batch)}, вакансий {count}"
            if not count:
                result += ". Проверь отправителя и прямые ссылки."
        else:
            result = "Папка JobHunter доступна, новых писем нет"
        await self.db.put("icloud:last_result", result)
        return count
