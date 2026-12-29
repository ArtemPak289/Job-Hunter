from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class VacancySource(StrEnum):
    LINKEDIN = "linkedin"
    TG = "tg"
    HH = "hh"


class VacancyStatus(StrEnum):
    SAVED = "saved"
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
    published: str | None = None
    verified: str | None = None
    availability: str = "unknown"
    eligible: bool | None = None
    work_format: str | None = None
    employment: str | None = None
    seniority: str | None = None
    required: list[str] = field(default_factory=list)
    preferred: list[str] = field(default_factory=list)
    salary_min: int | None = None
    salary_max: int | None = None
    currency: str | None = None
    application_url: str | None = None
    post_links: list[str] = field(default_factory=list)
    contacts: list[str] = field(default_factory=list)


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
