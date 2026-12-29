"""Shared listing heuristics. Keep all decisions independent of machine translation."""

import re

from src.config import Settings
from src.models import RawVacancy

_UZ = re.compile(
    r"\b(?:dasturchi\w*|ish|kerak|bo['‘’ʻʼ\x60]sh|tajriba\w*|talablar\w*|vazifalar\w*|"
    r"maosh\w*|oylik|jamoamiz\w*|qidir\w*|izlay\w*|bizga|uchun|bo['‘’ʻʼ\x60]yicha|"
    r"bilan|masofaviy|bilish\w*|lavozim\w*|kompaniya\w*|murojaat|manzil|vakansiya\w*|"
    r"излаймиз|дастурчи\w*|ойлик|маош\w*|тажриба\w*|талаблар\w*|керак|иш|вазифалар\w*|"
    r"жамоамиз\w*|учун|билан|билиш\w*|манзил|масофавий)\b",
    re.I,
)
_SEEKER = re.compile(
    r"\b(?:ish(?: joyi)? (?:kerak|qidiryapman|izlayman|qidiraman)|иш(?: жойи)? (?:керак|излайман|қидиряпман)|"
    r"ищу (?:работу|стажировку|вакансию|проект)|в поиске работы|мо[её] резюме|"
    r"open ?to ?work|looking for (?:work|a job|an internship)|seeking employment)\b",
    re.I,
)
_ROUNDUP = re.compile(
    r"\b(?:подборка|дайджест|обзор вакансий|список вакансий|job roundup|weekly jobs|"
    r"vakansiyalar (?:to.plami|ro.yxati|dayjesti)|bo.sh ish o.rinlari)\b",
    re.I,
)
_ROLE = re.compile(
    r"\b(?:developer|dev|engineer|backend|back-end|programmer|intern(?:ship)?s?|разработчик\w*|"
    r"б[эе]кенд|стаж[её]р\w*|инженер\w*|программист\w*|dasturchi\w*|дастурчи\w*)\b",
    re.I,
)
_STACK = re.compile(r"\b(?:java|golang|go|spring|camunda|bpmn)\b", re.I)


def uzbek(text: str) -> bool:
    return len(set(_UZ.findall(text.casefold()))) >= 2 or bool(
        re.search(
            r"\b(?:dasturchi|дастурчи|masofaviy|talablar|тажриба)\w*\b", text, re.I
        )
    )


def post_reason(title: str, body: str) -> str | None:
    header = f"{title}\n{body[:400]}".replace("_", " ")
    if _SEEKER.search(header):
        return "Объявление соискателя"
    if _ROUNDUP.search(header):
        return "Подборка вакансий"
    if re.search(
        r"\b(?:курсы|курс по|вебинар|обучение на|webinar|kursiga)\b", title, re.I
    ):
        return "Обучение или мероприятие"
    return None


def role_line(body: str) -> str | None:
    for line in body.splitlines()[:10]:
        if len(line) <= 95 and _ROLE.search(line) and _STACK.search(line):
            return line
    return None


def disqualifier(v: RawVacancy, c: Settings) -> str | None:
    if re.search(
        r"\b(?:python|javascript|node\.?js|php|ruby|rust|swift|ios|android|devops|frontend|data scientist)\b",
        v.title,
        re.I,
    ) and not _STACK.search(v.title):
        return "Другая специализация"
    if v.source == "tg":
        reason = post_reason(v.title, v.raw_text)
        if reason:
            return reason
        # Multiple targets on one platform are a roundup, not alternative mirrors.
        if len(v.post_links) > len(
            {"linkedin" if "linkedin.com/" in link else "hh" for link in v.post_links}
        ):
            return "Подборка вакансий"
        if not (
            _ROLE.search(v.title) or _STACK.search(v.title) or role_line(v.raw_text)
        ):
            return "Не удалось определить должность"
    text = v.title + "\n" + v.raw_text
    if re.search(
        r"\b(?:вакансия закрыта|позиция закрыта|position filled|vacancy closed|vakansiya yopil\w*)\b",
        text,
        re.I,
    ):
        return "Вакансия закрыта"
    if c.allow_relocation:
        return None
    move = re.search(
        r"\b(?:с (?:обязательной )?релокацией в|с переездом в|обязательн\w* (?:релокация|переезд)|"
        r"(?:релокация|переезд) обязательн\w*|relocation (?:is )?(?:required|mandatory)|relocation to|must relocate|"
        r"(?:required|mandatory) relocation|ko.chib o.tish shart)\b[^\n.]{0,50}",
        re.sub(
            r"(?i)\b(?:optional relocation to|no relocation required|без обязательной релокации)\b",
            "",
            text,
        ),
        re.I,
    )
    cities = [x.casefold() for x in c.candidate_cities]
    if "ташкент" in cities or "tashkent" in cities:
        cities.append("toshkent")
    if move and not any(city in move[0].casefold() for city in cities):
        return "Требуется переезд"
    if v.location and not any(city in v.location.casefold() for city in cities):
        if (
            re.search(
                r"\b(?:on[- ]?site|office|hybrid|офис\w*|гибрид\w*|ofis\w*|gibrid)\b",
                v.work_format or "",
                re.I,
            )
            and not re.search(r"удал[её]н|remote|masofaviy", v.work_format or "", re.I)
            and v.location.casefold()
            not in {x.casefold() for x in c.candidate_countries}
        ):
            return "Офис вне выбранного города"
    return None
