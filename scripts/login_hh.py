"""Interactive Playwright login script for tashkent.hh.uz.

Opens a visible Chromium window so you can log in manually (including SMS/email
code or CAPTCHA if hh.uz asks), prints your resume titles, and saves browser
storage state to `hh_state.json`.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import load_settings

HH_LOGIN_URL = "https://tashkent.hh.uz/account/login"
HH_RESUMES_URL = "https://tashkent.hh.uz/applicant/resumes"


async def main() -> None:
    settings = load_settings()
    state_path = settings.resolved_hh_state_path

    try:
        from playwright.async_api import async_playwright
    except ImportError:
        print(
            "Ошибка: пакет playwright не установлен.\n"
            "Выполните:\n"
            "  pip install playwright\n"
            "  playwright install chromium"
        )
        sys.exit(1)

    print(f"Открываю браузер для ручного входа на {HH_LOGIN_URL} ...")
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context(
            locale="ru-RU",
            viewport={"width": 1280, "height": 900},
        )
        page = await context.new_page()
        await page.goto(HH_LOGIN_URL, wait_until="domcontentloaded")

        print(
            "\n1. Войдите в свой аккаунт hh.uz в открывшемся окне браузера.\n"
            "2. Когда увидите личный кабинет, вернитесь сюда и нажмите Enter."
        )
        await asyncio.to_thread(input, "\nНажмите Enter, чтобы сохранить сессию hh_state.json... ")

        # Best-effort: list user's resume titles to help fill HH_RESUME_TITLE
        try:
            await page.goto(HH_RESUMES_URL, wait_until="domcontentloaded", timeout=20000)
            await page.wait_for_timeout(1500)
            titles = await page.locator('[data-qa="resume-title"]').all_inner_texts()
            clean_titles = [" ".join(t.split()) for t in titles if t.strip()]
            if clean_titles:
                print("\nНайденные резюме на hh.uz:")
                for title in clean_titles:
                    print(f"  - {title}")
                print(
                    "\nПри необходимости укажите нужное название в .env:\n"
                    f"  HH_RESUME_TITLE={clean_titles[0]}"
                )
        except Exception as exc:
            print(f"\nНе удалось автоматически прочитать список резюме: {exc}")

        state_path.parent.mkdir(parents=True, exist_ok=True)
        await context.storage_state(path=str(state_path))
        print(f"\nСессия сохранена в: {state_path}")
        print("Теперь в боте появится кнопка «🚀 Откликнуться на hh».")

        await context.close()
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
