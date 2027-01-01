# Changelog

## Manual vacancy feed
- Added Russian Telegram commands, menu, paginated search, origin buttons, short copyable letters and confirmation of manual submissions.
- Filter roundups, job seekers and incompatible locations. Existing pending recommendations are rescored without replaying notifications.
- Show Uzbek translations from Telegram with optional external translation for other sources. See docs/INTEGRATIONS.md before opting in.

## Unreleased review fixes
- Upgrade v2 to v3 with generation checks, alias provenance and revocation of stale approvals. Back up before upgrading.
- Recheck availability and age at handoff, respect provider rate limits, and page forward across Telegram outages.
- Improve profile evidence, control model request costs, add owner history, and report daily events independently of discovery time.
- Enforce one active worker per database and check coverage across the entire source package.

## 1.0.0rc1
- Added SQLite schema v2, durable processing and delivery, source aliases, ranking, revision history, manual approvals and tracking.
- Added local LinkedIn mail import, Telegram backfill and edits, and API-only HH discovery.
- Restricted Telegram access and profile disclosure. Removed automated browser responses and fallback scraping on denial.
- Added locked Python dependencies, failure tests, offline smoke checks, CI and non-root Compose deployment.

## Source setup and local startup
- Add an interactive HH and mail setup tool. Import LinkedIn alerts from iCloud using read-only IMAP or local Apple Mail. Retain .eml support.
- Accept direct LinkedIn /comm/jobs/view links, show mail status and expose optional per-user macOS startup.

## Azure for Students
- Add Mac preflight, deployment and status commands, Bicep, Docker installation, restricted SSH, Blob backups, health alerts and CI-gated updates with rollback. Keep manual applications, disable model requests on Azure and require an enabled student spending limit. See [Azure setup](docs/AZURE.md) before consuming credit.

## Vacancy contacts and clipboard
- Show published application contacts on Telegram cards and canonical source links above the original description.
- Copy new letters in one tap. Keep long existing drafts intact with ordered copy buttons and keep /letter as an explicit full-text request.

- Added a private, read-only vacancy snapshot and bypassed Unicode query folding on empty Telegram searches.

## Telegram folder coverage
- Keep explicit peers when title resolution fails, refresh membership periodically, isolate history failures and resume fairly after Telegram rate limits. Added owner-only /channels diagnostics.
