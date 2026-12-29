"""Only surface application contacts explicitly published with a vacancy."""

import re
from collections.abc import Iterable
from itertools import chain

from src.models import RawVacancy

# Look for the recipient of an application, not just any mention in the post.
_CUE = re.compile(
    r"\b(?:hr|рекрутер\w*|контакт\w*|связ[ьи]|отклик\w*|резюме|писать|пишите|"
    r"написать|отправля\w*|отправьте|почта|телефон|тел|тг|телеграм\w*|"
    r"contact\w*|recruiter|apply|applications?|cv|resum[eé]s?|send|e-?mail|"
    r"telegram|tg|phone|tel|murojaat\w*|aloqa\w*|bog['‘’ʻʼ\x60]?lanish\w*|rezyume\w*|"
    r"yubor\w*|yozing|мурожаат\w*|алоқа\w*|боғланиш\w*|юбор\w*)\b|[📩📨✉📧📞☎]",
    re.I,
)
_FOOTER = re.compile(
    r"\b(?:реклам\w*|подпис\w*|канал\w*|разместить|админ\w*|admin|"
    r"subscribe|follow|channel|advertis\w*|reklama\w*|obuna\w*|kanal\w*)\b",
    re.I,
)
_EMAIL = re.compile(
    r"[a-zA-Z0-9._%+-]{1,64}@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.[a-zA-Z]{2,24}"
)
_HANDLE = re.compile(
    r"(?:@|(?:https://)?t\.me/)([a-zA-Z][a-zA-Z0-9_]{3,30}[a-zA-Z0-9])/?",
    re.I | re.ASCII,
)
_PHONE = re.compile(r"(?<![\w/=+])(?:\+[1-9]|998)[0-9 ()-]{7,24}[0-9](?![\w/])")
_HIRING = re.compile(
    r"^(?:hr|jobs?|careers?|hiring|recruitment|cv|resume)(?:[._+-]|@)"
    r"|^@(?:[a-z0-9_]+_)?(?:hr|recruiter|hiring)(?:_|$)",
    re.I,
)


def email_address(value: str) -> str | None:
    if len(value) <= 120 and _EMAIL.fullmatch(value):
        return value
    return None


def _telegram(value: str) -> str | None:
    if match := _HANDLE.fullmatch(value):
        if match[1].lower() not in {
            "share",
            "proxy",
            "socks",
            "joinchat",
            "addstickers",
            "login",
        }:
            return "@" + match[1]
    return None


def phone_number(value: str) -> str | None:
    if _PHONE.fullmatch(value):
        digits = re.sub(r"\D", "", value)
        if 10 <= len(digits) <= 15 and (
            not digits.startswith("998") or len(digits) == 12
        ):
            return "+" + digits
    return None


def _from_text(text: str) -> Iterable[str]:
    previous = False
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if _FOOTER.search(line):
            previous = False
            continue
        cue = bool(_CUE.search(line))
        # Match whole tokens so that URLs with an embedded address, post links
        # and tracking parameters cannot become recruiter usernames.
        found = False
        for token in re.split(r"[\s,;|<>()\[\]•📩📨✉📧📞☎️]+|:(?!//)", line):
            token = token.strip(".*!")
            item = email_address(token) or _telegram(token)
            if item and (cue or previous or _HIRING.match(item)):
                found = True
                yield item
        if cue or previous:
            for match in _PHONE.finditer(line):
                if phone := phone_number(match[0]):
                    found = True
                    yield phone
        previous = cue and not found and len(line) < 80


def recipient_link(label: str, url: str) -> str | None:
    """Resolve a labelled inline link without following it."""
    if not _CUE.search(label) or _FOOTER.search(label):
        return None
    if url.startswith("mailto:"):
        return email_address(url[7:])
    if url.startswith("tel:"):
        return phone_number(url[4:])
    return _telegram(url)


def contacts(v: RawVacancy) -> list[str]:
    channel = (v.url or "").casefold().removeprefix("https://t.me/").split("/")[0]
    selected: dict[str, str] = {}
    for item in chain(v.contacts, _from_text(v.raw_text)):
        value = email_address(item) or _telegram(item) or phone_number(item)
        if value and value.casefold() != "@" + channel:
            selected.setdefault(value.casefold(), value)
            if len(selected) == 3:
                break
    return list(selected.values())
