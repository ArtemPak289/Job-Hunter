"""Owner-facing activity reports. Each event has its own timestamp."""

from datetime import datetime
from zoneinfo import ZoneInfo

from src.config import Settings
from src.db import Database

_ACTIVITY = """
WITH events AS (
  SELECT id,
    max(status IN ('interview','offer','rejected')) response,
    max(status='interview') interview,
    max(status IN ('FAILED','UNKNOWN')) failed
  FROM history WHERE at>=?1 GROUP BY id
), prepared AS (
  SELECT id,min(created) at FROM letters GROUP BY id
)
SELECT v.source, sum(unixepoch(v.created_at)>=?1) total,
  sum(coalesce(unixepoch(v.created_at)>=?1 AND w.evaluation->>'score'>=60,0)) relevant,
  sum(coalesce(p.at>=?1,0)) prepared,
  sum(coalesce(a.submitted>=?1,0)) submitted,
  sum(coalesce(a.status='REQUIRES_MANUAL_ACTION',0)) manual,
  sum(coalesce(e.failed,0) OR coalesce(w.failed_at>=?1,0)) failures,
  sum(coalesce(e.response,0)) responses, sum(coalesce(e.interview,0)) interviews,
  round(avg(CASE WHEN w.evaluated>=?1 THEN w.latency END),2) seconds
FROM vacancies v LEFT JOIN workflow w USING(id)
 LEFT JOIN applications a USING(id) LEFT JOIN events e USING(id)
 LEFT JOIN prepared p USING(id)
GROUP BY v.source ORDER BY v.source
"""


async def activity(db: Database, settings: Settings, since: float = 0) -> str:
    rows = await db.rows(_ACTIVITY, since)
    today = datetime.now(ZoneInfo(settings.app_timezone)).date().isoformat()
    usage = await db.one("SELECT requests FROM usage WHERE day=?", today)
    lines = [f"Daily LLM requests {usage[0] if usage else 0}/{settings.request_limit}"]
    for row in rows:
        lines.append(
            " • ".join(f"{k} {row[k]}" for k in row.keys() if row[k] is not None)
        )
    if not since:
        cohort = await db.one("""SELECT count(*) submitted,
         sum(EXISTS(SELECT 1 FROM history h WHERE h.id=a.id AND h.status IN ('interview','rejected','offer'))) responded,
         sum(EXISTS(SELECT 1 FROM history h WHERE h.id=a.id AND h.status='interview')) interviewed
         FROM applications a WHERE a.submitted IS NOT NULL""")
        if cohort and cohort["submitted"]:
            lines.append(
                f"Response rate {cohort['responded'] / cohort['submitted']:.0%} • Interviews {cohort['interviewed'] / cohort['submitted']:.0%}"
            )
    if not sum(r["relevant"] for r in rows):
        lines.append("No relevant vacancies")
    return "\n".join(lines)


async def timeline(db: Database, i: int) -> str:
    rows = await db.rows(
        """SELECT datetime(at,'unixepoch') stamp,event FROM (
    SELECT unixepoch(created_at) at,'DISCOVERED' event FROM vacancies WHERE id=?
    UNION ALL SELECT created,'PREPARED r'||revision FROM letters WHERE id=?
    UNION ALL SELECT at,status FROM history WHERE id=?
    ) ORDER BY at DESC LIMIT 30""",
        i,
        i,
        i,
    )
    return f"#{i} • UTC\n" + "\n".join(f"{r['stamp']} {r['event']}" for r in rows)
