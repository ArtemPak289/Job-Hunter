# Job Hunter v1 follow-up — application safety, source recovery and full-package checks

Follow-up to #1, which merged during the audit at e6030a7. Base `main`, head `feature/job-hunter-v1`.

## What changed
- Guarded application approvals, daily reservations, profile changes and letter revisions. Closed listings and completed handoffs cannot deliver stale drafts. UNKNOWN remains locked until explicit reconciliation.
- Moved source intake ahead of bounded processing. Preserved Telegram gaps, refreshed HH IDs before approval and improved local alert parsing.
- Improved skill evidence, geographic checks, model usage accounting, private bot actions, Unicode delivery, history and daily reports.
- Added a single-worker lock, shutdown health checks and two CI coverage gates.

## Verification
157 local tests passed, zero failed or skipped. Statement coverage was 87.27% across src and 90% across applications, pipeline and matching combined. Ruff, mypy, synthetic mail import, restart and non-root Linux Compose checks passed. The existing Compose database upgraded to v3 and passed foreign key checks.

## Rollout
Stop the old worker and back up the database before upgrading. Review [the audit](docs/AUDIT.md), [release evidence](docs/RELEASE_READINESS.md) and [runbook](docs/RUNBOOK.md). Keep one instance per database. Live permissions, provider billing and native macOS remain unverified. All real applications remain manual. No application or recruiter message was sent.
