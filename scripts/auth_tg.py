"""Interactive first-time login for Telethon (READ-ONLY userbot) and folder check."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Allow running directly as `python scripts/auth_tg.py`
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telethon import TelegramClient

from src.config import load_settings
from src.sources.tg_folder import resolve_folder_peers


async def main() -> None:
    settings = load_settings()
    if not settings.tg_enabled:
        print(
            "Ошибка: задайте TG_API_ID и TG_API_HASH в .env "
            "(https://my.telegram.org -> API development tools)."
        )
        sys.exit(1)

    assert settings.tg_api_id is not None
    session_path = str(settings.resolved_tg_session_path)
    print(f"Подключение Telethon (сессия: {session_path}.session)...")

    client = TelegramClient(
        session_path,
        settings.tg_api_id,
        settings.tg_api_hash,
    )
    await client.start()
    try:
        me = await client.get_me()
        username = f"@{me.username}" if getattr(me, "username", None) else "(без username)"
        print(f"Успешный вход: {me.first_name} {username} (id={me.id})\n")

        chats, all_folders = await resolve_folder_peers(client, settings.tg_folder_name)
        print("Доступные папки Telegram:")
        if all_folders:
            for name in all_folders:
                marker = " <-- выбрана" if name.casefold() == settings.tg_folder_name.strip().casefold() else ""
                print(f"  - {name}{marker}")
        else:
            print("  (папки не найдены)")

        print(f"\nКаналы/чаты внутри папки '{settings.tg_folder_name}':")
        if chats:
            for chat in chats:
                print(f"  - {chat.display_name} [chat_id={chat.chat_id}]")
            print(f"\nИтого отслеживается: {len(chats)}")
        else:
            print("  (пусто или папка не найдена — проверьте TG_FOLDER_NAME в .env)")
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
