from __future__ import annotations

import asyncio
import html
import json
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
from bs4 import BeautifulSoup

from src.config import Settings
from src.contacts import email_address, phone_number, recipient_link
from src.db import Database
from src.filters import VacancyFilter
from src.matching import canonical
from src.models import RawVacancy

logger = logging.getLogger(__name__)

HH_API_BASE = "https://api.hh.ru"
HH_WEB_BASE = "https://tashkent.hh.uz"
HH_SEARCH_URL = f"{HH_WEB_BASE}/search/vacancy"

_SEARCH_TEXT = (
    'Java OR Spring OR Camunda OR BPMN OR Golang OR "Go developer" '
    'OR "Go разработчик" OR Backend OR Бэкенд OR "Backend intern"'
)
_EXPERIENCES = ("noExperience", "between1And3")
_MAX_PAGES_PER_QUERY = 2
_REQUEST_THROTTLE_SECONDS = 0.25


_BLOCK_TAG_RE = re.compile(r"</?(?:p|div|br|li|ul|ol|h[1-6]|tr)\b[^>]*>", re.IGNORECASE)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_VACANCY_ID_RE = re.compile(r"/vacancy/(\d+)")
_EMBEDDED_TEST_RE = re.compile(r'"(?:hasTest|testRequired)"\s*:\s*true', re.IGNORECASE)

_CAPTCHA_MARKERS = (
    "hhcaptcha",
    "/account/captcha",
    "ddos-guard",
    "g-recaptcha",
    "h-captcha",
    "cf-turnstile",
    "account-captcha-picture",
    "подтвердите, что вы не робот",
    "введите код с картинки",
)

VacancyCallback = Callable[[RawVacancy], Awaitable[Any]]


def html_to_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    text = re.sub(r"<li\b[^>]*>", "\n- ", raw_html, flags=re.IGNORECASE)
    text = _BLOCK_TAG_RE.sub("\n", text)
    text = _ANY_TAG_RE.sub("", text)
    text = html.unescape(text)
    lines = [_MULTI_SPACE_RE.sub(" ", ln).strip() for ln in text.splitlines()]
    text = "\n".join(lines)
    text = _MULTI_NEWLINE_RE.sub("\n\n", text)
    return text.strip()


def format_salary(salary: dict[str, Any] | None) -> str | None:
    if not isinstance(salary, dict):
        return None
    sal_from = salary.get("from")
    sal_to = salary.get("to")
    currency = (salary.get("currency") or "").upper()
    if currency == "RUR":
        currency = "RUB"
    gross = salary.get("gross")

    def _fmt(val: float) -> str:
        return f"{int(val):,}".replace(",", " ")

    if sal_from and sal_to:
        amount = f"{_fmt(sal_from)}–{_fmt(sal_to)}"
    elif sal_from:
        amount = f"от {_fmt(sal_from)}"
    elif sal_to:
        amount = f"до {_fmt(sal_to)}"
    else:
        return None

    parts = [amount]
    if currency:
        parts.append(currency)
    if gross is False:
        parts.append("на руки")
    elif gross is True:
        parts.append("до вычета")
    return " ".join(parts)


def is_captcha_html(html_text: str, url: str = "") -> bool:
    """Detect CAPTCHA / anti-bot gates. Never attempts to bypass them."""
    combined = f"{url}\n{html_text}".casefold()
    return any(marker in combined for marker in _CAPTCHA_MARKERS)


def _clean_text(node: Any) -> str:
    if node is None:
        return ""
    raw = node.get_text(" ", strip=True)
    raw = raw.replace("\xa0", " ").replace("\u202f", " ")
    return _MULTI_SPACE_RE.sub(" ", raw).strip()


def _parse_initial_state_vacancies(soup: BeautifulSoup) -> list[dict[str, Any]]:
    template = soup.find("template", id="HH-Lux-InitialState")
    if template is None:
        return []
    raw_json = template.get_text(strip=True)
    if not raw_json:
        return []
    try:
        data = json.loads(raw_json)
    except (ValueError, TypeError):
        return []
    search_result = data.get("vacancySearchResult") if isinstance(data, dict) else None
    vacancies = (
        search_result.get("vacancies") if isinstance(search_result, dict) else None
    )
    if not isinstance(vacancies, list):
        return []

    parsed: list[dict[str, Any]] = []
    for item in vacancies:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("vacancyId") or item.get("id") or "").strip()
        title = str(item.get("name") or "").strip()
        if not vid or not title:
            continue
        company_obj = item.get("company") or {}
        comp_obj = item.get("compensation") or {}
        snippet_obj = item.get("snippet") or {}
        area_obj = item.get("area") or {}

        salary_str = None
        if isinstance(comp_obj, dict) and (comp_obj.get("from") or comp_obj.get("to")):
            salary_str = format_salary(
                {
                    "from": comp_obj.get("from"),
                    "to": comp_obj.get("to"),
                    "currency": comp_obj.get("currencyCode")
                    or comp_obj.get("currency"),
                    "gross": comp_obj.get("gross"),
                }
            )
        snippet_parts = [
            html_to_text(str(snippet_obj.get(k) or ""))
            for k in ("requirement", "responsibility")
            if isinstance(snippet_obj, dict) and snippet_obj.get(k)
        ]
        parsed.append(
            {
                "id": vid,
                "title": title,
                "company": str(company_obj.get("name") or "").strip()
                if isinstance(company_obj, dict)
                else "",
                "salary": salary_str,
                "snippet": "\n".join(p for p in snippet_parts if p),
                "location": str(area_obj.get("name") or "").strip()
                if isinstance(area_obj, dict)
                else "",
                "has_test": bool(item.get("hasTest", False)),
                "url": f"{HH_WEB_BASE}/vacancy/{vid}",
            }
        )
    return parsed


def parse_search_results_html(html_text: str) -> list[dict[str, Any]]:
    """Parse vacancy cards from tashkent.hh.uz/search/vacancy HTML."""
    soup = BeautifulSoup(html_text, "html.parser")
    cards = list(soup.select('[data-qa="vacancy-serp__vacancy"]'))
    if not cards:
        cards = [
            el
            for el in soup.select('[data-qa*="vacancy-serp__vacancy"]')
            if el.find("a", href=_VACANCY_ID_RE)
        ]
    if not cards:
        cards = list(soup.select("div.serp-item"))

    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for card in cards:
        title_link = card.select_one('a[data-qa="serp-item__title"]') or card.find(
            "a", href=_VACANCY_ID_RE
        )
        if title_link is None:
            continue
        href = str(title_link.get("href") or "")
        match = _VACANCY_ID_RE.search(href)
        if match is None:
            continue
        vacancy_id = match.group(1)
        if vacancy_id in seen_ids:
            continue
        seen_ids.add(vacancy_id)

        title_text_node = card.select_one('[data-qa="serp-item__title-text"]')
        title = _clean_text(title_text_node) or _clean_text(title_link)
        if not title:
            continue

        company_node = card.select_one(
            '[data-qa="vacancy-serp__vacancy-employer-text"]'
        ) or card.select_one('[data-qa="vacancy-serp__vacancy-employer"]')
        salary_node = card.select_one('[data-qa="vacancy-serp__vacancy-compensation"]')
        location_node = card.select_one('[data-qa="vacancy-serp__vacancy-address"]')

        snippet_nodes = card.select(
            '[data-qa="vacancy-serp__vacancy_snippet_requirement"], '
            '[data-qa="vacancy-serp__vacancy_snippet_responsibility"]'
        )
        snippet = "\n".join(_clean_text(n) for n in snippet_nodes if _clean_text(n))

        results.append(
            {
                "id": vacancy_id,
                "title": title,
                "company": _clean_text(company_node),
                "salary": _clean_text(salary_node) or None,
                "snippet": snippet,
                "location": _clean_text(location_node),
                "has_test": False,
                "url": f"{HH_WEB_BASE}/vacancy/{vacancy_id}",
            }
        )

    if not results:
        results = _parse_initial_state_vacancies(soup)

    return results


def parse_vacancy_detail_html(html_text: str, vacancy_id: str) -> dict[str, Any]:
    """Parse vacancy details from a tashkent.hh.uz/vacancy/{id} HTML page."""
    soup = BeautifulSoup(html_text, "html.parser")

    title_node = soup.select_one('h1[data-qa="vacancy-title"]') or soup.find("h1")
    company_node = soup.select_one('[data-qa="vacancy-company-name"]')
    salary_node = soup.select_one('[data-qa="vacancy-salary"]')
    desc_node = soup.select_one('[data-qa="vacancy-description"]')
    skill_nodes = soup.select('[data-qa="skills-element"], [data-qa="bloko-tag__text"]')

    skills: list[str] = []
    seen_skills: set[str] = set()
    for node in skill_nodes:
        skill = _clean_text(node)
        if skill and skill.casefold() not in seen_skills:
            seen_skills.add(skill.casefold())
            skills.append(skill)

    description = html_to_text(str(desc_node)) if desc_node is not None else ""
    has_test = bool(
        soup.select_one('[data-qa="vacancy-response-test-required"]')
        or _EMBEDDED_TEST_RE.search(html_text)
    )

    return {
        "id": vacancy_id,
        "title": _clean_text(title_node),
        "company": _clean_text(company_node),
        "salary": _clean_text(salary_node) or None,
        "description": description,
        "skills": skills,
        "has_test": has_test,
        "url": f"{HH_WEB_BASE}/vacancy/{vacancy_id}",
    }


def _combine_description_and_skills(description: str, skills: list[str]) -> str:
    if not skills:
        return description
    skills_line = "Навыки: " + ", ".join(skills)
    return f"{description}\n\n{skills_line}" if description else skills_line


def _hh_contacts(data: dict) -> list[str]:
    # Use only the fields included in the ordinary detail response. Keep them
    # separate from raw_text so they aren't added to translation requests.
    result = []
    contact = data.get("contacts")
    if isinstance(contact, dict):
        email = contact.get("email")
        if isinstance(email, str) and (address := email_address(email.strip())):
            result.append(address)
        phones = contact.get("phones")
        if isinstance(phones, list):
            for item in phones:
                if (
                    isinstance(item, dict)
                    and item.get("country")
                    and item.get("number")
                ):
                    number = "".join(
                        str(item.get(k) or "") for k in ("country", "city", "number")
                    )
                    if phone := phone_number("+" + number.lstrip("+")):
                        result.append(phone)
    html_text = data.get("description")
    if isinstance(html_text, str) and "href" in html_text.lower():
        for anchor in BeautifulSoup(html_text, "html.parser").select("a[href]"):
            if value := recipient_link(
                anchor.get_text(" ", strip=True), str(anchor["href"])
            ):
                result.append(value)
    return list(dict.fromkeys(result))[:3]


def hh_headers(settings: Settings) -> dict[str, str]:
    headers = {
        "User-Agent": settings.hh_user_agent,
        "HH-User-Agent": settings.hh_user_agent,
    }
    if settings.hh_token:
        headers["Authorization"] = "Bearer " + settings.hh_token
    return headers


class HHPoller:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        vacancy_filter: VacancyFilter,
        on_vacancy: VacancyCallback,
        api_client=None,
    ):
        self.c = settings
        self._requests = asyncio.Lock()
        self._retry_at = 0.0
        self._last_denial: httpx.HTTPStatusError | None = None
        self.db = db
        self.emit = on_vacancy
        self.experience = vacancy_filter.allowed_hh_experience
        headers = hh_headers(settings)
        self.client = api_client or httpx.AsyncClient(
            base_url=HH_API_BASE, headers=headers, timeout=settings.request_timeout
        )

    async def close(self):
        await self.client.aclose()

    async def get(self, path: str, params: dict | None = None) -> dict:
        # The background poll and user-initiated refresh share one cooldown.
        async with self._requests:
            if self._retry_at > time.monotonic() and self._last_denial:
                raise self._last_denial
            for attempt in range(3):
                try:
                    await asyncio.sleep(_REQUEST_THROTTLE_SECONDS)
                    r = await self.client.get(path, params=params)
                    r.raise_for_status()
                    payload = r.json()
                    if not isinstance(payload, dict):
                        raise ValueError("Unexpected HH response")
                    return payload
                except httpx.HTTPStatusError as e:
                    code = e.response.status_code
                    if code in (401, 403, 429):
                        retry = e.response.headers.get("retry-after", "")
                        delay = (
                            int(retry) if retry.isdecimal() and len(retry) < 10 else 60
                        )
                        self._last_denial = e
                        self._retry_at = time.monotonic() + max(1, delay)
                    if code < 500 or attempt == 2:
                        raise
                except httpx.TransportError:
                    if attempt == 2:
                        raise
                await asyncio.sleep(2**attempt + random.random())
        raise RuntimeError("HH request exhausted")

    @staticmethod
    def normalize(key: str, d: dict) -> RawVacancy:
        if (
            str(d.get("id")) != key
            or not isinstance(d.get("name"), str)
            or not d["name"].strip()
        ):
            raise ValueError("Unexpected HH vacancy")
        salary = d.get("salary") or {}
        skills = [
            s["name"]
            for s in d.get("key_skills") or []
            if isinstance(s, dict) and isinstance(s.get("name"), str)
        ]
        archived = d.get("archived")
        state = (
            "archived"
            if archived is True
            else "open"
            if archived is False
            else "unknown"
        )
        direct = f"https://hh.ru/vacancy/{key}"
        link = d.get("alternate_url")
        if not isinstance(link, str) or canonical(link) != direct:
            link = direct
        formats = [
            x["name"]
            for x in d.get("work_format") or []
            if isinstance(x, dict) and x.get("name")
        ]
        return RawVacancy(
            "hh",
            key,
            d["name"],
            (d.get("employer") or {}).get("name") or "",
            format_salary(salary),
            link,
            _combine_description_and_skills(
                html_to_text(d.get("description") or ""), skills
            ),
            bool(d.get("has_test") or d.get("test") or d.get("questionnaire")),
            experience=(d.get("experience") or {}).get("id"),
            location=(d.get("area") or {}).get("name"),
            published=d.get("published_at"),
            verified=datetime.now(UTC).isoformat(),
            availability=state,
            required=skills,
            contacts=_hh_contacts(d),
            work_format=", ".join(formats) or (d.get("schedule") or {}).get("name"),
            employment=(d.get("employment") or {}).get("name"),
            salary_min=salary.get("from"),
            salary_max=salary.get("to"),
            currency=salary.get("currency"),
        )

    async def _observe(self, key: str) -> tuple[bool, bool]:
        """Return current availability and whether ingestion yielded a record."""
        try:
            v = self.normalize(key, await self.get("/vacancies/" + key))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (404, 410):
                raise
            state = "deleted" if exc.response.status_code == 410 else "unavailable"
            v = None
        else:
            assert v is not None
            state = v.availability
        if state in {"unavailable", "deleted", "archived"}:
            await self.db.close_listing(key, state)
            return False, False
        assert v is not None
        return state == "open", bool(await self.emit(v))

    async def refresh(self, i: int) -> bool:
        """Recheck the exact job before the owner acts, including TG links to HH."""
        row = await self.db.one(
            """SELECT canonical,phase,generation FROM workflow WHERE id=?""", i
        )
        if not row or row["phase"] != "done":
            return False
        match = re.fullmatch(r"https://hh\.ru/vacancy/([0-9]+)", row["canonical"] or "")
        if not match:
            return True
        available, _ = await self._observe(match[1])
        return available and bool(
            await self.db.one(
                "SELECT 1 FROM workflow WHERE id=? AND generation=? AND phase='done'",
                i,
                row["generation"],
            )
        )

    async def poll_once(self) -> int:
        seen = set()
        count = 0
        invalid = 0
        for scope in ({"area": self.c.hh_area_id}, {"schedule": "remote"}):
            for experience in sorted(self.experience) or [""]:
                for page in range(self.c.hh_pages):
                    params = dict(
                        scope,
                        text=_SEARCH_TEXT,
                        page=page,
                        per_page=50,
                        order_by="publication_time",
                    )
                    if experience:
                        params["experience"] = experience
                    data = await self.get("/vacancies", params)
                    if not isinstance(data.get("items"), list) or not isinstance(
                        data.get("pages"), int
                    ):
                        raise ValueError("Unexpected HH results")
                    for item in data["items"]:
                        key = str(item.get("id", "")) if isinstance(item, dict) else ""
                        if not re.fullmatch("[0-9]+", key):
                            invalid += 1
                            continue
                        if key in seen:
                            continue
                        seen.add(key)
                        try:
                            _, accepted = await self._observe(key)
                        except (ValueError, TypeError, AttributeError, KeyError):
                            invalid += 1
                            continue
                        count += accepted
                    if page + 1 >= data["pages"]:
                        break
        if invalid:
            raise ValueError("Some HH items were invalid")
        return count
