# Job Hunter

A single-user Python 3.12+ job assistant for Java and Go backend roles. Import authorized job alerts, rank vacancies against a reviewed profile, draft English or Russian letters, and track applications in private Telegram chat. Scores estimate alignment. **All platform applications are manual.** The browser clicker has been retired.

## Local development

Install [uv](https://docs.astral.sh/uv/) and use SQLite 3.38 or newer with JSON support. Run from the checkout on macOS or Linux.

```sh
uv sync --locked --python 3.12
uv run --locked pytest -q
uv run --locked bash scripts/smoke.sh
test -e .env || (umask 077 && cp .env.example .env)
uv run --locked python -m src.main
```

Stop with Ctrl+C. Use `uv run --locked python -m src.health` in another terminal. The default worker runs without credentials and with every live integration off. Test import and restart with the smoke script. To process your own mail, set ALERT_DIR to an absolute directory of authorized .eml files and restart. Review profile.md, filters.yaml, CANDIDATE_COUNTRIES and CANDIDATE_CITIES first. For technical claims use a dedicated ## Skills or ## Технический стек section containing verified skills only. Keep personal changes in an ignored profile.private.md and set PROFILE_PATH.

## Telegram workflow

Set BOT_TOKEN and MY_CHAT_ID to your private bot token and positive Telegram user ID. Start the bot in private chat. Use /help, /status, /sources, /settings and /sync_folder to inspect configuration. /pause suspends preparation and application approvals while discovery persists. /resume restarts processing.

Use /today, /search Java, /vacancies, /saved or /applications to find recent IDs. Open /card 12, inspect gaps and warnings, and use Review, Edit, Regenerate, Save, Skip or Explain. Replace a letter with `/edit 12 1 revised text` using the displayed revision. Apply requests manual action for the displayed revision. When HH discovery is enabled the bot refreshes an HH link before approval. A changed job requires fresh review. Check the original vacancy, geography, resume and screening requirements yourself. Only after confirmation use `/track 12 submitted`. Later record viewed, interview, rejected, offer or withdrawn. Use /history 12 to review the latest 30 transitions. For an UNKNOWN outcome, verify the employer portal first. Only if the portal confirms nothing was sent use /track 12 not_sent. This closes the attempt without retrying it. /stats summarizes outcomes and /export returns a minimal CSV.

See [integrations](docs/INTEGRATIONS.md), [deployment](docs/DEPLOYMENT.md), [security](docs/SECURITY.md), [architecture](docs/ARCHITECTURE.md), [recovery](docs/RUNBOOK.md) and [release evidence](docs/RELEASE_READINESS.md).
