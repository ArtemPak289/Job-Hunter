"""Read only LinkedIn alerts copied to a dedicated local Apple Mail mailbox."""

import asyncio
import subprocess
import sys
from email import policy
from email.parser import BytesHeaderParser
from email.utils import parseaddr

from src.sources.linkedin_alerts import parse_mail

# Separate static programs, no interpolated mailbox names or message content.
_IDS = """
tell application "Mail"
    if not (exists mailbox "JobHunter") then return "MISSING"
    set jobBox to mailbox "JobHunter"
    set messageIDs to id of every message of jobBox
    set AppleScript's text item delimiters to ","
    return messageIDs as text
end tell
"""
_SOURCE = """
on run argv
    set wantedID to item 1 of argv as integer
    tell application "Mail"
        set jobBox to mailbox "JobHunter"
        set jobMessage to first message of jobBox whose id is wantedID
        if message size of jobMessage > 2000000 then return ""
        return source of jobMessage
    end tell
end run
"""


def _read(program: str, *args: str) -> bytes:
    if sys.platform != "darwin":
        raise OSError("Apple Mail requires native macOS")
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", program, *args],
            capture_output=True,
            timeout=25,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError("Mail timed out") from None
    if result.returncode:
        if b"-1743" in result.stderr:
            raise PermissionError("Mail automation denied")
        raise OSError("Mail unavailable")
    return result.stdout


async def message_ids() -> list[int]:
    ids = (await asyncio.to_thread(_read, _IDS)).strip()
    if ids == b"MISSING":
        raise FileNotFoundError("Missing local JobHunter mailbox")
    if not ids:
        return []
    if not all(part.isdigit() for part in ids.split(b",")):
        raise ValueError("Unexpected Mail response")
    return sorted(set(map(int, ids.split(b","))))


def _jobs(message_id: int):
    data = _read(_SOURCE, str(message_id))
    if len(data) > 2_000_000 or not data.strip():
        raise ValueError("Empty or oversized message")
    header = BytesHeaderParser(policy=policy.default).parsebytes(data)
    sender = parseaddr(str(header.get("From", "")))[1]
    domain = sender.rpartition("@")[2].casefold()
    if domain != "linkedin.com" and not domain.endswith(".linkedin.com"):
        return []
    return list(parse_mail(data))


class AppleMail:
    """Acknowledge each message only after all its vacancies are durable."""

    def __init__(self, db, emit):
        self.db = db
        self.emit = emit

    async def poll_once(self) -> int:
        ids = await message_ids()
        checkpoint = await self.db.value("apple_mail:last_id")
        pending = [i for i in ids if i > int(checkpoint)] if checkpoint else ids[-10:]
        count = 0
        for message_id in pending[:10]:
            try:
                jobs = await asyncio.to_thread(_jobs, message_id)
            except (ValueError, LookupError, TypeError):
                jobs = []
            if not jobs:
                await self.db.put(
                    "apple_mail:last_result",
                    "Письмо пропущено. Проверь отправителя и прямые ссылки.",
                )
            for job in jobs:
                await self.emit(job)
                count += 1
            if jobs:
                await self.db.put(
                    "apple_mail:last_result",
                    f"В последнем письме вакансий · {len(jobs)}",
                )
            await self.db.put("apple_mail:last_id", str(message_id))
        if not ids:
            await self.db.put("apple_mail:last_result", "Папка JobHunter пока пуста")
        return count
