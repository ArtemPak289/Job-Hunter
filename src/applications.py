"""Only injected, explicitly authorized connectors may cross the submission boundary."""

import asyncio
import json
from datetime import UTC, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from src.config import Settings
from src.db import Database
from src.matching import digest


class Connector(Protocol):
    async def verify(self, vacancy_id: int, resume: str) -> bool:
        """Confirm platform permission, identity, eligibility, availability, resume and no screening."""
        ...

    async def submit(
        self, vacancy_id: int, resume: str, content: str, key: str
    ) -> str | None:
        """Return verified confirmation or None."""
        ...


class Applications:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.c = settings

    def midnight(self) -> float:
        return (
            datetime.now(ZoneInfo(self.c.app_timezone))
            .replace(hour=0, minute=0, second=0, microsecond=0)
            .timestamp()
        )

    async def revise(
        self, i: int, revision: int, letter: list[str], *, generation: int | None = None
    ) -> bool:
        if self.c.app_mode == "discover":
            return False
        # Worker writes must still own this generation. Owner edits are allowed
        # only after preparation and before handoff.
        if len(letter) != 6 or not letter[0].strip() or len(letter[0]) > 2500:
            return False
        return bool(
            await self.db.one(
                """INSERT INTO letters(id,revision,content,language,provider,model,prompt,profile)
        SELECT ?,?,?,?,?,?,?,? WHERE coalesce((SELECT max(revision) FROM letters WHERE id=?),0)=?
        AND NOT EXISTS(SELECT 1 FROM state WHERE name='paused' AND value='1')
        AND EXISTS(SELECT 1 FROM workflow JOIN vacancies USING(id) WHERE id=?
            AND status IN ('new','saved','send_failed')
            AND ((? IS NULL AND phase='done') OR (generation=? AND phase='working')))
        AND NOT EXISTS(SELECT 1 FROM applications WHERE id=? AND status NOT IN ('APPROVED','PENDING_APPROVAL'))
        RETURNING id""",
                i,
                revision + 1,
                *letter,
                i,
                revision,
                i,
                generation,
                generation,
                i,
            )
        )

    async def expire(self, i: int | None = None) -> bool:
        """Enforce the current age policy even after a pause or restart."""
        cutoff = datetime.now(UTC).timestamp() - self.c.vacancy_max_age_hours * 3600
        return bool(
            await self.db.rows(
                """
        UPDATE workflow SET phase='filtered',delivery='idle',generation=generation+1,
        evaluation=json_set(coalesce(evaluation,'{}'),'$.score',0,'$.category','Low',
            '$.reject',json_array('expired'),'$.explanation','Publication exceeds age limit')
        WHERE (? IS NULL OR id=?) AND phase='done' AND
        unixepoch(raw->>'published') < ?
        AND id IN (SELECT id FROM applications WHERE status IN ('APPROVED','PENDING_APPROVAL'))
        RETURNING id""",
                i,
                i,
                cutoff,
            )
        )

    async def approve(self, i: int, revision: int) -> bool:
        if self.c.app_mode == "discover":
            return False
        if await self.expire(i):
            return False
        return bool(
            await self.db.one(
                """UPDATE applications SET status='APPROVED',approved=unixepoch(),resume=?
        WHERE id=? AND revision=? AND status='PENDING_APPROVAL' AND
        NOT EXISTS(SELECT 1 FROM state WHERE name='paused' AND value='1')
        AND EXISTS(SELECT 1 FROM vacancies JOIN workflow USING(id) WHERE id=? AND phase='done' AND status IN ('new','saved','send_failed')) RETURNING id""",
                self.c.resume_ref,
                i,
                revision,
                i,
            )
        )

    async def apply(
        self, i: int, revision: int, connector: Connector | None = None
    ) -> str:
        if self.c.app_mode == "discover":
            return "Discovery only"
        if await self.expire(i):
            return "Expired vacancy"
        row = await self.db.one(
            """SELECT a.*,l.content,l.profile,w.raw,w.evaluation,w.generation FROM applications a
        JOIN letters l USING(id,revision) JOIN workflow w USING(id)
        WHERE a.id=? AND revision=? AND a.status='APPROVED' AND l.approved=1""",
            i,
            revision,
        )
        if not row:
            return "No current approval"

        raw = json.loads(row["raw"])
        match = json.loads(row["evaluation"] or '{"warnings":["legacy"]}')
        if (
            raw.get("availability") in {"archived", "expired", "closed", "deleted"}
            or raw.get("eligible") is False
            or match.get("reject")
        ):
            await self.track(i, "cancelled")
            return "Ineligible or closed"
        profile_path = self.c.resolved_profile_path
        current_profile = (
            digest(profile_path.read_text()) if profile_path.is_file() else None
        )
        allowed = (
            current_profile is not None
            and current_profile == row["profile"]
            and connector is not None
            and not self.c.dry_run
            and self.c.app_mode == "approved_apply"
            and bool((row["resume"] or "").strip())
            and row["resume"] == self.c.resume_ref
            and not raw["has_test"]
            and raw["eligible"] is True
            and raw["availability"] == "open"
            and not match["warnings"]
            and not match["reject"]
        )
        if allowed and connector:
            try:
                async with asyncio.timeout(self.c.request_timeout):
                    allowed = (await connector.verify(i, row["resume"])) is True
            except Exception:
                allowed = False
        if await self.expire(i):
            return "Expired vacancy"
        target = "SUBMITTING" if allowed else "REQUIRES_MANUAL_ACTION"
        if not await self.db.one(
            """UPDATE applications SET status=?,attempts=attempts+?,method=?
        WHERE id=? AND revision=? AND status='APPROVED'
        AND NOT EXISTS(SELECT 1 FROM state WHERE name='paused' AND value='1')
        AND EXISTS(SELECT 1 FROM vacancies JOIN workflow USING(id) WHERE id=? AND phase='done' AND status IN ('new','saved','send_failed'))
        AND EXISTS(SELECT 1 FROM workflow WHERE id=? AND generation=?)
        AND (SELECT count(*) FROM reservations WHERE at>=?)<?
        RETURNING id""",
            target,
            int(bool(allowed)),
            "connector" if allowed else "manual",
            i,
            revision,
            i,
            i,
            row["generation"],
            self.midnight(),
            self.c.max_applications_per_day,
        ):
            return "Paused, daily limit or stale approval"
        if not allowed or connector is None:
            return target
        error = None
        try:
            async with asyncio.timeout(self.c.request_timeout):
                ref = await connector.submit(
                    i, row["resume"], row["content"], row["identity"]
                )
        except Exception as exc:
            ref = None
            error = type(exc).__name__
        status = "SUBMITTED" if isinstance(ref, str) and ref.strip() else "UNKNOWN"
        await self.db.conn.execute(
            """UPDATE applications SET status=?,confirmation=?,error=?,
        submitted=CASE WHEN ?='SUBMITTED' THEN unixepoch() END WHERE id=? AND status='SUBMITTING'""",
            (status, ref if status == "SUBMITTED" else None, error, status, i),
        )
        return status

    async def track(self, i: int, stage: str) -> bool:
        if self.c.app_mode == "discover":
            return False
        if stage == "not_sent":
            # An explicit reconciliation closes the uncertain attempt. Do not
            # free the reservation or re-enter the approval queue.
            return bool(
                await self.db.one(
                    """UPDATE applications SET status='FAILED',
                approved=NULL,error='owner_confirmed_not_sent'
                WHERE id=? AND status='UNKNOWN' RETURNING id""",
                    i,
                )
            )
        if stage == "submitted":
            return bool(
                await self.db.one(
                    """UPDATE applications SET status='SUBMITTED',submitted=unixepoch(),confirmation='owner'
            WHERE id=? AND status IN ('UNKNOWN','REQUIRES_MANUAL_ACTION') RETURNING id""",
                    i,
                )
            )
        if stage == "cancelled":
            return bool(
                await self.db.one(
                    "UPDATE applications SET status='CANCELLED',approved=NULL WHERE id=? AND status IN ('PENDING_APPROVAL','APPROVED','REQUIRES_MANUAL_ACTION') RETURNING id",
                    i,
                )
            )
        if stage not in {"viewed", "interview", "rejected", "offer", "withdrawn"}:
            return False
        return bool(
            await self.db.one(
                "UPDATE applications SET stage=? WHERE id=? AND status IN ('SUBMITTED','ALREADY_APPLIED') AND coalesce(stage,'') NOT IN ('rejected','withdrawn') RETURNING id",
                stage,
                i,
            )
        )

    async def record_manual(self, i: int, revision: int) -> bool:
        """Record the owner's explicit confirmation. No submission, approval or reservation."""
        if self.c.app_mode == "discover":
            return False
        return bool(
            await self.db.one(
                """UPDATE applications SET status='SUBMITTED',submitted=unixepoch(),
               confirmation='owner',method='manual'
            WHERE id=? AND revision=? AND status IN ('PENDING_APPROVAL','APPROVED','REQUIRES_MANUAL_ACTION')
            AND EXISTS(SELECT 1 FROM workflow JOIN vacancies USING(id)
                WHERE id=? AND phase='done' AND status NOT IN ('skipped','applied'))
            RETURNING id""",
                i,
                revision,
                i,
            )
        )
