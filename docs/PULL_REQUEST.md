# Job Hunter v1 release candidate — durable discovery and owner-reviewed applications

Base `main` · head `work`

## Scope
- Preserve legacy SQLite history, deduplicate across sources, rank against the configurable profile and retry notifications independently.
- Switch HH to API-only discovery. Add local Job Alerts import and read-only Telegram checkpoints and edits.
- Add evidence-constrained bilingual drafts, revision approval, private bot commands, manual application tracking, digest and CSV.
- Add a locked environment, offline smoke, CI, private persistent volume, health check and operations guides.

## Validation
97 tests passed. Core statement coverage 91.47%. Ruff and mypy passed. Linux worker startup, synthetic import, restart, Compose build, schema upgrade, health and graceful shutdown verified. Hosted CI and account-backed checks await external access.

## Review and rollout
Review src/schema.sql, src/applications.py, src/pipeline.py and bot identity checks first. Back up before upgrade. Use docs/DEPLOYMENT.md to seed a reviewed profile and docs/INTEGRATIONS.md for optional accounts. Browser automation and HTML fallback after denial were intentionally retired. Keep one worker per database. No real submission adapter is wired. See docs/RELEASE_READINESS.md for operational limitations and docs/RUNBOOK.md for rollback.
