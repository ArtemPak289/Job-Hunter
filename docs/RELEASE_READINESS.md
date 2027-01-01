# Release candidate assessment

**Ready for local review and offline testing. Live production acceptance remains open.** The supported application path ends in manual handoff. This repository contains no authorized production submission connector. No application or recruiter message was sent.

## Evidence
- Python 3.12.14, uv locked install, original baseline 73 passed, first PR baseline 97 passed. Second review suite 157 passed, zero failed or skipped. Two obsolete HH expectations were replaced after auditing denial fallback and browser-state authorization.
- Statement coverage 87.27% across src, 90% across applications, pipeline and matching combined. Ruff lint and formatting passed. Mypy passed for 19 source files with untyped function bodies checked and missing library imports allowed.
- Legacy migration, edited cards, concurrent claims, notification failure, repeated Apply, dry-run, screening, uncertain results and restart recovery exercised with temporary databases and mocks.
- Synthetic local mail imported, ranked and drafted. Worker health, graceful stop and single-draft restart verified. Compose config, image build, non-root startup, schema upgrade from v2 to v3, health and stop verified on Linux. The cloud build required a temporarily mounted system CA for pip.
- CI YAML parsed and equivalent local checks run. Hosted Linux checks passed on the initial review push. See the PR checks for the current head. Native macOS remains unverified. No production credentials used.

## Security and limits
Private bot commands and callbacks check sender and chat. The reader is read-only. No browser submission, access denial fallback, automated LinkedIn access or automatic application mode. Dry-run defaults on. Existing tracked candidate information must be reviewed before sharing. Secret-pattern review found no obvious credential values. The database, session, inbox and profile need private storage. Provider requests contain matched technology names by default. Optional translation sends listing text to the selected model. Budgeting limits requests, not exact provider charges.

One process owns the database. Pending notifications may repeat after interruption. A closed vacancy can escape polling if it disappears from results. Eligibility, tests, company, selected resume and availability must be verified at manual handoff. Rule-based extraction can miss unusual layouts and ambiguous geography. Imported mail requires direct links. Legacy Apply callbacks recheck HH when enabled. New cards open direct links and record an outcome only on owner confirmation. The digest counts activity by event date, including submissions and interviews on previously discovered listings. See [the section-by-section audit](AUDIT.md). Live platform permissions, Telegram account behavior, provider output and billing remain unverified. See [blockers](BLOCKERS.md).

## Owner activation
1. Review profile.md, bilingual evidence, filters.yaml, timezone and local storage. Back up any database first using [RUNBOOK](RUNBOOK.md).
2. Follow [DEPLOYMENT](DEPLOYMENT.md) to install with uv or build and seed the Compose volume. Run the offline smoke before enabling accounts.
3. Set BOT_TOKEN and MY_CHAT_ID in private .env for Telegram. Enable only desired sources per [INTEGRATIONS](INTEGRATIONS.md). HH requires a contact user agent and any required authorized token. Personal reader requires TG_API_ID, TG_API_HASH and interactive login. Local inbox needs no login. Model keys are optional.
4. Start one instance with `uv run --locked python -m src.main` or `docker compose up -d --wait`. Confirm /status, /sources and /today in the private bot. Keep DRY_RUN=true. Review each vacancy on its original site. Record submitted only with actual evidence.

## Manual vacancy feed
The owner now handles the entire submission outside the bot. The current verification run passed 185 tests, no skips, 88.57% overall and 91% combined core coverage. Locked sync, Ruff, formatting, mypy (22 files), two-start smoke, Compose config, image rebuild, health and stop passed. The previous v3 schema remains compatible. Back up before restart because older pending recommendations are rescored. Read the opt-in translation policy before sending any text to a provider. Telegram translation availability, delivery and model quality still require an authorized live check.

## HH and LinkedIn connections
The updated suite passed 199 tests with no skips, 88.30% overall coverage and 91% combined core coverage. Ruff lint, formatting, locked sync, mypy on src and scripts, the local restart test, Compose config, build, health and shutdown succeeded. New tests use mocked HH, IMAP, Apple Mail and launchctl. No production credentials or Apple events were used. See [setup](CONNECT_RU.md) for live activation and [blockers](BLOCKERS.md) for deployment limits.

## Azure for Students
218 tests passed locally, including 19 deployment tests. Coverage reached 88.42% across src and 91% across the three critical modules together. Locked sync, Ruff, formatting, mypy, smoke and restart passed. The two Bicep templates compiled with CLI 0.50.24. Bash syntax checks and staged systemd verification passed. The VM Compose layout ran locally with synthetic settings, temporary mounts and the repository archive build. A force-recreated worker again reported healthy. The live public GitHub workflow verdict for main was readable. Azure provisioning, regional and billing eligibility, login, IMAP, real alerts and remote backup acceptance remain pending on the owner's account. Follow [AZURE](AZURE.md).

## Contact and clipboard update
245 tests passed without skips, 89.17% across src and 91% across the three critical modules together. Locked sync, Ruff, formatting, mypy, import and restart smoke, both Compose configuration checks, isolated Docker build, worker health and shutdown passed. The image produced a native copy_text payload without callback_data. No production Telegram chat or HH credentials were used. In a supported client, open /card with an existing ID, inspect the original link in «Описание» and paste the copied text into an unsent draft. See [integration limits](INTEGRATIONS.md).

### Optional local board

Run `uv run --locked python -m scripts.board job_radar.db ~/vacancies.html` from a checkout with the locked environment, substituting the actual database path. Open the HTML file locally and keep it private. The export does not require bot credentials, deployment, a new worker, or a schema change. Existing deployment and account setup still apply to the primary Telegram interface. The board has no application or contact action.

Local Python 3.12 verification passed with 247 tests, 89.10% statement coverage and 91% for the three critical modules combined. Ruff checks and formatting, mypy, restart smoke test, and local and Azure Compose configuration checks passed. Tested search and filters in Chromium with synthetic rows. Live provider credentials, Telegram delivery, real applications, cloud provisioning and production deployment were outside this check.

### Telegram channel scan

After deploying, compare /channels with the explicitly selected groups and channels. Use /sync_folder to refresh membership, then check timestamps after the next history scan. Investigate any repeated errors in /channels and check /sources for rate limits or session failures. No migration or second worker needed. Tests use simulated Telegram responses. The deployment's actual channel permissions and recent activity require the owner's session.
