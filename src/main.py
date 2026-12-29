import asyncio
import json
import logging
import os
import random
import signal
import time
from datetime import UTC, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

import httpx

from src.bot import JobRadarBot
from src.config import load_settings
from src.cover_letter import CoverLetterGenerator, build_llm_provider
from src.db import Database
from src.filters import VacancyFilter
from src.pipeline import VacancyPipeline
from src.sources.hh_poller import HHPoller
from src.sources.linkedin_alerts import Alerts
from src.sources.tg_folder import TGFolderListener


class Source(Protocol):
    async def poll_once(self) -> object: ...


class SafeLog(logging.Formatter):
    def format(self, r):
        # Drop third-party message bodies, tracebacks and arbitrary parameters.
        return json.dumps(
            dict(
                time=r.created,
                level=r.levelname,
                component=r.name,
                event=r.msg
                if r.name in {__name__, "src.pipeline"}
                else "library event",
                context=r.args if r.name in {__name__, "src.pipeline"} else None,
            )
        )


def classify(e):
    code = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else 0
    if (
        code in (401, 403)
        or isinstance(e, PermissionError)
        or "Unauthorized" in type(e).__name__
    ):
        return "AUTH_REQUIRED"
    if code == 429 or "FloodWait" in type(e).__name__:
        return "RATE_LIMITED"
    if isinstance(e, (TimeoutError, httpx.TransportError)):
        return "UNAVAILABLE"
    return "DEGRADED"


async def supervise(db, name, operation, interval):
    key = "source." + name
    failures = 0
    while True:
        delay = interval
        try:
            await operation()
            failures = 0
            state = "HEALTHY"
            await db.put(
                "last." + name, datetime.now(UTC).isoformat(timespec="seconds")
            )
        except Exception as e:
            state = classify(e)
            failures += 1
            delay = min(interval, 2 ** min(8, failures)) + random.random()
            if (
                state in {"AUTH_REQUIRED", "RATE_LIMITED"}
                or isinstance(e, httpx.HTTPStatusError)
                and e.response.status_code < 500
            ):
                delay = max(interval, 60, getattr(e, "seconds", 0))
                if isinstance(e, httpx.HTTPStatusError):
                    wait = e.response.headers.get("Retry-After", "")
                    if wait.isdecimal():
                        delay = max(delay, int(wait))
            logging.getLogger(__name__).warning(
                "operation failed %s %s", name, type(e).__name__
            )
        await db.put(
            key, state + " last success " + await db.value("last." + name, "never")
        )
        await asyncio.sleep(delay)


async def run():
    os.umask(0o077)
    c = load_settings()
    handler = logging.StreamHandler()
    handler.setFormatter(SafeLog())
    logging.basicConfig(level=c.log_level, handlers=[handler], force=True)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    async with Database(c.resolved_db_path) as db:
        filters = VacancyFilter.from_yaml(c.resolved_filters_path)
        p = VacancyPipeline(
            db=db,
            vacancy_filter=filters,
            cover_letter_gen=CoverLetterGenerator(
                c.resolved_profile_path, build_llm_provider(c)
            ),
            settings=c,
        )
        await p.recover()
        tg = TGFolderListener(c, p.enqueue, db)
        hh = HHPoller(c, db, filters, p.enqueue) if c.hh_enabled else None
        bot = (
            JobRadarBot(p, tg, refresh=hh.refresh if hh else None)
            if c.bot_token
            else None
        )
        sources: dict[str, tuple[Source | None, int]] = {
            "hh": (hh, 60 * c.hh_poll_interval_minutes),
            "tg": (tg if c.tg_enabled else None, 120),
            "linkedin": (
                Alerts(c.alert_dir, db, p.enqueue) if c.alert_dir else None,
                60,
            ),
        }
        tasks = []

        async def heartbeat():
            while True:
                await db.put("heartbeat", str(time.time()))
                await asyncio.sleep(30)

        async def maintenance():
            if c.app_mode != "discover" and await db.value("paused") != "1":
                await p.drain()
                now = datetime.now(ZoneInfo(c.app_timezone))
                day = now.date().isoformat()
                if bot and now.hour >= 9 and await db.value("digest") != day:
                    await bot.send(await bot.stats(time.time() - 86400))
                    await db.put("digest", day)

        async def polling():
            assert bot is not None
            await bot.dp.start_polling(
                bot.bot,
                handle_signals=False,
                close_bot_session=False,
                tasks_concurrency_limit=4,
            )

        try:
            for name, (source, interval) in sources.items():
                await db.put("source." + name, "UNAVAILABLE" if source else "DISABLED")
                if source:
                    tasks.append(
                        asyncio.create_task(
                            supervise(db, name, source.poll_once, interval)
                        )
                    )
            if bot:
                p.send_card = bot.send_vacancy_card
                tasks.append(asyncio.create_task(supervise(db, "bot", polling, 30)))
            tasks.append(asyncio.create_task(supervise(db, "worker", maintenance, 5)))
            tasks.append(asyncio.create_task(heartbeat()))
            tasks.append(asyncio.create_task(stop.wait()))
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await tg.stop()
            if hh:
                await hh.close()
            if bot:
                await bot.bot.session.close()


if __name__ == "__main__":
    asyncio.run(run())
