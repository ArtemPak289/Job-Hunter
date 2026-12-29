"""Local, explicitly supplied alert mail only. Never follow tracking links."""

import re
from email import policy
from email.parser import BytesParser
from pathlib import Path

from bs4 import BeautifulSoup

from src.matching import canonical, digest
from src.models import RawVacancy


def parse_mail(data: bytes):
    mail = BytesParser(policy=policy.default).parsebytes(data)
    part = mail.get_body(preferencelist=("html", "plain"))
    if not part:
        return
    text = part.get_content()
    if part.get_content_type() == "text/html":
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
            lines = list(card.stripped_strings)
            rest = lines[lines.index(title) + 1 :] if title in lines else []
            info = rest[0].split(" · ", 1) if rest else []
            date = card.find("time")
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
                published=str(date.get("datetime"))
                if date and date.get("datetime")
                else None,
            )
    else:
        for m in re.finditer(
            r"(?m)^([^\n]+)\n([^\n]+)\n([^\n]+)\n(https://(?:www\.)?linkedin\.com/jobs/view/\S+)",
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
                    raw_text=m[0],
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
            if file.is_symlink() or not file.is_file() or file.stat().st_size > 2000000:
                continue
            key = "mail:" + digest(str(file) + str(file.stat().st_mtime_ns))
            if await self.db.value(key):
                continue
            try:
                jobs = list(parse_mail(file.read_bytes()))
                for job in jobs:
                    await self.emit(job)
                if jobs:
                    await self.db.put(key, "1")
                else:
                    failed = True
            except (ValueError, UnicodeError, LookupError, TypeError):
                failed = True
        if failed:
            raise ValueError("Unrecognized email")
