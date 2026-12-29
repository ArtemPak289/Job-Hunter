"""Optional Playwright applier for tashkent.hh.uz using saved session state.

Uses the storage state created manually via `python scripts/login_hh.py`
(`hh_state.json`). If CAPTCHA, login prompt, or employer test questions are
detected, the applier immediately aborts without trying to bypass them and
reports back to the user so they can apply manually.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from src.config import Settings
from src.models import ApplyResult

logger = logging.getLogger(__name__)

_CAPTCHA_URL_MARKERS = ("captcha", "ddos-guard")
_CAPTCHA_SELECTORS = (
    '[data-qa="account-captcha-picture"]',
    'iframe[src*="recaptcha"]',
    'iframe[src*="hcaptcha"]',
    'iframe[src*="turnstile"]',
    ".g-recaptcha",
    ".h-captcha",
    ".cf-turnstile",
)
_CAPTCHA_TEXT_MARKERS = (
    "подтвердите, что вы не робот",
    "введите код с картинки",
    "are you a robot",
    "captcha",
)

_TEST_SELECTORS = (
    '[data-qa="task-body"]',
    '[data-qa="vacancy-response-test-question"]',
    '[data-qa="vacancy-response-popup-test"]',
    '[data-qa^="task-"]',
)
_TEST_TEXT_MARKERS = (
    "ответьте на вопросы работодателя",
    "для отклика необходимо ответить на",
    "для отклика пройдите тест",
    "пройдите тест",
)


async def _page_text_lower(page: Any) -> str:
    try:
        return (await page.inner_text("body")).casefold()
    except Exception:
        return ""


async def _any_visible(page: Any, selectors: tuple[str, ...]) -> bool:
    for selector in selectors:
        try:
            loc = page.locator(selector).first
            if await loc.is_visible(timeout=400):
                return True
        except Exception:
            continue
    return False


async def _detect_captcha(page: Any) -> bool:
    url = (getattr(page, "url", "") or "").casefold()
    if any(marker in url for marker in _CAPTCHA_URL_MARKERS):
        return True
    if await _any_visible(page, _CAPTCHA_SELECTORS):
        return True
    body = await _page_text_lower(page)
    return any(marker in body for marker in _CAPTCHA_TEXT_MARKERS)


async def _detect_login_required(page: Any) -> bool:
    url = (getattr(page, "url", "") or "").casefold()
    if "/account/login" in url:
        return True
    return await _any_visible(page, ('[data-qa="account-login-submit"]',))


async def _detect_test_questions(page: Any) -> bool:
    if await _any_visible(page, _TEST_SELECTORS):
        return True
    body = await _page_text_lower(page)
    return any(marker in body for marker in _TEST_TEXT_MARKERS)


async def _select_resume_by_title(page: Any, resume_title: str) -> tuple[bool, str]:
    """Select resume matching HH_RESUME_TITLE. Returns (ok, error_message)."""
    target = resume_title.strip().casefold()
    if not target:
        return True, ""

    candidate_selectors = (
        '[data-qa="vacancy-response-popup-resume-item"]',
        '[data-qa^="resume-item"]',
        '[data-qa="resume-title"]',
        'label:has(input[name="resume"])',
    )

    visible_titles: list[str] = []
    for selector in candidate_selectors:
        try:
            locator = page.locator(selector)
            count = await locator.count()
        except Exception:
            continue
        if count == 0:
            continue

        for idx in range(count):
            item = locator.nth(idx)
            try:
                if not await item.is_visible(timeout=300):
                    continue
                text = (await item.inner_text()).strip()
            except Exception:
                continue
            if not text:
                continue
            normalized = " ".join(text.split())
            if normalized not in visible_titles:
                visible_titles.append(normalized)
            if target in normalized.casefold():
                try:
                    await item.click(timeout=5000)
                    await page.wait_for_timeout(400)
                    return True, ""
                except Exception as exc:
                    return False, f"Не удалось выбрать резюме «{resume_title}»: {exc}"

    if visible_titles:
        available = ", ".join(f"«{t}»" for t in visible_titles[:6])
        return (
            False,
            f"Не найдено резюме с названием «{resume_title}». Доступные: {available}. "
            "Проверьте HH_RESUME_TITLE в .env.",
        )

    # No resume selector list visible — hh may auto-pick the only resume
    return True, ""


class HHPlaywrightApplier:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = asyncio.Lock()

    @property
    def state_path(self) -> Path:
        return self.settings.resolved_hh_state_path

    def is_available(self) -> bool:
        return self.state_path.is_file()

    async def apply_to_vacancy(
        self,
        vacancy_url: str,
        cover_letter: str,
    ) -> ApplyResult:
        if not self.is_available():
            return ApplyResult(
                ok=False,
                requires_manual=True,
                message=(
                    f"Файл сессии {self.state_path.name} не найден. "
                    "Запустите `python scripts/login_hh.py` или откликнитесь вручную."
                ),
            )

        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return ApplyResult(
                ok=False,
                requires_manual=True,
                message=(
                    "Пакет playwright не установлен. Выполните "
                    "`pip install playwright && playwright install chromium`."
                ),
            )

        async with self._lock:
            browser: Any = None
            context: Any = None
            try:
                async with async_playwright() as p:
                    browser = await p.chromium.launch(
                        headless=self.settings.hh_playwright_headless,
                    )
                    context = await browser.new_context(
                        storage_state=str(self.state_path),
                        locale="ru-RU",
                        viewport={"width": 1280, "height": 900},
                    )
                    page = await context.new_page()
                    page.set_default_timeout(15000)

                    logger.info("Opening hh.uz vacancy via Playwright: %s", vacancy_url)
                    await page.goto(vacancy_url, wait_until="domcontentloaded", timeout=30000)
                    await page.wait_for_timeout(1200)

                    if await _detect_captcha(page):
                        return ApplyResult(
                            ok=False,
                            requires_manual=True,
                            message=(
                                "Обнаружена капча на hh.uz — автоотклик отменён. "
                                "Откройте вакансию по ссылке и откликнитесь вручную."
                            ),
                        )

                    if await _detect_login_required(page):
                        return ApplyResult(
                            ok=False,
                            requires_manual=True,
                            message=(
                                "Сессия hh_state.json истекла (требуется вход). "
                                "Запустите заново `python scripts/login_hh.py`."
                            ),
                        )

                    # Already applied check
                    if await _any_visible(page, ('[data-qa="vacancy-response-link-view-topic"]',)):
                        return ApplyResult(
                            ok=True,
                            already_applied=True,
                            message="Вы уже откликались на эту вакансию.",
                        )

                    # Click the Apply button
                    apply_btn = page.locator(
                        '[data-qa="vacancy-response-link-top"], [data-qa="vacancy-response-link-bottom"]'
                    ).first
                    if not await apply_btn.is_visible(timeout=5000):
                        body = await _page_text_lower(page)
                        if "вы откликнулись" in body:
                            return ApplyResult(
                                ok=True,
                                already_applied=True,
                                message="Вы уже откликались на эту вакансию.",
                            )
                        return ApplyResult(
                            ok=False,
                            requires_manual=True,
                            message=(
                                "Кнопка «Откликнуться» не найдена (возможно, вакансия в архиве "
                                "или требует ручного отклика)."
                            ),
                        )

                    await apply_btn.click()
                    await page.wait_for_timeout(1200)

                    # Optional relocation warning modal
                    relocation_btn = page.locator('[data-qa="relocation-warning-confirm"]').first
                    try:
                        if await relocation_btn.is_visible(timeout=1500):
                            await relocation_btn.click()
                            await page.wait_for_timeout(1000)
                    except Exception:
                        pass

                    if await _detect_captcha(page):
                        return ApplyResult(
                            ok=False,
                            requires_manual=True,
                            message=(
                                "Обнаружена капча при открытии формы отклика — отклик отменён. "
                                "Откликнитесь вручную по ссылке."
                            ),
                        )

                    if await _detect_login_required(page):
                        return ApplyResult(
                            ok=False,
                            requires_manual=True,
                            message=(
                                "Требуется повторный вход на hh.uz. "
                                "Запустите `python scripts/login_hh.py`."
                            ),
                        )

                    if await _detect_test_questions(page):
                        return ApplyResult(
                            ok=False,
                            requires_manual=True,
                            message=(
                                "Обнаружены вопросы теста работодателя — отклик отменён. "
                                "Откройте вакансию по ссылке и откликнитесь вручную."
                            ),
                        )

                    # Select resume by HH_RESUME_TITLE
                    resume_ok, resume_err = await _select_resume_by_title(
                        page, self.settings.hh_resume_title
                    )
                    if not resume_ok:
                        return ApplyResult(
                            ok=False,
                            requires_manual=True,
                            message=resume_err,
                        )

                    # Fill cover letter if provided
                    letter_text = cover_letter.strip()
                    if letter_text:
                        letter_input = page.locator(
                            '[data-qa="vacancy-response-popup-form-letter-input"], '
                            'textarea[name="letter"]'
                        ).first
                        letter_visible = False
                        try:
                            letter_visible = await letter_input.is_visible(timeout=1500)
                        except Exception:
                            letter_visible = False

                        if not letter_visible:
                            toggle = page.locator('[data-qa="vacancy-response-letter-toggle"]').first
                            try:
                                if await toggle.is_visible(timeout=2000):
                                    await toggle.click()
                                    await page.wait_for_timeout(500)
                            except Exception:
                                pass

                        try:
                            if await letter_input.is_visible(timeout=3000):
                                await letter_input.fill(letter_text)
                        except Exception as exc:
                            logger.warning("Could not fill cover letter input: %s", exc)

                    # Submit application
                    submit_btn = page.locator(
                        '[data-qa="vacancy-response-submit-popup"], '
                        '[data-qa="vacancy-response-letter-submit"]'
                    ).first
                    if not await submit_btn.is_visible(timeout=3000):
                        return ApplyResult(
                            ok=False,
                            requires_manual=True,
                            message=(
                                "Кнопка отправки отклика в форме не найдена — проверьте вакансию вручную."
                            ),
                        )

                    await submit_btn.click()
                    await page.wait_for_timeout(1800)

                    # Re-check post-submit state for CAPTCHA or screening test
                    if await _detect_captcha(page):
                        return ApplyResult(
                            ok=False,
                            requires_manual=True,
                            message=(
                                "После нажатия «Откликнуться» появилась капча — отклик отменён. "
                                "Завершите его вручную."
                            ),
                        )

                    if await _detect_test_questions(page):
                        return ApplyResult(
                            ok=False,
                            requires_manual=True,
                            message=(
                                "hh.uz запросил ответы на тест работодателя — отклик отменён. "
                                "Завершите его вручную по ссылке."
                            ),
                        )

                    # Confirm submission
                    confirmed = await _any_visible(
                        page,
                        ('[data-qa="vacancy-response-link-view-topic"]',),
                    )
                    if not confirmed:
                        body_after = await _page_text_lower(page)
                        confirmed = (
                            "отклик отправлен" in body_after
                            or "вы откликнулись" in body_after
                            or not await submit_btn.is_visible(timeout=500)
                        )

                    if not confirmed:
                        return ApplyResult(
                            ok=False,
                            requires_manual=True,
                            message=(
                                "Не удалось подтвердить отправку отклика — проверьте статус на hh.uz."
                            ),
                        )

                    # Persist refreshed cookies/localStorage
                    try:
                        await context.storage_state(path=str(self.state_path))
                    except Exception as exc:
                        logger.warning("Could not refresh %s: %s", self.state_path, exc)

                    return ApplyResult(ok=True, message="Отклик успешно отправлен через Playwright.")
            except Exception as exc:
                logger.exception("Playwright apply failed for %s: %s", vacancy_url, exc)
                return ApplyResult(
                    ok=False,
                    requires_manual=True,
                    message=f"Ошибка Playwright: {exc}",
                )
            finally:
                if context is not None:
                    try:
                        await context.close()
                    except Exception:
                        pass
                if browser is not None:
                    try:
                        await browser.close()
                    except Exception:
                        pass
