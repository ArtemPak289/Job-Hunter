import asyncio
import csv
import io
import json
from datetime import datetime

import httpx
from aiogram import Bot, Dispatcher
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.types import InlineKeyboardButton as Button

from src.cover_letter import detect_language
from src.matching import canonical, digest
from src.models import RawVacancy
from src.reporting import activity, timeline

HELP = """/status /settings /sources /sync_folder /pause /resume
/search keyword • /today /vacancies /saved /applications
/stats /export /card ID /history ID
/edit ID revision new text
/track ID submitted|viewed|interview|rejected|offer|withdrawn|cancelled|not_sent
Apply approves the displayed revision for manual review. Record submitted only after confirmation on the site."""


def authorized(owner, user, chat):
    return bool(owner and owner == user == chat and owner > 0)


def chunks(text: str):
    """Conservatively count Telegram UTF-16 units, keeping all text."""
    start = units = 0
    for index, char in enumerate(text):
        size = 2 if ord(char) > 0xFFFF else 1
        if units + size > 4000:
            yield text[start:index]
            start = index
            units = 0
        units += size
    if start < len(text):
        yield text[start:]


def build_vacancy_keyboard(
    vacancy, can_auto_apply=False, revision=0, link=None, *, editable=True
):
    rows = []
    if revision:
        actions = (
            [
                ("apply", "review"),
                ("regenerate", "edit"),
                ("save", "skip"),
                ("explain",),
            ]
            if editable
            else [("review", "explain")]
        )
        for pair in actions:
            rows.append(
                [
                    Button(
                        text=name.title(),
                        callback_data=f"{name}:{vacancy.id}:{revision}",
                    )
                    for name in pair
                ]
            )
    for name, url in [("Open original", vacancy.url), ("Application link", link)]:
        if canonical(url):
            rows.append(
                [Button(text=name, url=url.partition("?")[0].partition("#")[0])]
            )
    return InlineKeyboardMarkup(inline_keyboard=rows)


class JobRadarBot:
    def __init__(self, pipeline, tg, *, refresh=None):
        self.refresh = refresh
        self.p = pipeline
        self.db = pipeline.db
        self.apps = pipeline.apps
        self.c = pipeline.c
        self.tg = tg
        self.bot = Bot(self.c.bot_token)
        self.dp = Dispatcher()
        self.dp.message.register(self.command)
        self.dp.callback_query.register(self.action)
        self.lock = asyncio.Lock()
        self.regenerating: set[int] = set()

    async def send(self, text, **kwargs):
        async with self.lock:
            parts = list(chunks(text))
            msg = None
            for index, part in enumerate(parts):
                msg = await self.bot.send_message(
                    self.c.my_chat_id,
                    part,
                    disable_web_page_preview=True,
                    **(kwargs if index == len(parts) - 1 else {}),
                )
                await asyncio.sleep(1)
            return msg

    async def details(self, i):
        return await self.db.one(
            """SELECT raw,evaluation,revision,a.status,provider,content,phase,w.error,a.stage FROM workflow w
        LEFT JOIN applications a USING(id) LEFT JOIN letters USING(id,revision) WHERE w.id=?""",
            i,
        )

    async def send_vacancy_card(self, v, source_name=""):
        r = await self.details(v.id)
        if not r:
            return await self.send(f"Legacy #{v.id} {v.title} {v.status}")
        m = json.loads(r["evaluation"] or "{}")
        raw = json.loads(r["raw"])
        title = " ".join(v.title.split())[:110]
        company = " ".join(v.company.split())[:80]
        editable = (
            r["phase"] == "done"
            and r["status"] in {"PENDING_APPROVAL", "APPROVED"}
            and self.c.app_mode != "discover"
        )
        warnings = m.get("warnings", []) + m.get("reject", [])
        if r["error"] in {"changed_after_handoff", "identity_conflict"}:
            warnings.append("Changed listing. Check application history.")
        summary = f"""#{v.id} {title} • {company}
{v.source} • {str(raw["published"] or "?")[:32]} • {str(raw["location"] or "?")[:60]} • {str(raw["work_format"] or "?")[:50]}
{str(v.salary or "")[:80]} • {raw["availability"]}
Alignment {m.get("score", "?")} {m.get("category", "")}
Skills {", ".join(m.get("matched", []))[:180]}
Gaps {", ".join(m.get("missing", []))[:180]}
{", ".join(warnings)[:180]}
{r["stage"] or r["status"] or v.status} • {r["provider"] or ""} r{r["revision"] or 0}"""
        return await self.send(
            summary[:1200] + "\n" + (r["content"] or ""),
            reply_markup=build_vacancy_keyboard(
                v,
                revision=r["revision"],
                editable=editable,
                link=raw.get("application_url") or raw.get("url")
                if raw.get("url") != v.url
                else raw.get("application_url"),
            ),
        )

    async def action(self, q: CallbackQuery):
        if not q.message or not authorized(
            self.c.my_chat_id, q.from_user.id, q.message.chat.id
        ):
            return await q.answer("Denied")
        try:
            action, key, rev = (q.data or "").split(":")
            i, n = int(key), int(rev)
        except ValueError:
            return await q.answer("Invalid")
        if self.c.app_mode == "discover" or not 0 < i < 2**63:
            return await q.answer("Unavailable")
        r = await self.details(i)
        if not r or r["revision"] != n:
            return await q.answer("Stale revision")
        await q.answer()
        if await self.db.value("paused") == "1":
            return await self.send("Paused. Use /resume.")
        if action in {"apply", "regenerate", "edit"} and r["phase"] != "done":
            return await self.send("Listing changed. Check the latest card.")
        if action == "apply":
            if r["status"] not in {"PENDING_APPROVAL", "APPROVED"}:
                return await self.send(
                    "Existing application • "
                    + r["status"]
                    + ". Check history before taking action."
                )
            if self.refresh:
                try:
                    if not await self.refresh(i):
                        return await self.send(
                            "Vacancy changed or no longer available. Review the latest card."
                        )
                except (
                    httpx.HTTPError,
                    TimeoutError,
                    PermissionError,
                    ValueError,
                    TypeError,
                    AttributeError,
                ):
                    return await self.send(
                        "Could not verify HH availability. No approval recorded. Check the original site."
                    )
            await self.apps.approve(i, n)
            outcome = await self.apps.apply(i, n)
            if outcome != "REQUIRES_MANUAL_ACTION":
                return await self.send(outcome)
            return await self.send(
                outcome
                + " • No application sent. Check availability, location, screening and resume on the original site. Confirm with /track "
                + key
                + " submitted only after success."
            )
        if action in {"save", "skip"}:
            result = await self.db.one(
                """UPDATE vacancies SET status=? WHERE id=?
                AND status IN ('saved','new','send_failed','skipped')
                AND EXISTS(SELECT 1 FROM applications WHERE id=? AND revision=?
                  AND status IN ('PENDING_APPROVAL','APPROVED'))
                AND NOT EXISTS(SELECT 1 FROM state WHERE name='paused' AND value='1')
                RETURNING id""",
                "saved" if action == "save" else "skipped",
                i,
                i,
                n,
            )
            if not result:
                return await self.send("Locked or stale revision")
            return await self.send("Saved" if action == "save" else "Skipped")
        if action == "review":
            return await self.send(r["content"])
        if action == "explain":
            return await self.send(
                json.loads(r["evaluation"] or "{}").get("explanation", "Legacy entry")
            )
        if action == "edit":
            return await self.send(f"/edit {i} {n} Your full replacement letter")
        if action == "regenerate":
            if i in self.regenerating or r["status"] not in {
                "PENDING_APPROVAL",
                "APPROVED",
            }:
                return
            self.regenerating.add(i)
            try:
                letter = await self.p.gen.compose(
                    RawVacancy(**json.loads(r["raw"])),
                    json.loads(r["evaluation"] or '{"matched":[]}'),
                    self.db,
                    self.c,
                    True,
                )
                if not await self.apps.revise(i, n, letter):
                    await self.send("Locked or stale revision")

            finally:
                self.regenerating.discard(i)

    async def stats(self, since: float = 0) -> str:
        return await activity(self.db, self.c, since) + "\n" + await self.health()

    async def digest(self, now: datetime) -> None:
        day = now.date().isoformat()
        if (
            self.c.app_mode == "discover"
            or now.hour < 9
            or await self.db.value("paused") == "1"
        ):
            return
        if await self.db.value("digest") == day:
            return
        previous = float(await self.db.value("digest_at", str(now.timestamp() - 86400)))
        await self.send(await self.stats(previous))
        await self.db.conn.execute(
            """INSERT OR REPLACE INTO state VALUES('digest_at',?),('digest',?)""",
            (str(int(now.timestamp()) + 1), day),
        )

    async def health(self):
        return "\n".join(
            f"{r[0]} {r[1]}"
            for r in await self.db.rows(
                "SELECT * FROM state WHERE name LIKE 'source.%'"
            )
        )

    async def command(self, msg: Message):
        if not msg.from_user or not authorized(
            self.c.my_chat_id, msg.from_user.id, msg.chat.id
        ):
            return
        cmd, _, arg = (msg.text or "").strip().partition(" ")
        cmd = cmd.split("@")[0]
        if cmd in {"/pause", "/resume"}:
            await self.db.put("paused", "1" if cmd == "/pause" else "0")
        if cmd == "/settings":
            return await self.send(
                f"{self.c.app_mode} • dry_run={self.c.dry_run} • manual only\n"
                f"Daily limit {self.c.max_applications_per_day} • max age {self.c.vacancy_max_age_hours} h\n"
                f"{self.c.llm_provider} • request cap {self.c.request_limit} • 09:00 {self.c.app_timezone}"
            )
        if cmd in {"/pause", "/resume", "/status"}:
            return await self.send(
                f"{self.c.app_mode} dry_run={self.c.dry_run} manual only • paused={await self.db.value('paused', '0')}\n"
                + await self.stats()
            )
        if cmd == "/sources":
            return await self.send(await self.health() or "Starting")
        if cmd == "/stats":
            return await self.send(await self.stats())
        if cmd == "/sync_folder":
            return await self.send(f"{len(await self.tg.sync_folder())} chats")
        if cmd == "/export":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["id", "source", "status", "stage", "submitted"])
            writer.writerows(
                await self.db.rows(
                    "SELECT id,source,a.status,stage,submitted FROM vacancies JOIN applications a USING(id)"
                )
            )
            return await msg.answer_document(
                BufferedInputFile(buf.getvalue().encode(), filename="tracker.csv")
            )
        if cmd in {"/card", "/history", "/track", "/edit"}:
            try:
                key, *args = arg.split(maxsplit=2)
                i = int(key)
                v = await self.db.get_vacancy(i)
                if not v:
                    return await self.send("Unknown ID")
                if cmd == "/history":
                    return await self.send(await timeline(self.db, i))
                if cmd == "/card":
                    return await self.send_vacancy_card(v)
                if cmd == "/track":
                    ok = await self.apps.track(i, args[0])
                else:
                    revision, body = args
                    ok = await self.apps.revise(
                        i,
                        int(revision),
                        [
                            body,
                            detect_language("", body),
                            "owner",
                            "",
                            "manual",
                            digest(self.p.gen.load_profile()),
                        ],
                    )
                return await self.send("Updated" if ok else "Invalid or locked")
            except (ValueError, IndexError, OverflowError):
                return await self.send(HELP)
        if cmd in {"/search", "/today", "/vacancies", "/saved", "/applications"}:
            rows = await self.db.rows(
                """SELECT id,title,v.status,coalesce(stage,a.status,'') progress FROM vacancies v LEFT JOIN applications a USING(id)
            WHERE (title LIKE ? OR company LIKE ?) AND (?!='/saved' OR v.status='saved')
            AND (?!='/today' OR unixepoch(created_at)>=?) AND (?!='/applications' OR a.id IS NOT NULL)
            ORDER BY id DESC LIMIT 25""",
                "%" + arg + "%",
                "%" + arg + "%",
                cmd,
                cmd,
                self.apps.midnight(),
                cmd,
            )
            return await self.send(
                "\n".join(f"/card {r[0]} {r[1][:75]} {r[2]} {r[3]}" for r in rows)
                or "No results"
            )
        await self.send(HELP)
