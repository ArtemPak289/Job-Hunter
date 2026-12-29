"""Configure optional discovery on the trusted worker. Never prints mail or keys."""

import argparse
import asyncio
import imaplib
import os
import re
import sys
import tempfile
from getpass import getpass
from pathlib import Path

import httpx
from dotenv import set_key

from src.config import PROJECT_ROOT, Settings
from src.sources.apple_mail import message_ids
from src.sources.hh_poller import HH_API_BASE, hh_headers
from src.sources.icloud import probe


def save(path: Path, updates: dict[str, str]) -> None:
    if path.is_symlink():
        raise ValueError("Use a regular .env file")
    original = (
        path.read_bytes()
        if path.exists()
        else (PROJECT_ROOT / ".env.example").read_bytes()
    )
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        staged = Path(directory) / ".env"
        staged.write_bytes(original)
        for key, value in updates.items():
            set_key(staged, key, value)
        Settings(_env_file=staged)
        staged.chmod(0o600)
        staged.replace(path)


async def check_hh(settings: Settings) -> str:
    async with httpx.AsyncClient(
        base_url=HH_API_BASE,
        headers=hh_headers(settings),
        timeout=settings.request_timeout,
    ) as client:
        response = await client.get(
            "/vacancies",
            params={"text": "Java", "area": settings.hh_area_id, "per_page": 1},
        )
        if response.status_code in {401, 403}:
            return f"HTTP {response.status_code}. Проверь доступ к API на dev.hh.ru и HH_TOKEN в .env."
        if response.status_code == 429:
            return "Лимит запросов. Подожди перед повторной проверкой."
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return "Неожиданный ответ API"
        return f"Поиск доступен. Найдено по Java · {data.get('found', '—')}"


async def setup(path: Path, *, icloud: bool = False) -> None:
    updates: dict[str, str] = {}
    print(
        "HH получит контактный адрес в заголовке запроса. Пустая строка сохраняет текущие настройки HH."
    )
    contact = input("Контактный email для HH: ").strip()
    if contact:
        if not re.fullmatch(r"[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", contact):
            print("Проверь email. Настройки HH не изменены.")
        else:
            updates.update(
                HH_ENABLED="true", HH_USER_AGENT=f"JobHunter/1.0 ({contact})"
            )
    if icloud:
        print(
            "iCloud · чтение JobHunter. Пароль приложения будет сохранён в локальном .env (600)."
        )
        user = input("Логин IMAP iCloud (Enter — оставить прежний): ").strip()
        if user:
            if not sys.stdin.isatty():
                raise ValueError("Use a private terminal")
            password = getpass(
                "Отдельный пароль приложения Apple, созданный для Job Hunter: "
            ).strip()
            if not re.fullmatch(r"[a-zA-Z0-9]{4}(?:-[a-zA-Z0-9]{4}){3}", password):
                print(
                    "Ожидался пароль приложения вида xxxx-xxxx-xxxx-xxxx. Настройки iCloud не изменены."
                )
            else:
                updates.update(
                    ICLOUD_USER=user,
                    ICLOUD_APP_PASSWORD=password,
                    ICLOUD_ENABLED="true",
                    APPLE_MAIL_ENABLED="false",
                )
    elif sys.platform == "darwin":
        choice = (
            input(
                "Читать письма LinkedIn из локального ящика JobHunter в Apple Mail? [д/н, Enter — без изменений] "
            )
            .strip()
            .casefold()
        )
        if choice in {"да", "д", "y", "yes", "н", "нет", "n", "no"}:
            updates["APPLE_MAIL_ENABLED"] = (
                "true" if choice in {"да", "д", "y", "yes"} else "false"
            )
    if updates.get("APPLE_MAIL_ENABLED") == "true":
        updates["ICLOUD_ENABLED"] = "false"
    if updates:
        save(path, updates)
        print("Настройки сохранены в .env. Перезапусти Job Hunter после проверки.")
    c = Settings(_env_file=path)
    if c.hh_enabled:
        try:
            print("HH ·", await check_hh(c))
        except (httpx.HTTPError, ValueError) as exc:
            print("HH · Ошибка проверки ·", type(exc).__name__)
    else:
        print("HH выключен.")
    if c.icloud_enabled:
        try:
            await asyncio.to_thread(probe, c)
            print("iCloud · папка JobHunter доступна только для чтения в боте.")
        except PermissionError:
            print("iCloud · проверь логин IMAP и пароль приложения Apple.")
        except FileNotFoundError:
            print("iCloud · создай папку JobHunter на верхнем уровне iCloud Mail.")
        except (OSError, imaplib.IMAP4.error):
            print("iCloud · нет подключения к imap.mail.me.com:993.")
    if c.apple_mail_enabled:
        try:
            print("Apple Mail · Писем в JobHunter ·", len(await message_ids()))
        except FileNotFoundError:
            print("В Почте создай локальный ящик JobHunter в разделе «На моём Mac».")
        except PermissionError:
            print(
                "Разреши управление Почтой в настройках macOS → Конфиденциальность и безопасность → Автоматизация."
            )
        except (OSError, ValueError):
            print("Открой Почту на Mac и проверь локальный ящик JobHunter.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--icloud",
        action="store_true",
        help="Read the JobHunter folder from iCloud instead of local Apple Mail",
    )
    args = parser.parse_args()
    os.umask(0o077)
    try:
        asyncio.run(setup(PROJECT_ROOT / ".env", icloud=args.icloud))
    except (ValueError, OSError) as exc:
        raise SystemExit(
            "Проверь файл .env и права доступа · " + type(exc).__name__
        ) from None
