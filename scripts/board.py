"""Generate a private, inert snapshot without running the bot or migrating the DB."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from html import escape
from pathlib import Path

from src.presentation import SOURCES, STAGES

QUERY = """
SELECT v.id, v.source, v.title, v.company, v.created_at, v.status,
       w.evaluation, coalesce(a.stage, a.status) AS progress
FROM vacancies v LEFT JOIN workflow w USING(id) LEFT JOIN applications a USING(id)
ORDER BY v.id DESC LIMIT ?
"""


def card(row: sqlite3.Row) -> str:
    try:
        data = json.loads(row["evaluation"] or "{}")
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    score = data.get("score")
    if type(score) is not int or not 0 <= score <= 100:
        score = -1
    title = escape(row["title"])
    name = row["company"] or "Компания не указана"
    company = escape(name)
    source = escape(SOURCES.get(row["source"], "Другой источник"))
    stage = STAGES.get(row["progress"], STAGES.get(row["status"], "Найдена"))
    saved = int(row["status"] == "saved")
    stamp = escape(row["created_at"][:10])
    mark = str(score) if score >= 0 else "—"
    lines = []
    for key, label in (("matched", "Совпадает"), ("missing", "Не хватает")):
        skills = data.get(key)
        if isinstance(skills, list) and skills:
            names = ", ".join(str(s)[:60] for s in skills[:15])
            lines.append(f"<p>{label} · {escape(names)}</p>")
    return f"""
    <details data-score="{score}" data-saved="{saved}">
      <summary>
        <span class="icon">{escape(name[:1].upper())}</span>
        <span><b>{title}</b><small>{company} · {source}</small></span>
        <span class="stage">{escape(stage)}</span>
        <time>{stamp}</time><strong aria-label="Совпадение">{mark}</strong>
      </summary>
      <section>{"".join(lines)}Открыть в личном чате бота <code>/card {int(row["id"])}</code></section>
    </details>"""


def export(database: Path, output: Path, limit: int = 300) -> None:
    if not 1 <= limit <= 1000 or output.suffix.lower() != ".html":
        raise ValueError("Choose a .html file and a limit between 1 and 1000")
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(QUERY, (limit,)).fetchall()
    template = Path(__file__).with_name("board.html").read_text(encoding="utf-8")
    page = template.replace("<!--cards-->", "".join(map(card, rows)))
    # Refuse overwrites (including symlinks). Create with owner-only permissions.
    with open(
        output, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)
    ) as file:
        file.write(page)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--limit", type=int, default=300)
    args = parser.parse_args()
    try:
        export(args.database, args.output, args.limit)
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
