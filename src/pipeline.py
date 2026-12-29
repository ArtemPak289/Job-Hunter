"""SQLite is the work queue. External calls never hold a database transaction."""

import asyncio
import json
import logging
import random
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable

from src.applications import Applications
from src.config import Settings
from src.cover_letter import CoverLetterGenerator
from src.db import Database
from src.filters import VacancyFilter
from src.matching import canonical, evaluate, fingerprint
from src.models import RawVacancy, VacancyRecord

logger = logging.getLogger(__name__)
CardSender = Callable[[VacancyRecord, str], Awaitable[Any]]


class VacancyPipeline:
    def __init__(
        self,
        *,
        db: Database,
        vacancy_filter: VacancyFilter,
        cover_letter_gen: CoverLetterGenerator,
        send_card: CardSender | None = None,
        settings: Settings | None = None,
    ):
        self.db = db
        self.filters = vacancy_filter
        self.gen = cover_letter_gen
        self.send_card = send_card
        self.c = settings or Settings(_env_file=None)
        self.apps = Applications(db, self.c)
        self.slots = asyncio.Semaphore(3)
        self._intake = asyncio.Lock()
        self._delivery = asyncio.Lock()

    async def recover(self) -> None:
        await self.db.conn.executescript("""
        BEGIN IMMEDIATE;
        UPDATE workflow SET phase='pending' WHERE phase='working';
        UPDATE workflow SET delivery='pending' WHERE delivery='sending';
        UPDATE applications SET status='UNKNOWN',error='interrupted' WHERE status='SUBMITTING';
        COMMIT;
        """)

        # Re-score prior unsent/sent recommendations once on a matcher upgrade.
        # Leave owner edits, submitted jobs and notification history intact.
        profile = self.gen.load_profile()
        if profile:
            for row in await self.db.rows(
                """SELECT w.id,w.raw FROM workflow w JOIN applications a USING(id)
                WHERE phase='done' AND evaluation->>'version'<3
                AND a.status='PENDING_APPROVAL'"""
            ):
                match = evaluate(
                    RawVacancy(**json.loads(row["raw"])), profile, self.filters, self.c
                )
                if match["score"] < 60:
                    await self.db.conn.execute(
                        "UPDATE workflow SET evaluation=?,phase='filtered',delivery='idle' WHERE id=?",
                        (json.dumps(match), row["id"]),
                    )
                else:
                    await self.db.conn.execute(
                        "UPDATE workflow SET evaluation=? WHERE id=?",
                        (json.dumps(match), row["id"]),
                    )

    async def enqueue(self, raw: RawVacancy) -> int | None:
        """Sources may acknowledge a checkpoint after this returns, even if LLM or bot is offline."""
        if not raw.external_id.strip() or not raw.title.strip():
            raise ValueError("Missing vacancy identity")
        if raw.published:
            try:
                published = datetime.fromisoformat(raw.published)
                if published.tzinfo is not None:
                    raw = replace(
                        raw,
                        published=published.astimezone(UTC).isoformat(
                            timespec="seconds"
                        ),
                    )
            except ValueError:
                # The matcher attaches an explicit warning, never invent a date.
                pass
        fields = asdict(raw)
        data = json.dumps(fields)
        url = canonical(raw.application_url) or canonical(raw.url)
        fp = fingerprint(raw)
        async with self._intake:
            await self.db.conn.execute(
                "INSERT INTO intake VALUES(?,?,?)", (data, url, fp)
            )
            row = await self.db.one(
                """SELECT w.id,w.raw,w.canonical,w.phase,a.status FROM aliases
              JOIN workflow w USING(id) LEFT JOIN applications a USING(id)
              WHERE source=? AND external=?""",
                str(raw.source),
                raw.external_id,
            )
            if not row:
                return None
            i = row["id"]
            old = json.loads(row["raw"])
            old.setdefault("post_links", [])
            old.setdefault("contacts", [])
            # A Telegram repost cannot replace authoritative HH data. Allow the
            # reverse to enrich an earlier Telegram-only discovery.
            same = old["source"] == raw.source and old["external_id"] == raw.external_id
            authoritative = raw.source == "hh" and old["source"] == "tg"
            if not (same or authoritative) or row["phase"] == "legacy":
                return i
            if row["status"] in {
                "UNKNOWN",
                "SUBMITTED",
                "SUBMITTING",
                "ALREADY_APPLIED",
                "CANCELLED",
            }:
                return i
            if (
                raw.source == "hh"
                and not raw.verified
                and old.get("availability") == raw.availability == "open"
            ):
                # Only a verified observation may extend the publication window.
                fields["published"] = old.get("published")
                data = json.dumps(fields)
            if raw.source == "hh" and raw.verified:
                old["verified"] = raw.verified
            if old == fields:
                if raw.verified:
                    await self.db.conn.execute(
                        "UPDATE workflow SET raw=? WHERE id=?", (data, i)
                    )
                return i
            if raw.source not in {"hh", "tg"}:
                return i
            if row["status"] == "REQUIRES_MANUAL_ACTION":
                # The owner might have applied already. Preserve reconciliation,
                # revoke the stale approval and never queue another handoff.
                await self.db.conn.execute(
                    """UPDATE workflow SET phase='filtered',delivery='idle',generation=generation+1,
                  error='changed_after_handoff',raw=? WHERE id=?""",
                    (data, i),
                )
                return i
            # A link change to a different already tracked job is ambiguous.
            # Preserve both identities and block the obsolete draft.
            if url and await self.db.one(
                "SELECT 1 FROM workflow WHERE canonical=? AND id!=?", url, i
            ):
                await self.db.conn.execute(
                    """UPDATE workflow SET phase='filtered',delivery='idle',generation=generation+1,
                   error='identity_conflict' WHERE id=?""",
                    (i,),
                )
                return i
            await self.db.conn.execute(
                """UPDATE workflow SET raw=?,canonical=?,fingerprint=?,
                generation=generation+1,phase='pending',attempts=0,due=0,delivery='idle',
                evaluation=NULL,error=NULL WHERE id=? AND NOT EXISTS
                (SELECT 1 FROM applications WHERE id=? AND status NOT IN ('PENDING_APPROVAL','APPROVED'))""",
                (data, url, fp, i, i),
            )
            return i

    async def process(self, raw: RawVacancy) -> VacancyRecord | None:
        """Synchronous-to-caller adapter for one-shot imports and existing clients."""
        i = await self.enqueue(raw)
        return await self.work(i, True) if i is not None else None

    async def drain(self) -> None:
        if self.c.app_mode == "discover" or await self.db.value("paused") == "1":
            return
        await self.apps.expire()
        rows = await self.db.rows(
            """SELECT id FROM workflow JOIN vacancies USING(id)
        WHERE status NOT IN ('skipped','applied') AND ((phase='pending' AND due<=unixepoch())
        OR (phase='done' AND delivery='pending' AND retry<=unixepoch() AND ?
            AND id IN (SELECT id FROM applications WHERE status IN ('PENDING_APPROVAL','APPROVED'))))
        ORDER BY id LIMIT 25""",
            self.send_card is not None,
        )
        await asyncio.gather(*(self.work(r[0]) for r in rows))

    async def work(self, i: int, rediscovered: bool = False) -> VacancyRecord | None:
        if self.c.app_mode == "discover":
            return None
        async with self.slots:
            if await self.db.value("paused") == "1":
                return None
            claim = await self.db.one(
                """UPDATE workflow SET phase='working' WHERE id=?
              AND phase='pending' AND due<=unixepoch() AND EXISTS
              (SELECT 1 FROM vacancies WHERE id=? AND status NOT IN ('skipped','applied'))
              RETURNING raw,generation""",
                i,
                i,
            )
            if claim and not await self._prepare(i, claim["raw"], claim["generation"]):
                return None
            if not self.send_card:
                return await self.db.get_vacancy(i) if claim else None
            async with self._delivery:
                return await self._deliver(i, self.send_card, rediscovered)

    async def _prepare(self, i: int, data: str, generation: int) -> bool:
        start = time.monotonic()
        try:
            v = RawVacancy(**json.loads(data))
            profile = self.gen.load_profile()
            match = evaluate(v, profile, self.filters, self.c)
            relevant = match["score"] >= 60 or (not profile and not match["reject"])
            if not await self.db.one(
                """UPDATE workflow SET evaluation=?,evaluated=unixepoch(),
            phase=?,error=NULL WHERE id=? AND phase='working' AND generation=? RETURNING id""",
                json.dumps(match),
                "working" if relevant else "filtered",
                i,
                generation,
            ):
                return False
            if not relevant:
                return False
            rev = (
                await self.db.one(
                    "SELECT coalesce(max(revision),0) FROM letters WHERE id=?", i
                )
            )[0]
            letter = await self.gen.compose(v, match, self.db, self.c)
            if not await self.apps.revise(i, rev, letter, generation=generation):
                # A newer observation owns its own generation. A paused or
                # skipped worker leaves its pending item for a later resume.
                await self.db.conn.execute(
                    """UPDATE workflow SET phase='pending'
                    WHERE id=? AND phase='working' AND generation=?""",
                    (i, generation),
                )
                return False
            await self.db.conn.execute(
                "UPDATE workflow SET latency=? WHERE id=? AND generation=?",
                (time.monotonic() - start, i, generation),
            )
            logger.info("prepared id=%d generation=%d", i, generation)
            return True
        except Exception as exc:
            logger.warning("processing id=%d %s", i, type(exc).__name__)
            await self.db.conn.execute(
                """UPDATE workflow SET phase=CASE WHEN attempts>=3 OR ? THEN 'failed' ELSE 'pending' END,
                attempts=attempts+1,due=unixepoch()+(2<<attempts)+?,error=?
                WHERE id=? AND phase='working' AND generation=?""",
                (
                    isinstance(exc, ValueError),
                    random.random(),
                    type(exc).__name__,
                    i,
                    generation,
                ),
            )
            return False

    async def _deliver(
        self, i: int, sender: CardSender, rediscovered: bool
    ) -> VacancyRecord | None:
        if await self.apps.expire(i):
            return None
        delivery = await self.db.one(
            """UPDATE workflow SET delivery='sending'
            WHERE id=? AND phase='done' AND delivery='pending'
            AND id IN (SELECT id FROM applications WHERE status IN ('PENDING_APPROVAL','APPROVED'))
            AND (retry<=unixepoch() OR ?) AND NOT EXISTS
              (SELECT 1 FROM state WHERE (name='paused' AND value='1')
               OR (name='bot_retry' AND CAST(value AS REAL)>unixepoch()))
            AND EXISTS(SELECT 1 FROM vacancies WHERE id=? AND status NOT IN ('skipped','applied'))
            RETURNING raw,tries,(SELECT revision FROM applications WHERE id=?)""",
            i,
            rediscovered,
            i,
            i,
        )
        if not delivery:
            return None
        v = await self.db.get_vacancy(i)
        if v is None:
            return None
        try:
            if not await sender(v, json.loads(delivery[0]).get("source_name", "")):
                raise RuntimeError("delivery")
        except Exception as exc:
            wait = getattr(exc, "retry_after", 0)
            if wait:
                await self.db.put("bot_retry", str(time.time() + wait))
            delay = max(2 ** delivery[1] + random.random(), wait)
            await self.db.conn.execute(
                """UPDATE workflow SET delivery=CASE WHEN tries>=4 OR ? THEN 'failed' ELSE 'pending' END,
                tries=tries+1,retry=unixepoch()+?,error=? WHERE id=? AND delivery='sending'
                AND (SELECT revision FROM applications WHERE id=?)=?""",
                (
                    type(exc).__name__
                    in {"TelegramForbiddenError", "TelegramBadRequest"},
                    delay,
                    type(exc).__name__,
                    i,
                    i,
                    delivery[2],
                ),
            )
            logger.warning("notification id=%d %s", i, type(exc).__name__)
            return None
        await self.db.conn.execute(
            """UPDATE workflow SET delivery='sent',error=NULL WHERE id=?
           AND delivery='sending' AND (SELECT revision FROM applications WHERE id=?)=?""",
            (i, i, delivery[2]),
        )
        return await self.db.get_vacancy(i)
