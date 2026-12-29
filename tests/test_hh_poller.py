from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from src.appliers.hh_playwright import HHPlaywrightApplier
from src.bot import build_vacancy_keyboard
from src.config import Settings
from src.db import Database
from src.filters import VacancyFilter
from src.models import RawVacancy, VacancyRecord, VacancySource, VacancyStatus
from src.sources.hh_poller import (
    HHPoller,
    is_captcha_html,
    parse_search_results_html,
    parse_vacancy_detail_html,
)

SAMPLE_SEARCH_HTML = """
<html>
<body>
  <div data-qa="vacancy-serp__vacancy">
    <a data-qa="serp-item__title" href="https://tashkent.hh.uz/vacancy/111222333?query=java">
      <span data-qa="serp-item__title-text">Junior Java Developer</span>
    </a>
    <a data-qa="vacancy-serp__vacancy-employer">
      <span data-qa="vacancy-serp__vacancy-employer-text">ANORBANK</span>
    </a>
    <span data-qa="vacancy-serp__vacancy-compensation">10 000 000 – 15 000 000 UZS</span>
    <div data-qa="vacancy-serp__vacancy-address">Ташкент</div>
    <div data-qa="vacancy-serp__vacancy_snippet_requirement">Опыт с Java 17/21 и Spring Boot.</div>
    <div data-qa="vacancy-serp__vacancy_snippet_responsibility">Разработка микросервисов BNPL.</div>
  </div>
  <div data-qa="vacancy-serp__vacancy">
    <a data-qa="serp-item__title" href="https://tashkent.hh.uz/vacancy/444555666">
      <span data-qa="serp-item__title-text">Senior React Frontend</span>
    </a>
    <a data-qa="vacancy-serp__vacancy-employer">Other Corp</a>
  </div>
</body>
</html>
"""

SAMPLE_DETAIL_HTML = """
<html>
<body>
  <h1 data-qa="vacancy-title">Junior Java Developer</h1>
  <a data-qa="vacancy-company-name">ANORBANK</a>
  <span data-qa="vacancy-salary">от 12 000 000 UZS</span>
  <div data-qa="vacancy-description">
    <p>Ищем разработчика в команду BNPL.</p>
    <ul><li>Java 21</li><li>Spring Boot</li><li>Camunda BPMN</li></ul>
  </div>
  <span data-qa="bloko-tag__text">Java</span>
  <span data-qa="bloko-tag__text">Spring Boot</span>
  <span data-qa="bloko-tag__text">PostgreSQL</span>
</body>
</html>
"""

SAMPLE_DETAIL_WITH_TEST_HTML = """
<html>
<body>
  <h1 data-qa="vacancy-title">Backend Go Developer</h1>
  <div data-qa="vacancy-description"><p>Go, Gin, Docker</p></div>
  <div data-qa="vacancy-response-test-required">Для отклика требуется тест</div>
</body>
</html>
"""

SAMPLE_CAPTCHA_HTML = """
<html>
<body>
  <form action="/account/captcha">
    <img data-qa="account-captcha-picture" src="/captcha" />
    <p>Подтвердите, что вы не робот</p>
  </form>
</body>
</html>
"""


def test_parse_search_results_html() -> None:
    cards = parse_search_results_html(SAMPLE_SEARCH_HTML)
    assert len(cards) == 2
    first = cards[0]
    assert first["id"] == "111222333"
    assert first["title"] == "Junior Java Developer"
    assert first["company"] == "ANORBANK"
    assert first["salary"] == "10 000 000 – 15 000 000 UZS"
    assert first["location"] == "Ташкент"
    assert "Spring Boot" in first["snippet"]
    assert first["url"] == "https://tashkent.hh.uz/vacancy/111222333"


def test_parse_vacancy_detail_html_and_has_test() -> None:
    detail = parse_vacancy_detail_html(SAMPLE_DETAIL_HTML, "111222333")
    assert detail["title"] == "Junior Java Developer"
    assert detail["company"] == "ANORBANK"
    assert detail["has_test"] is False
    assert "Camunda BPMN" in detail["description"]
    assert detail["skills"] == ["Java", "Spring Boot", "PostgreSQL"]

    with_test = parse_vacancy_detail_html(SAMPLE_DETAIL_WITH_TEST_HTML, "999")
    assert with_test["has_test"] is True


def test_is_captcha_html() -> None:
    assert is_captcha_html(SAMPLE_CAPTCHA_HTML) is True
    assert is_captcha_html("<html></html>", url="https://tashkent.hh.uz/account/captcha") is True
    assert is_captcha_html(SAMPLE_SEARCH_HTML) is False


@pytest.mark.parametrize("status_code", [400, 403])
async def test_hh_poller_falls_back_to_html_on_api_400_403(
    tmp_path: Path,
    status_code: int,
) -> None:
    def api_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"description": "blocked"})

    def web_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search/vacancy":
            return httpx.Response(200, text=SAMPLE_SEARCH_HTML)
        if request.url.path == "/vacancy/111222333":
            return httpx.Response(200, text=SAMPLE_DETAIL_HTML)
        return httpx.Response(404, text="not found")

    settings = Settings(
        db_path=str(tmp_path / "test.db"),
        filters_path=str(Path(__file__).resolve().parent.parent / "filters.yaml"),
    )
    vf = VacancyFilter.from_yaml(settings.resolved_filters_path)
    collected: list[RawVacancy] = []

    async def on_vacancy(vac: RawVacancy) -> RawVacancy:
        collected.append(vac)
        return vac

    async with Database(tmp_path / "test.db") as db:
        api_client = httpx.AsyncClient(
            base_url="https://api.hh.ru",
            transport=httpx.MockTransport(api_handler),
        )
        web_client = httpx.AsyncClient(
            base_url="https://tashkent.hh.uz",
            transport=httpx.MockTransport(web_handler),
        )
        try:
            poller = HHPoller(
                settings=settings,
                db=db,
                vacancy_filter=vf,
                on_vacancy=on_vacancy,
                api_client=api_client,
                web_client=web_client,
            )
            found = await poller.poll_once()
        finally:
            await api_client.aclose()
            await web_client.aclose()

    assert poller.last_poll_mode == "html_fallback"
    assert found == 1
    assert len(collected) == 1
    vac = collected[0]
    assert vac.external_id == "111222333"
    assert vac.title == "Junior Java Developer"
    assert vac.company == "ANORBANK"
    assert vac.url == "https://tashkent.hh.uz/vacancy/111222333"
    assert "Camunda BPMN" in vac.raw_text
    assert "Навыки: Java, Spring Boot, PostgreSQL" in vac.raw_text


def test_playwright_applier_and_apply_button_visibility(tmp_path: Path) -> None:
    state_file = tmp_path / "hh_state.json"
    settings = Settings(hh_state_path=str(state_file))
    applier = HHPlaywrightApplier(settings)

    vacancy = VacancyRecord(
        id=1,
        source=VacancySource.HH,
        external_id="111222333",
        title="Junior Java Developer",
        company="ANORBANK",
        salary=None,
        url="https://tashkent.hh.uz/vacancy/111222333",
        raw_text="Java 21, Spring Boot",
        has_test=False,
        cover_letter="Привет!",
        status=VacancyStatus.NEW,
        created_at="2026-12-29T00:00:00Z",
    )

    # Without hh_state.json -> button hidden
    assert applier.is_available() is False
    kb_no_state = build_vacancy_keyboard(vacancy, can_auto_apply=applier.is_available())
    labels_no_state = [btn.text for row in kb_no_state.inline_keyboard for btn in row]
    assert "🚀 Откликнуться на hh" not in labels_no_state

    # With hh_state.json -> button visible
    state_file.write_text('{"cookies": [], "origins": []}', encoding="utf-8")
    assert applier.is_available() is True
    kb_with_state = build_vacancy_keyboard(vacancy, can_auto_apply=applier.is_available())
    labels_with_state = [btn.text for row in kb_with_state.inline_keyboard for btn in row]
    assert "🚀 Откликнуться на hh" in labels_with_state
