import re
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import urlsplit

from src.config import Settings
from src.filters import VacancyFilter
from src.listings import disqualifier
from src.models import RawVacancy


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def canonical(url: str | None) -> str | None:
    if not url or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return None
    try:
        u = urlsplit(url)
        host = u.hostname or ""
        if (
            not host
            or u.scheme != "https"
            or u.username is not None
            or u.port not in (443, None)
        ):
            return None
    except ValueError:
        return None
    path = u.path.rstrip("/")
    if re.fullmatch(r"(?:[\w-]+\.)*hh\.(uz|ru|kz)", host) and re.fullmatch(
        r"/vacancy/\d+", path
    ):
        return "https://hh.ru" + path
    if host in {"www.linkedin.com", "linkedin.com"} and (
        m := re.fullmatch(r"/(?:comm/)?jobs/view/(?:[^/]*-)?(\d+)", path)
    ):
        return "https://www.linkedin.com/jobs/view/" + m[1]
    if host == "t.me" and re.fullmatch(r"/(?:c/)?\w+/\d+", path):
        return "https://t.me" + path
    return None


def fingerprint(v: RawVacancy) -> str | None:
    if not v.company.strip() or len(v.raw_text.strip()) < 80:
        return None
    return digest(
        "|".join(
            " ".join(x.lower().split())
            for x in (v.company, v.title, v.location or "", v.raw_text)
        )
    )


def skills(text: str) -> list[str]:
    text = re.sub(r"<!-- letter.*?-->", "", text)
    text = re.sub(r"\bgolang\b", "Go", text, flags=re.I)
    return [
        s
        for s in (
            "Java",
            "Spring Boot",
            "PostgreSQL",
            "Docker",
            "Go",
            "Linux",
            "Redis",
            "Kafka",
            "Camunda",
            "MongoDB",
            "Kubernetes",
            "Python",
            "AWS",
            "Gin",
            "BPMN",
            "Grafana",
            "English",
        )
        if re.search(r"\b" + s + r"\b", text, re.IGNORECASE if s != "Go" else 0)
    ]


def verified_skills(profile: str) -> set[str]:
    """Use explicit stack entries, excluding goals and negative statements."""
    section = re.search(
        r"(?ims)^## (?:Технический стек|Technical skills|Skills)\s*$\n(.*?)(?=^## |\Z)",
        profile,
    )
    text = section[1] if section else profile
    uncertain = re.compile(
        r"\b(?:no|not|never|without|learning|want|interested|aspiring|plan|не|нет|без|хочу|изучаю|планирую)\b",
        re.I,
    )
    evidence = "\n".join(
        line for line in text.splitlines() if not uncertain.search(line)
    )
    return set(skills(evidence))


def _excluded(text: str, c: Settings) -> bool:
    places = "|".join(re.escape(x) for x in c.candidate_countries)
    if re.search(
        rf"\b(?:excluding|except|кроме|not available in|недоступно в) (?:{places})\b"
        rf"|\b(?:{places})\b (?:are not eligible|not eligible|не рассматриваем)",
        text,
        re.I,
    ):
        return True
    return any(
        re.search(pattern, text, re.I)
        and not any(a.casefold() in aliases for a in c.candidate_countries)
        for pattern, aliases in [
            (r"\b(?:US|USA) only\b", {"usa", "us", "united states"}),
            (r"\bтолько РФ\b", {"russia", "россия", "рф"}),
        ]
    )


def evaluate(v: RawVacancy, profile: str, filters: VacancyFilter, c: Settings) -> dict:
    check = filters.evaluate(
        title=v.title, raw_text=v.raw_text, experience=v.experience
    )
    reject = [] if check.matched else [check.reason]
    if reason := disqualifier(v, c):
        reject.append(reason)
    warnings = []
    text = re.sub(r"\bgo\b", "Go", v.title, flags=re.I) + " " + v.raw_text
    preferred = set(v.preferred)
    required = (set(skills(text)) - preferred) | set(v.required)
    preferred -= required
    known = verified_skills(profile)
    matched = sorted((required | preferred) & known)
    missing_preferred = sorted(preferred - known)
    missing = sorted(required - known)
    if v.availability in ("closed", "archived", "deleted", "expired"):
        reject.append("closed")
    elif v.availability != "open":
        warnings.append("Check availability")
    if v.eligible is False or _excluded(text + " " + (v.location or ""), c):
        reject.append("location excluded")
    elif v.eligible is None:
        warnings.append("Verify eligibility from " + c.candidate_countries[0])
    if v.seniority and filters.is_title_excluded(v.seniority):
        reject.append("level excluded")
    if v.has_test:
        warnings.append("Screening required")
    if v.published:
        try:
            age = (
                datetime.now(UTC) - datetime.fromisoformat(v.published)
            ).total_seconds() / 3600
            if age > c.vacancy_max_age_hours:
                reject.append("expired")
            if age < 0:
                warnings.append("Future publication date")
        except (ValueError, TypeError):
            warnings.append("Invalid publication date")
    else:
        warnings.append("Publication date unknown")
    location = (v.location or "").casefold().replace("toshkent", "tashkent")
    factors = (
        1
        if {"Java", "Spring Boot"} & set(matched)
        else 0.8
        if "Go" in matched
        else 0.25,
        1
        if re.search("junior|intern|стаж[её]р|младш", v.title, re.IGNORECASE)
        or v.experience == "noExperience"
        else 0.6,
        1
        if v.eligible
        or any(
            x.casefold().replace("toshkent", "tashkent") in location
            for x in c.candidate_cities
        )
        else 0.5,
        1
        if re.search(
            "backend|бэкенд|java|golang|spring|\\bgo\\b", v.title, re.IGNORECASE
        )
        else 0.5,
        len(matched) / max(1, len(required | preferred)),
    )
    points = [round(a * b) for a, b in zip(c.weights, factors)]
    score = 0 if reject else sum(points)
    if not profile and not reject:
        warnings.append("Profile missing. Review manually")
        score = 0
    components = dict(
        zip(("Stack", "Level", "Location", "Backend", "Skills"), points, strict=True)
    )
    reasons = [
        f"{name} {value}/{weight}"
        for (name, value), weight in zip(components.items(), c.weights, strict=True)
    ]
    if missing:
        reasons.append("Missing " + ", ".join(missing))
    if missing_preferred:
        reasons.append("Optional gaps " + ", ".join(missing_preferred))
    return dict(
        version=3,
        components=components,
        missing_preferred=missing_preferred,
        score=score,
        category="Excellent"
        if score >= 90
        else "Strong"
        if score >= 75
        else "Potential"
        if score >= 60
        else "Low",
        matched=matched,
        missing=missing,
        reject=reject,
        warnings=warnings,
        explanation=" • ".join(reasons + reject + warnings),
    )
