"""Local, explicitly supplied alert mail only. Never follow tracking links."""

import asyncio
import re
from email import policy
from email.parser import BytesHeaderParser, BytesParser
from email.utils import parseaddr
from pathlib import Path

from bs4 import BeautifulSoup

from src.matching import canonical, digest
from src.models import RawVacancy


def linkedin_message(data: bytes) -> list[RawVacancy]:
    """Restrict automatic imports to LinkedIn senders and direct job links."""
    if len(data) > 2_000_000 or not data.strip():
        return []
    try:
        header = BytesHeaderParser(policy=policy.default).parsebytes(data)
        sender = parseaddr(str(header.get("From", "")))[1]
        local, sep, domain = sender.casefold().rpartition("@")
        if (
            not sep
            or not local
            or not (domain == "linkedin.com" or domain.endswith(".linkedin.com"))
        ):
            return []
        return list(parse_mail(data))
    except (ValueError, LookupError, TypeError):
        return []


def parse_mail(data: bytes):
    mail = BytesParser(policy=policy.default).parsebytes(data)
    seen = set()
    for kind in ("html", "plain"):
        part = mail.get_body(preferencelist=(kind,))
        if not part:
            continue
        for job in _extract(part.get_content(), kind):
            if job.external_id not in seen:
                seen.add(job.external_id)
                yield job


def _extract(text: str, kind: str):
    if kind == "html":
        for a in BeautifulSoup(text, "html.parser").select("a[href]"):
            url = canonical(str(a["href"]))
            title = a.get_text(" ", strip=True)
            if (
                not title
                or not url
                or not url.startswith("https://www.linkedin.com/jobs/view/")
            ):
                continue
            card = a.find_parent(["article", "td", "li", "tr"]) or a.parent
            if card is None:
                continue
            # Group nested title spans into a single label, without treating
            # the publication date as a company or location.
            date = card.find("time")
            published = (
                str(date.get("datetime")) if date and date.get("datetime") else None
            )
            if date:
                date.extract()
            a.clear()
            a.append(title)
            lines = list(card.stripped_strings)
            rest = lines[lines.index(title) + 1 :] if title in lines else []
            info = rest[0].split(" · ", 1) if rest else []

            yield RawVacancy(
                "linkedin",
                url.split("/")[-1],
                title,
                info[0] if info else "",
                url=url,
                raw_text="\n".join(lines),
                location=info[1]
                if len(info) > 1
                else rest[1]
                if len(rest) > 1
                else None,
                published=published,
            )
    else:
        for m in re.finditer(
            r"(?m)^([^\n]+)\n([^\n]+)\n([^\n]+)\n(https://(?:www\.)?linkedin\.com/(?:comm/)?jobs/view/\S+)",
            text.replace("\r", ""),
        ):
            url = canonical(m[4])
            if url:
                yield RawVacancy(
                    "linkedin",
                    url.split("/")[-1],
                    m[1],
                    m[2],
                    location=m[3],
                    url=url,
                    raw_text="\n".join([m[1], m[2], m[3], url]),
                )


class Alerts:
    def __init__(self, path, db, emit):
        self.path = Path(path)
        self.db = db
        self.emit = emit

    async def poll_once(self):
        if not self.path.is_dir():
            raise FileNotFoundError()
        failed = False
        for file in self.path.glob("*.eml"):
            try:
                if (
                    file.is_symlink()
                    or not file.is_file()
                    or file.stat().st_size > 2000000
                ):
                    failed = True
                    continue
                key = "mail:" + digest(str(file) + str(file.stat().st_mtime_ns))
                if await self.db.value(key):
                    continue
                jobs = await asyncio.to_thread(_read_mail, file)
                for job in jobs:
                    await self.emit(job)
                if jobs:
                    await self.db.put(key, "1")
                else:
                    failed = True
            except (ValueError, UnicodeError, LookupError, TypeError, OSError):
                failed = True
        if failed:
            raise ValueError("Unrecognized email")


def _read_mail(file: Path) -> list[RawVacancy]:
    with file.open("rb") as stream:
        data = stream.read(2000001)
    if len(data) > 2000000:
        raise ValueError("Mail too large")
    return list(parse_mail(data))
