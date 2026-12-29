"""Opt-in per-user macOS launch agent, without credentials in the plist."""

import argparse
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

from src.config import PROJECT_ROOT, load_settings
from src.health import healthy
from src.main import worker_lock

LABEL = "local.jobhunter.worker"


def definition(root: Path) -> dict:
    return {
        "Label": LABEL,
        "WorkingDirectory": str(root),
        "ProgramArguments": [str(root / ".venv" / "bin" / "python"), "-m", "src.main"],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 60,
        "ExitTimeOut": 35,
        "ProcessType": "Background",
    }


def launch(*args: str) -> bool:
    return (
        subprocess.run(
            ["/bin/launchctl", *args], capture_output=True, check=False
        ).returncode
        == 0
    )


def manage(action: str, root: Path, home: Path) -> None:
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LABEL}"
    plist = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    loaded = launch("print", service)
    if action == "status":
        print("Автозапуск включён" if loaded else "Служба не загружена")
        print("Бот работает" if healthy() else "Нет сигнала от процесса")
        return
    if plist.is_symlink() or (
        plist.exists() and plistlib.loads(plist.read_bytes()) != definition(root)
    ):
        raise SystemExit(
            "Уже есть другая конфигурация Job Hunter. Проверь ~/Library/LaunchAgents."
        )
    if loaded:
        if not plist.exists() or not launch("bootout", service):
            raise SystemExit("Не удалось остановить прежнюю службу.")
    if action == "stop":
        plist.unlink(missing_ok=True)
        print("Служба и автозапуск отключены. Настройки и база сохранены.")
        return
    if not (root / ".venv/bin/python").is_file() or not (root / ".env").is_file():
        raise SystemExit(
            "Сначала создай .env и выполни uv sync --locked --python 3.12."
        )
    # Never start a second worker on an existing database.
    db_path = load_settings().resolved_db_path.resolve()
    for _ in range(40 if loaded else 1):
        try:
            with worker_lock(db_path):
                break
        except RuntimeError:
            time.sleep(0.5)
    else:
        raise SystemExit(
            "Останови запущенный вручную процесс через Ctrl+C и повтори команду."
        )
    plist.parent.mkdir(parents=True, exist_ok=True)
    if not plist.exists():
        with plist.open("xb") as stream:
            plistlib.dump(definition(root), stream)
    if not launch("bootstrap", domain, str(plist)):
        raise SystemExit("Не удалось запустить службу. Проверь разрешения macOS.")
    for _ in range(30):
        time.sleep(1)
        if healthy():
            print("Job Hunter работает. Автозапуск при входе включён.")
            return
    raise SystemExit(
        "Служба загружена, но нет сигнала. Отключи её через stop и проверь запуск из терминала."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "stop", "status"])
    args = parser.parse_args()
    if sys.platform != "darwin":
        raise SystemExit("Только для macOS.")
    os.umask(0o077)
    manage(args.action, PROJECT_ROOT, Path.home())
