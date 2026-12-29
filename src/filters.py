from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

from src.models import FilterResult

_WORD_CHAR = r"[A-Za-zА-Яа-яЁё0-9_]"

# Explicit experience requirement patterns (deliberately exclude company age like
# "на рынке более 10 лет"). Each pattern captures the lower bound of required years.
_EXPERIENCE_YEAR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:tajriba|тажриба)[^\n;]{0,20}?(\d{1,2})\+?\s*(?:yil|йил)", re.I),
    re.compile(r"(\d{1,2})\+?\s*(?:yil|йил)\w*\s+(?:tajriba|тажриба)", re.I),
    # "опыт работы от 5 лет", "опыт: 4+ года", "опыт от 1 до 3 лет"
    re.compile(
        r"(?:опыт(?:а|ом)?(?:\s+работы)?|стаж(?:\s+работы)?)"
        r"[^.\n;]{0,30}?(?:от\s*)?(\d{1,2})\s*(?:\+|[-–—]|до|\b(?:год|года|лет))",
        re.IGNORECASE,
    ),
    # "от 4 лет опыта", "5+ лет коммерческого опыта"
    re.compile(
        r"(?:от\s+)?(\d{1,2})\s*(?:\+|[-–—]\s*\d{1,2}|\s+до\s+\d{1,2})?\s*"
        r"(?:год(?:а)?|лет)\s+(?:коммерческого\s+|релевантного\s+|практического\s+)?"
        r"(?:опыт(?:а)?|разработк\w*)",
        re.IGNORECASE,
    ),
    # "5+ years of experience", "at least 4 years experience", "3-5 years of experience"
    re.compile(
        r"(?:at\s+least\s+|min(?:imum)?\.?\s+|from\s+)?(\d{1,2})\s*"
        r"(?:\+|[-–—]\s*\d{1,2}|\s+to\s+\d{1,2})?\s*"
        r"(?:years?|yrs?)\s+(?:of\s+)?(?:commercial\s+|relevant\s+|professional\s+|backend\s+)?"
        r"experience",
        re.IGNORECASE,
    ),
    # "experience: 4+ years", "experience of 5 years"
    re.compile(
        r"experience[^.\n;]{0,25}?(?:of\s+|at\s+least\s+|from\s+)?(\d{1,2})\s*"
        r"(?:\+|[-–—]\s*\d{1,2}|\s+to\s+\d{1,2})?\s*(?:years?|yrs?)",
        re.IGNORECASE,
    ),
)

_DEFAULT_ALLOWED_HH_EXPERIENCE = ("noExperience", "between1And3")


def _compile_keyword(keyword: str, *, case_sensitive: bool) -> re.Pattern[str]:
    flags = 0 if case_sensitive else re.IGNORECASE
    escaped = re.escape(keyword)
    prefix = rf"(?<!{_WORD_CHAR})" if re.match(_WORD_CHAR, keyword[0]) else ""
    suffix = rf"(?!{_WORD_CHAR})" if re.match(_WORD_CHAR, keyword[-1]) else ""
    return re.compile(f"{prefix}{escaped}{suffix}", flags)


def _extract_min_required_years(text: str) -> list[int]:
    found: list[int] = []
    for pattern in _EXPERIENCE_YEAR_PATTERNS:
        for match in pattern.finditer(text):
            try:
                years = int(match.group(1))
            except (ValueError, IndexError):
                continue
            # Ignore unrealistic numbers (e.g. years like "20")
            if 0 < years <= 15:
                found.append(years)
    return found


class VacancyFilter:
    def __init__(
        self,
        *,
        include: Iterable[str] = (),
        exclude_title: Iterable[str] = (),
        exclude_body: Iterable[str] = (),
        case_sensitive_in_body: Iterable[str] = (),
        require_dev_title_for: Iterable[str] = (),
        title_dev_indicators: Iterable[str] = (),
        allowed_hh_experience: Iterable[str] = _DEFAULT_ALLOWED_HH_EXPERIENCE,
        max_required_years: int | None = 3,
        config_path: Path | None = None,
    ) -> None:
        self.config_path = config_path
        self._apply_config(
            include=list(include),
            exclude_title=list(exclude_title),
            exclude_body=list(exclude_body),
            case_sensitive_in_body=list(case_sensitive_in_body),
            require_dev_title_for=list(require_dev_title_for),
            title_dev_indicators=list(title_dev_indicators),
            allowed_hh_experience=list(allowed_hh_experience),
            max_required_years=max_required_years,
        )

    def _apply_config(
        self,
        *,
        include: list[str],
        exclude_title: list[str],
        exclude_body: list[str],
        case_sensitive_in_body: list[str],
        require_dev_title_for: list[str],
        title_dev_indicators: list[str],
        allowed_hh_experience: list[str],
        max_required_years: int | None,
    ) -> None:
        self.include = [kw.strip() for kw in include if kw and kw.strip()]
        self.exclude_title = [kw.strip() for kw in exclude_title if kw and kw.strip()]
        self.exclude_body = [kw.strip() for kw in exclude_body if kw and kw.strip()]
        self.case_sensitive_in_body = {
            kw.strip().lower() for kw in case_sensitive_in_body if kw and kw.strip()
        }
        self.require_dev_title_for = {
            kw.strip().lower() for kw in require_dev_title_for if kw and kw.strip()
        }
        self.title_dev_indicators = [
            kw.strip() for kw in title_dev_indicators if kw and kw.strip()
        ]
        self.allowed_hh_experience = {
            exp.strip() for exp in allowed_hh_experience if exp and exp.strip()
        }
        self.max_required_years = max_required_years

        self._include_title_patterns = [
            (kw, _compile_keyword(kw, case_sensitive=False)) for kw in self.include
        ]
        self._include_body_patterns = [
            (
                kw,
                _compile_keyword(
                    kw,
                    case_sensitive=(kw.lower() in self.case_sensitive_in_body),
                ),
            )
            for kw in self.include
        ]
        self._exclude_title_patterns = [
            (kw, _compile_keyword(kw, case_sensitive=False))
            for kw in self.exclude_title
        ]
        self._exclude_body_patterns = [
            (kw, _compile_keyword(kw, case_sensitive=False)) for kw in self.exclude_body
        ]
        self._title_dev_indicator_patterns = [
            (kw, _compile_keyword(kw, case_sensitive=False))
            for kw in self.title_dev_indicators
        ]

    @classmethod
    def from_yaml(cls, path: str | Path) -> VacancyFilter:
        cfg_path = Path(path)
        data = _read_filter_yaml(cfg_path)
        return cls(
            include=data.get("include") or [],
            exclude_title=data.get("exclude_title") or [],
            exclude_body=data.get("exclude_body") or [],
            case_sensitive_in_body=data.get("case_sensitive_in_body") or [],
            require_dev_title_for=data.get("require_dev_title_for") or [],
            title_dev_indicators=data.get("title_dev_indicators") or [],
            allowed_hh_experience=data.get("allowed_hh_experience")
            or _DEFAULT_ALLOWED_HH_EXPERIENCE,
            max_required_years=data.get("max_required_years", 3),
            config_path=cfg_path,
        )

    def reload(self) -> None:
        if self.config_path is None:
            return
        data = _read_filter_yaml(self.config_path)
        self._apply_config(
            include=data.get("include") or [],
            exclude_title=data.get("exclude_title") or [],
            exclude_body=data.get("exclude_body") or [],
            case_sensitive_in_body=data.get("case_sensitive_in_body") or [],
            require_dev_title_for=data.get("require_dev_title_for") or [],
            title_dev_indicators=data.get("title_dev_indicators") or [],
            allowed_hh_experience=data.get("allowed_hh_experience")
            or list(_DEFAULT_ALLOWED_HH_EXPERIENCE),
            max_required_years=data.get("max_required_years", 3),
        )

    def is_title_excluded(self, title: str) -> str | None:
        if not title:
            return None
        for kw, pattern in self._exclude_title_patterns:
            if pattern.search(title):
                return kw
        return None

    def evaluate(
        self,
        title: str,
        raw_text: str = "",
        experience: str | None = None,
    ) -> FilterResult:
        # 1. Exclude keywords checked ONLY against title
        excluded_kw = self.is_title_excluded(title)
        if excluded_kw is not None:
            return FilterResult(matched=False, reason=f"excluded_title:{excluded_kw}")

        # 2. Optional exclude keywords across title + body
        combined = f"{title}\n{raw_text}" if raw_text else title
        for kw, pattern in self._exclude_body_patterns:
            if pattern.search(combined):
                return FilterResult(matched=False, reason=f"excluded_body:{kw}")

        # 3. hh.ru experience id check (if provided)
        if experience and self.allowed_hh_experience:
            if experience not in self.allowed_hh_experience:
                return FilterResult(
                    matched=False, reason=f"excluded_experience:{experience}"
                )

        # 4. Explicit years-of-experience requirement check
        if self.max_required_years is not None and combined:
            req_years = _extract_min_required_years(combined)
            too_high = [y for y in req_years if y > self.max_required_years]
            if too_high:
                return FilterResult(
                    matched=False,
                    reason=f"experience_too_high:{min(too_high)}y",
                )

        # 5. Include keywords (title case-insensitive; body respects case_sensitive_in_body)
        # Keywords listed in require_dev_title_for only count if the title has a dev indicator.
        has_dev_title = (
            any(p.search(title) for _, p in self._title_dev_indicator_patterns)
            if self._title_dev_indicator_patterns
            else True
        )
        matched_keywords: list[str] = []
        seen: set[str] = set()
        gated_skipped = False

        for kw, pattern in self._include_title_patterns:
            if title and pattern.search(title) and kw not in seen:
                if kw.lower() in self.require_dev_title_for and not has_dev_title:
                    gated_skipped = True
                    continue
                matched_keywords.append(kw)
                seen.add(kw)
        if raw_text:
            for kw, pattern in self._include_body_patterns:
                if kw not in seen and pattern.search(raw_text):
                    if kw.lower() in self.require_dev_title_for and not has_dev_title:
                        gated_skipped = True
                        continue
                    matched_keywords.append(kw)
                    seen.add(kw)

        if not matched_keywords:
            reason = (
                "missing_dev_title_indicator"
                if gated_skipped
                else "no_include_keywords"
            )
            return FilterResult(matched=False, reason=reason)

        return FilterResult(
            matched=True,
            reason="ok",
            matched_keywords=matched_keywords,
        )

    def matches(
        self,
        title: str,
        raw_text: str = "",
        experience: str | None = None,
    ) -> bool:
        return self.evaluate(
            title=title, raw_text=raw_text, experience=experience
        ).matched


def _read_filter_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        return {}
    return data
