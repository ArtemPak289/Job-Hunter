from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from src.cover_letter import CoverLetterGenerator
from src.db import Database
from src.filters import VacancyFilter
from src.models import RawVacancy, VacancyRecord, VacancyStatus

logger = logging.getLogger(__name__)

CardSender = Callable[[VacancyRecord, str], Awaitable[Any]]


class VacancyPipeline:
    """Coordinates deduplication -> filtering -> cover letter -> DB -> bot notification."""

    def __init__(
        self,
        *,
        db: Database,
        vacancy_filter: VacancyFilter,
        cover_letter_gen: CoverLetterGenerator,
        send_card: CardSender | None = None,
    ) -> None:
        self.db = db
        self.vacancy_filter = vacancy_filter
        self.cover_letter_gen = cover_letter_gen
        self.send_card = send_card

    async def process(self, raw: RawVacancy) -> VacancyRecord | None:
        # 1. Deduplicate before expensive LLM call (allow retrying send_failed)
        existing = await self.db.get_vacancy_by_external_id(raw.source, raw.external_id)
        if existing is not None:
            if existing.status != VacancyStatus.SEND_FAILED:
                logger.debug("Skipping duplicate vacancy %s:%s", raw.source, raw.external_id)
                return None
            logger.info(
                "Retrying delivery for previously failed vacancy id=%d (%s:%s)",
                existing.id,
                raw.source,
                raw.external_id,
            )
            record = existing
            if not record.cover_letter.strip():
                cover_letter = await self.cover_letter_gen.generate(
                    title=raw.title,
                    company=raw.company,
                    raw_text=raw.raw_text,
                )
                await self.db.update_cover_letter(record.id, cover_letter)
                record = await self.db.get_vacancy(record.id) or record
        else:
            # 2. Filter against profile rules
            result = self.vacancy_filter.evaluate(
                title=raw.title,
                raw_text=raw.raw_text,
                experience=raw.experience,
            )
            if not result.matched:
                logger.debug(
                    "Filtered out %s:%s (%r) — %s",
                    raw.source,
                    raw.external_id,
                    raw.title,
                    result.reason,
                )
                return None

            logger.info(
                "Matched vacancy %s:%s %r (keywords: %s)",
                raw.source,
                raw.external_id,
                raw.title,
                ", ".join(result.matched_keywords),
            )

            # 3. Generate cover letter
            cover_letter = await self.cover_letter_gen.generate(
                title=raw.title,
                company=raw.company,
                raw_text=raw.raw_text,
            )

            # 4. Persist in SQLite (race-safe INSERT OR IGNORE)
            created = await self.db.add_vacancy(
                source=raw.source,
                external_id=raw.external_id,
                title=raw.title,
                company=raw.company,
                salary=raw.salary,
                url=raw.url,
                raw_text=raw.raw_text,
                has_test=raw.has_test,
                cover_letter=cover_letter,
                status=VacancyStatus.NEW,
            )
            if created is None:
                return None
            record = created

        # 5. Send notification card (mark send_failed if undelivered so it can be retried)
        if self.send_card is not None:
            try:
                delivered = await self.send_card(record, raw.source_name)
            except Exception as exc:
                logger.exception(
                    "Failed to send card for vacancy id=%d (%s:%s): %s",
                    record.id,
                    record.source,
                    record.external_id,
                    exc,
                )
                await self.db.update_status(record.id, VacancyStatus.SEND_FAILED)
                return None
            if delivered is None:
                logger.warning(
                    "Card sender returned None for vacancy id=%d (%s:%s) — marking send_failed.",
                    record.id,
                    record.source,
                    record.external_id,
                )
                await self.db.update_status(record.id, VacancyStatus.SEND_FAILED)
                return None
            if record.status == VacancyStatus.SEND_FAILED:
                await self.db.update_status(record.id, VacancyStatus.NEW)
                record = await self.db.get_vacancy(record.id) or record
        return record
