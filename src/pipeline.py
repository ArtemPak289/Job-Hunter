import asyncio
import json
import logging
import random
import time
from dataclasses import asdict

from src.applications import Applications
from src.config import Settings
from src.matching import canonical, evaluate, fingerprint
from src.models import RawVacancy


class VacancyPipeline:
    def __init__(
        self, *, db, vacancy_filter, cover_letter_gen, send_card=None, settings=None
    ):
        self.db = db
        self.filters = vacancy_filter
        self.gen = cover_letter_gen
        self.send_card = send_card
        self.c = settings or Settings(_env_file=None)
        self.apps = Applications(db, self.c)
        self.slots = asyncio.Semaphore(3)

    async def recover(self):
        await self.db.conn.executescript("""
        UPDATE workflow SET phase='pending' WHERE phase='working';
        UPDATE workflow SET delivery='pending' WHERE delivery='sending';
        UPDATE applications SET status='UNKNOWN',error='interrupted' WHERE status='SUBMITTING';
        """)

    async def process(self, raw: RawVacancy):
        url = canonical(raw.application_url) or canonical(raw.url)
        data = json.dumps(asdict(raw))
        await self.db.conn.execute(
            "INSERT INTO intake VALUES(?,?,?)", (data, url, fingerprint(raw))
        )
        row = await self.db.one(
            "SELECT id FROM aliases WHERE source=? AND external=?",
            str(raw.source),
            raw.external_id,
        )
        if not row:
            return None
        i = row[0]
        if raw.source == "tg":
            await self.db.conn.execute(
                """UPDATE workflow SET raw=?,canonical=?,fingerprint=?,phase='pending',attempts=0,due=0,delivery='idle'
            WHERE id=? AND raw!=? AND raw->>'source'='tg' AND raw->>'external_id'=? AND phase!='working'
            AND NOT EXISTS(SELECT 1 FROM applications WHERE id=? AND status NOT IN ('PENDING_APPROVAL','APPROVED'))""",
                (data, url, fingerprint(raw), i, data, raw.external_id, i),
            )
        return await self.work(i, True)

    async def drain(self):
        rows = await self.db.rows(
            """SELECT id FROM workflow WHERE (phase='pending' AND due<=unixepoch())
        OR (delivery='pending' AND retry<=unixepoch() AND ?) ORDER BY id LIMIT 25""",
            self.send_card is not None,
        )
        for row in rows:
            await self.work(row[0])

    async def work(self, i, rediscovered=False):
        if self.c.app_mode == "discover" or await self.db.value("paused") == "1":
            return None
        async with self.slots:
            claim = await self.db.one(
                "UPDATE workflow SET phase='working' WHERE id=? AND phase='pending' AND due<=unixepoch() RETURNING raw",
                i,
            )
            if claim:
                start = time.monotonic()
                try:
                    v = RawVacancy(**json.loads(claim[0]))
                    match = evaluate(v, self.gen.load_profile(), self.filters, self.c)
                    relevant = match["score"] >= 60 or (
                        not self.gen.load_profile() and not match["reject"]
                    )
                    await self.db.conn.execute(
                        "UPDATE vacancies SET title=?,company=?,raw_text=?,url=?,salary=?,has_test=? WHERE id=?",
                        (
                            v.title,
                            v.company,
                            v.raw_text,
                            v.url,
                            v.salary,
                            v.has_test,
                            i,
                        ),
                    )
                    await self.db.conn.execute(
                        "UPDATE workflow SET evaluation=?,evaluated=unixepoch(),phase=? WHERE id=?",
                        (json.dumps(match), "working" if relevant else "filtered", i),
                    )
                    if not relevant:
                        await self.db.conn.execute(
                            "UPDATE applications SET status='CANCELLED',approved=NULL WHERE id=? AND status IN ('APPROVED','PENDING_APPROVAL')",
                            (i,),
                        )
                        return None
                    rev = (
                        await self.db.one(
                            "SELECT coalesce(max(revision),0) FROM letters WHERE id=?",
                            i,
                        )
                    )[0]
                    if not await self.apps.revise(
                        i, rev, await self.gen.compose(v, match, self.db, self.c)
                    ):
                        raise ValueError("revision conflict")
                    await self.db.conn.execute(
                        "UPDATE workflow SET latency=? WHERE id=?",
                        (time.monotonic() - start, i),
                    )
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        "processing id=%d %s", i, type(exc).__name__
                    )
                    await self.db.conn.execute(
                        """UPDATE workflow SET phase=CASE WHEN attempts>=3 OR ? THEN 'failed' ELSE 'pending' END,
                    attempts=attempts+1,due=unixepoch()+ (2<<attempts)+?,error=? WHERE id=?""",
                        (
                            isinstance(exc, ValueError),
                            random.random(),
                            type(exc).__name__,
                            i,
                        ),
                    )
                    return None
            if not self.send_card:
                return await self.db.get_vacancy(i) if claim else None
            delivery = await self.db.one(
                """UPDATE workflow SET delivery='sending' WHERE id=? AND delivery='pending'
            AND (retry<=unixepoch() OR ?) RETURNING raw,tries,(SELECT revision FROM applications WHERE id=?)""",
                i,
                rediscovered,
                i,
            )
            if not delivery:
                return None
            try:
                if not await self.send_card(
                    await self.db.get_vacancy(i), json.loads(delivery[0])["source_name"]
                ):
                    raise RuntimeError("delivery")
            except Exception as exc:
                delay = max(
                    2 ** delivery[1] + random.random(), getattr(exc, "retry_after", 0)
                )
                await self.db.conn.execute(
                    """UPDATE workflow SET delivery=CASE WHEN tries>=4 OR ? THEN 'failed' ELSE 'pending' END,
                tries=tries+1,retry=unixepoch()+?,error=? WHERE id=? AND delivery='sending'""",
                    (
                        type(exc).__name__
                        in {"TelegramForbiddenError", "TelegramBadRequest"},
                        delay,
                        type(exc).__name__,
                        i,
                    ),
                )
                await self.db.conn.execute(
                    "UPDATE vacancies SET status='send_failed' WHERE id=? AND status='new'",
                    (i,),
                )
                return None
            await self.db.conn.execute(
                "UPDATE workflow SET delivery='sent',error=NULL WHERE id=? AND delivery='sending' AND (SELECT revision FROM applications WHERE id=?)=?",
                (i, i, delivery[2]),
            )
            await self.db.conn.execute(
                "UPDATE vacancies SET status='new' WHERE id=? AND status='send_failed'",
                (i,),
            )
            return await self.db.get_vacancy(i)
