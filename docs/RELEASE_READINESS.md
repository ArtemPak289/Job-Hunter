# Release candidate assessment

**Ready for local review and offline testing. Live production acceptance remains open.** The supported application path ends in manual handoff. This repository contains no authorized production submission connector. No application or recruiter message was sent.

## Evidence
- Python 3.12.14, uv locked install, baseline 73 passed. Revised suite 97 passed, zero failed or skipped. Two obsolete HH expectations were replaced after auditing denial fallback and browser-state authorization.
- Coverage 91.47% across applications, pipeline and matching combined. This is statement coverage for those modules only. Ruff lint and formatting passed. Mypy passed for 18 source files with untyped function bodies checked and missing library imports allowed.
- Legacy migration, edited cards, concurrent claims, notification failure, repeated Apply, dry-run, screening, uncertain results and restart recovery exercised with temporary databases and mocks.
- Synthetic local mail imported, ranked and drafted. Worker health, graceful stop and single-draft restart verified. Compose config, image build, non-root startup, schema upgrade to v2, health and stop verified on Linux. The cloud build required a temporarily mounted system CA for pip.
- CI YAML parsed and equivalent local checks run. Hosted CI and native macOS were not run. No production credentials used.

## Security and limits
Private bot commands and callbacks check sender and chat. The reader is read-only. No browser submission, access denial fallback, automated LinkedIn access or automatic application mode. Dry-run defaults on. Existing tracked candidate information must be reviewed before sharing. Secret-pattern review found no obvious credential values. The database, session, inbox and profile need private storage. Provider requests contain matched technology names. Budgeting limits requests, not exact provider charges.

One process owns the database. Pending notifications may repeat after interruption. A closed vacancy can escape polling if it disappears from results. Eligibility, tests, company, selected resume and availability must be verified at manual handoff. Rule-based extraction can miss unusual layouts and ambiguous geography. Imported mail requires direct links. The digest summarizes recently discovered vacancies and their current progress. It is not an audit of every event that occurred that day. Live platform permissions, Telegram account behavior, provider output and billing remain unverified. See [blockers](BLOCKERS.md).

## Owner activation
1. Review profile.md, bilingual evidence, filters.yaml, timezone and local storage. Back up any database first using [RUNBOOK](RUNBOOK.md).
2. Follow [DEPLOYMENT](DEPLOYMENT.md) to install with uv or build and seed the Compose volume. Run the offline smoke before enabling accounts.
3. Set BOT_TOKEN and MY_CHAT_ID in private .env for Telegram. Enable only desired sources per [INTEGRATIONS](INTEGRATIONS.md). HH requires a contact user agent and any required authorized token. Personal reader requires TG_API_ID, TG_API_HASH and interactive login. Local inbox needs no login. Model keys are optional.
4. Start one instance with `uv run --locked python -m src.main` or `docker compose up -d --wait`. Confirm /status, /sources and /today in the private bot. Keep DRY_RUN=true. Review each vacancy on its original site. Record submitted only with actual evidence.
