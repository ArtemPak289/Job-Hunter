from __future__ import annotations

import asyncio
import logging
import signal
import sys

from src.appliers.hh_playwright import HHPlaywrightApplier
from src.bot import JobRadarBot
from src.config import load_settings
from src.cover_letter import CoverLetterGenerator, build_llm_provider
from src.db import Database
from src.filters import VacancyFilter
from src.pipeline import VacancyPipeline
from src.sources.hh_poller import HHPoller
from src.sources.tg_folder import TGFolderListener

logger = logging.getLogger(__name__)


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    # Reduce noisy library logs
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telethon").setLevel(logging.WARNING)


async def run() -> None:
    settings = load_settings()
    _configure_logging(settings.log_level)

    if not settings.bot_token.strip():
        logger.error("BOT_TOKEN is missing in .env. Copy .env.example to .env and fill it in.")
        sys.exit(1)

    db = Database(settings.resolved_db_path)
    await db.connect()

    vacancy_filter = VacancyFilter.from_yaml(settings.resolved_filters_path)
    llm_provider = build_llm_provider(settings)
    cover_letter_gen = CoverLetterGenerator(
        profile_path=settings.resolved_profile_path,
        provider=llm_provider,
    )
    logger.info(
        "Initialized filter (%d include / %d exclude_title) and cover letter generator (%s).",
        len(vacancy_filter.include),
        len(vacancy_filter.exclude_title),
        cover_letter_gen.provider_label,
    )

    pipeline = VacancyPipeline(
        db=db,
        vacancy_filter=vacancy_filter,
        cover_letter_gen=cover_letter_gen,
    )
    tg_listener = TGFolderListener(settings=settings, on_vacancy=pipeline.process)
    hh_poller = HHPoller(
        settings=settings,
        db=db,
        vacancy_filter=vacancy_filter,
        on_vacancy=pipeline.process,
    )
    hh_applier = HHPlaywrightApplier(settings=settings)
    if hh_applier.is_available():
        logger.info(
            "hh.uz Playwright auto-apply enabled (state: %s).",
            hh_applier.state_path,
        )
    else:
        logger.info(
            "hh.uz Playwright state %s not found — auto-apply button will be hidden (manual mode).",
            hh_applier.state_path.name,
        )
    bot_app = JobRadarBot(
        settings=settings,
        db=db,
        cover_letter_gen=cover_letter_gen,
        hh_poller=hh_poller,
        hh_applier=hh_applier,
        tg_listener=tg_listener,
    )
    pipeline.send_card = bot_app.send_vacancy_card

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_shutdown(sig_name: str) -> None:
        if not stop_event.is_set():
            logger.info("Received %s — initiating graceful shutdown...", sig_name)
            stop_event.set()
            asyncio.create_task(bot_app.stop_polling())

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_shutdown, sig.name)
        except NotImplementedError:
            pass

    tasks: list[asyncio.Task[None]] = []
    try:
        await tg_listener.start()
        tasks.append(asyncio.create_task(hh_poller.run_forever(stop_event), name="hh_poller"))
        tasks.append(asyncio.create_task(bot_app.start_polling(), name="aiogram_bot"))

        # Wait until shutdown signal or one of the main tasks crashes
        stop_task = asyncio.create_task(stop_event.wait(), name="stop_event")
        tasks.append(stop_task)
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for finished in done:
            if finished.get_name() != "stop_event" and finished.exception() is not None:
                logger.error(
                    "Task %s terminated with error: %s",
                    finished.get_name(),
                    finished.exception(),
                )
        stop_event.set()
        await bot_app.stop_polling()
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        await tg_listener.stop()
        await hh_poller.close()
        await bot_app.close()
        await db.close()
        logger.info("Job Radar stopped cleanly.")


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
