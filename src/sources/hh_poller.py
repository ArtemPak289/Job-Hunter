from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup

from src.config import Settings
from src.db import Database
from src.filters import VacancyFilter
from src.models import RawVacancy, VacancySource

logger = logging.getLogger(__name__)

HH_API_BASE = "https://api.hh.ru"
HH_WEB_BASE = "https://tashkent.hh.uz"
HH_SEARCH_URL = f"{HH_WEB_BASE}/search/vacancy"

_SEARCH_TEXT = (
    'Java OR Spring OR Camunda OR BPMN OR Golang OR "Go developer" '
    'OR "Go разработчик" OR Backend OR Бэкенд'
)
_EXPERIENCES = ("noExperience", "between1And3")
_MAX_PAGES_PER_QUERY = 2
_REQUEST_THROTTLE_SECONDS = 0.25

_WEB_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}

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

    def _fmt(val: int | float) -> str:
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
    vacancies = search_result.get("vacancies") if isinstance(search_result, dict) else None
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
                    "currency": comp_obj.get("currencyCode") or comp_obj.get("currency"),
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
    cards = soup.select('[data-qa="vacancy-serp__vacancy"]')
    if not cards:
        cards = [
            el
            for el in soup.select('[data-qa*="vacancy-serp__vacancy"]')
            if el.find("a", href=_VACANCY_ID_RE)
        ]
    if not cards:
        cards = soup.select("div.serp-item")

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
    skill_nodes = soup.select(
        '[data-qa="skills-element"], [data-qa="bloko-tag__text"]'
    )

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


class HHPoller:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        vacancy_filter: VacancyFilter,
        on_vacancy: VacancyCallback,
        *,
        api_client: httpx.AsyncClient | None = None,
        web_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.vacancy_filter = vacancy_filter
        self.on_vacancy = on_vacancy

        self._client: httpx.AsyncClient | None = api_client
        self._web_client: httpx.AsyncClient | None = web_client
        self._owns_api_client = api_client is None
        self._owns_web_client = web_client is None

        self.last_poll_at: datetime | None = None
        self.last_poll_found: int = 0
        self.last_poll_error: str | None = None
        self.last_poll_mode: str = "idle"  # "idle" | "api" | "html_fallback"

    def _api_headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.settings.hh_user_agent,
            "HH-User-Agent": self.settings.hh_user_agent,
            "Accept": "application/json",
        }

    def _get_api_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=HH_API_BASE,
                headers=self._api_headers(),
                timeout=20.0,
            )
            self._owns_api_client = True
        return self._client

    def _get_web_client(self) -> httpx.AsyncClient:
        if self._web_client is None or self._web_client.is_closed:
            self._web_client = httpx.AsyncClient(
                base_url=HH_WEB_BASE,
                headers=_WEB_HEADERS,
                follow_redirects=True,
                timeout=20.0,
            )
            self._owns_web_client = True
        return self._web_client

    async def close(self) -> None:
        if self._owns_api_client and self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None
        if self._owns_web_client and self._web_client is not None and not self._web_client.is_closed:
            await self._web_client.aclose()
            self._web_client = None

    async def _fetch_vacancy_detail_api(self, vacancy_id: str) -> tuple[dict[str, Any] | None, int | None]:
        client = self._get_api_client()
        try:
            response = await client.get(f"/vacancies/{vacancy_id}")
        except httpx.HTTPError as exc:
            logger.warning("Failed to fetch hh API vacancy %s: %s", vacancy_id, exc)
            return None, None
        if response.status_code != 200:
            logger.warning("hh API /vacancies/%s returned %s", vacancy_id, response.status_code)
            return None, response.status_code
        return response.json(), 200

    async def _fetch_vacancy_detail_html(self, vacancy_id: str) -> tuple[dict[str, Any] | None, bool]:
        """Returns (detail_dict_or_none, captcha_detected)."""
        client = self._get_web_client()
        try:
            response = await client.get(f"/vacancy/{vacancy_id}")
        except httpx.HTTPError as exc:
            logger.warning("Failed to fetch hh HTML vacancy %s: %s", vacancy_id, exc)
            return None, False
        if response.status_code != 200:
            logger.warning("hh HTML /vacancy/%s returned %s", vacancy_id, response.status_code)
            return None, False
        if is_captcha_html(response.text, str(response.url)):
            logger.warning("CAPTCHA detected while fetching hh HTML vacancy %s.", vacancy_id)
            return None, True
        return parse_vacancy_detail_html(response.text, vacancy_id), False

    def _scopes(self) -> list[tuple[str, dict[str, Any]]]:
        return [
            ("tashkent", {"area": self.settings.hh_area_id}),
            ("remote", {"schedule": "remote"}),
        ]

    async def _poll_api(self) -> tuple[int, bool]:
        """Poll public api.hh.ru/vacancies. Returns (new_count, should_fallback_to_html)."""
        client = self._get_api_client()
        seen_ids: set[str] = set()
        new_count = 0

        for scope_name, scope_params in self._scopes():
            for experience in _EXPERIENCES:
                for page in range(_MAX_PAGES_PER_QUERY):
                    params: dict[str, Any] = {
                        "text": _SEARCH_TEXT,
                        "experience": experience,
                        "period": 3,
                        "order_by": "publication_time",
                        "per_page": 50,
                        "page": page,
                        **scope_params,
                    }
                    try:
                        response = await client.get("/vacancies", params=params)
                    except httpx.HTTPError as exc:
                        logger.warning(
                            "hh API search failed (%s, %s, p%d): %s",
                            scope_name,
                            experience,
                            page,
                            exc,
                        )
                        self.last_poll_error = str(exc)
                        break

                    if response.status_code in (400, 403):
                        logger.warning(
                            "hh public API returned HTTP %s (%s, %s) — switching to HTML fallback on %s.",
                            response.status_code,
                            scope_name,
                            experience,
                            HH_SEARCH_URL,
                        )
                        return new_count, True

                    if response.status_code != 200:
                        logger.warning(
                            "hh API search returned %s (%s, %s, p%d)",
                            response.status_code,
                            scope_name,
                            experience,
                            page,
                        )
                        self.last_poll_error = f"API HTTP {response.status_code}"
                        break

                    payload = response.json()
                    items = payload.get("items") or []
                    for item in items:
                        vacancy_id = str(item.get("id") or "").strip()
                        title = str(item.get("name") or "").strip()
                        if not vacancy_id or not title or vacancy_id in seen_ids:
                            continue
                        seen_ids.add(vacancy_id)

                        if self.vacancy_filter.is_title_excluded(title) is not None:
                            continue
                        if await self.db.vacancy_exists(VacancySource.HH, vacancy_id):
                            continue

                        await asyncio.sleep(_REQUEST_THROTTLE_SECONDS)
                        detail, status_code = await self._fetch_vacancy_detail_api(vacancy_id)

                        if detail is not None:
                            raw_desc = html_to_text(str(detail.get("description") or ""))
                            skills = [
                                str(sk.get("name")).strip()
                                for sk in (detail.get("key_skills") or [])
                                if isinstance(sk, dict) and sk.get("name")
                            ]
                            full_text = _combine_description_and_skills(raw_desc, skills)
                            employer = detail.get("employer") or item.get("employer") or {}
                            area = detail.get("area") or item.get("area") or {}
                            exp_obj = detail.get("experience") or item.get("experience") or {}
                            salary_str = format_salary(detail.get("salary") or item.get("salary"))
                            has_test = bool(detail.get("has_test", item.get("has_test", False)))
                            url = str(detail.get("alternate_url") or item.get("alternate_url") or "")
                            vacancy_title = str(detail.get("name") or title).strip()
                            company_name = str(employer.get("name") or "").strip()
                            location_name = str(area.get("name") or scope_name)
                            exp_id = str(exp_obj.get("id") or experience)
                        elif status_code in (400, 403):
                            html_detail, captcha = await self._fetch_vacancy_detail_html(vacancy_id)
                            if captcha or html_detail is None:
                                continue
                            full_text = _combine_description_and_skills(
                                str(html_detail.get("description") or ""),
                                list(html_detail.get("skills") or []),
                            )
                            vacancy_title = str(html_detail.get("title") or title).strip()
                            company_name = str(html_detail.get("company") or "").strip()
                            salary_str = html_detail.get("salary")
                            has_test = bool(html_detail.get("has_test", False))
                            url = str(html_detail.get("url") or f"{HH_WEB_BASE}/vacancy/{vacancy_id}")
                            location_name = scope_name
                            exp_id = experience
                        else:
                            continue

                        vacancy = RawVacancy(
                            source=VacancySource.HH,
                            external_id=vacancy_id,
                            title=vacancy_title,
                            company=company_name,
                            salary=salary_str,
                            url=url or f"{HH_WEB_BASE}/vacancy/{vacancy_id}",
                            raw_text=full_text,
                            has_test=has_test,
                            source_name="hh.uz",
                            experience=exp_id,
                            location=location_name,
                        )
                        result = await self.on_vacancy(vacancy)
                        if result is not None:
                            new_count += 1

                    pages_total = int(payload.get("pages") or 0)
                    if page + 1 >= pages_total or not items:
                        break
                    await asyncio.sleep(_REQUEST_THROTTLE_SECONDS)

        return new_count, False

    async def _poll_html_fallback(self, seen_ids: set[str] | None = None) -> int:
        client = self._get_web_client()
        seen = seen_ids if seen_ids is not None else set()
        new_count = 0
        detail_captcha_hit = False

        for scope_name, scope_params in self._scopes():
            for experience in _EXPERIENCES:
                for page in range(_MAX_PAGES_PER_QUERY):
                    params: dict[str, Any] = {
                        "text": _SEARCH_TEXT,
                        "experience": experience,
                        "search_period": 3,
                        "order_by": "publication_time",
                        "page": page,
                        **scope_params,
                    }
                    try:
                        response = await client.get("/search/vacancy", params=params)
                    except httpx.HTTPError as exc:
                        logger.warning(
                            "hh HTML search failed (%s, %s, p%d): %s",
                            scope_name,
                            experience,
                            page,
                            exc,
                        )
                        self.last_poll_error = str(exc)
                        break

                    if response.status_code != 200:
                        logger.warning(
                            "hh HTML search returned %s (%s, %s, p%d)",
                            response.status_code,
                            scope_name,
                            experience,
                            page,
                        )
                        self.last_poll_error = f"HTML HTTP {response.status_code}"
                        break

                    if is_captcha_html(response.text, str(response.url)):
                        logger.warning("CAPTCHA detected on tashkent.hh.uz/search/vacancy — aborting HTML fallback.")
                        self.last_poll_error = "hh.uz вернул капчу при HTML-парсинге"
                        return new_count

                    cards = parse_search_results_html(response.text)
                    if not cards:
                        break

                    for card in cards:
                        vacancy_id = str(card["id"])
                        title = str(card["title"]).strip()
                        if vacancy_id in seen:
                            continue
                        seen.add(vacancy_id)

                        if self.vacancy_filter.is_title_excluded(title) is not None:
                            continue
                        if await self.db.vacancy_exists(VacancySource.HH, vacancy_id):
                            continue

                        full_text = str(card.get("snippet") or "")
                        company_name = str(card.get("company") or "")
                        salary_str = card.get("salary")
                        has_test = bool(card.get("has_test", False))
                        location_name = str(card.get("location") or scope_name)

                        if not detail_captcha_hit:
                            await asyncio.sleep(_REQUEST_THROTTLE_SECONDS)
                            detail, captcha = await self._fetch_vacancy_detail_html(vacancy_id)
                            if captcha:
                                detail_captcha_hit = True
                            elif detail is not None:
                                desc = _combine_description_and_skills(
                                    str(detail.get("description") or ""),
                                    list(detail.get("skills") or []),
                                )
                                if desc:
                                    full_text = desc
                                title = str(detail.get("title") or title).strip()
                                company_name = str(detail.get("company") or company_name).strip()
                                salary_str = detail.get("salary") or salary_str
                                has_test = bool(detail.get("has_test", has_test))

                        vacancy = RawVacancy(
                            source=VacancySource.HH,
                            external_id=vacancy_id,
                            title=title,
                            company=company_name,
                            salary=salary_str,
                            url=str(card.get("url") or f"{HH_WEB_BASE}/vacancy/{vacancy_id}"),
                            raw_text=full_text,
                            has_test=has_test,
                            source_name="hh.uz",
                            experience=experience,
                            location=location_name,
                        )
                        result = await self.on_vacancy(vacancy)
                        if result is not None:
                            new_count += 1

                    await asyncio.sleep(_REQUEST_THROTTLE_SECONDS)

        return new_count

    async def poll_once(self) -> int:
        new_count = 0
        self.last_poll_error = None
        try:
            self.last_poll_mode = "api"
            api_new, fallback_needed = await self._poll_api()
            new_count += api_new
            if fallback_needed:
                self.last_poll_mode = "html_fallback"
                fallback_new = await self._poll_html_fallback()
                new_count += fallback_new
        finally:
            self.last_poll_at = datetime.now(timezone.utc)
            self.last_poll_found = new_count

        logger.info(
            "hh.uz poll finished (mode=%s): %d new matching vacancy(ies).",
            self.last_poll_mode,
            new_count,
        )
        return new_count

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        interval_seconds = self.settings.hh_poll_interval_minutes * 60
        while not stop_event.is_set():
            try:
                await self.poll_once()
            except Exception as exc:
                self.last_poll_error = str(exc)
                logger.exception("Unexpected error during hh.uz poll cycle: %s", exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                continue
