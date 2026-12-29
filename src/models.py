from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class VacancySource(StrEnum):
    TG = "tg"
    HH = "hh"


class VacancyStatus(StrEnum):
    NEW = "new"
    APPLIED = "applied"
    SKIPPED = "skipped"
    SEND_FAILED = "send_failed"


@dataclass(slots=True)
class RawVacancy:
    source: VacancySource | str
    external_id: str
    title: str
    company: str = ""
    salary: str | None = None
    url: str | None = None
    raw_text: str = ""
    has_test: bool = False
    source_name: str = ""
    experience: str | None = None
    location: str | None = None


@dataclass(slots=True)
class VacancyRecord:
    id: int
    source: str
    external_id: str
    title: str
    company: str
    salary: str | None
    url: str | None
    raw_text: str
    has_test: bool
    cover_letter: str
    status: str
    created_at: str


@dataclass(slots=True)
class FilterResult:
    matched: bool
    reason: str
    matched_keywords: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ApplyResult:
    ok: bool
    message: str
    already_applied: bool = False
    requires_manual: bool = False
