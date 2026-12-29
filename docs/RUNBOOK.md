# Operations

Inspect /sources and /status. HEALTHY means the last poll completed. AUTH_REQUIRED requires checking account permissions or rotating credentials. Wait for RATE_LIMITED to clear. For UNAVAILABLE inspect network access. For DEGRADED check provider contracts and supplied mail layout. DISABLED is expected without configuration. Health checks measure process heartbeat and SQLite integrity separately from source health.

Use /pause while investigating. Discovery can still persist new records. Stop the service for credential changes, migration or restore. A second worker for the same path will fail to acquire the .lock file. The OS releases the advisory lock on process exit. Never delete an active lock file. A pending notification can repeat after a crash. Submission in UNKNOWN requires checking the original platform. Use /track ID submitted only for confirmed submissions. Leave ambiguous cases locked. Only after verifying non-submission use /track ID not_sent to move UNKNOWN to FAILED. This does not retry the request or release a daily slot. Use /history ID for timestamps. A manual handoff does not confirm submission.

## Backup and restore
For a native worker, stop it, set DB_PATH to the actual absolute path and use the SQLite backup API. Protect backups like the original.

```sh
umask 077
python3 - "$DB_PATH" <<'PY'
from pathlib import Path
import sqlite3,sys,datetime
src=Path(sys.argv[1]).resolve(strict=True)
dst=src.with_name(src.name+"."+datetime.datetime.now().strftime("%Y%m%d%H%M%S")+".backup")
dst.touch(exist_ok=False)
with sqlite3.connect(src.as_uri()+"?mode=ro",uri=True) as reader, sqlite3.connect(dst) as writer:
    reader.backup(writer)
    assert writer.execute("PRAGMA integrity_check").fetchone()==("ok",)
print(dst)
PY
```

To restore, stop the worker, preserve the existing directory including WAL and SHM files, and copy the verified backup to a **fresh** directory. Point DB_PATH at the restored file. Start the matching application version, inspect history and reconcile submissions made after the backup before resuming.

For Compose, stop the service and archive the whole volume to encrypted storage. Include the profile and session only in protected backups.

```sh
umask 077
docker compose stop
docker compose run --rm -T hunter tar -C /app/data -cf - . > "jobs-$(date +%Y%m%d%H%M%S).backup"
```

Restore only a trusted archive into an unused project volume with `docker compose -p restored run --rm -T hunter tar -C /app/data -xf - < jobs-TIMESTAMP.backup`. Build that project first. Keep the original stopped. Check credentials and inspect restored records before starting the restored project.

## Queue diagnostics
Inspect `SELECT id,phase,delivery,error FROM workflow WHERE phase='failed' OR delivery='failed'` on a protected copy. Resolve the source of failure first. With the worker stopped and a verified backup, reset only an affected notification using a parameterized update setting delivery to pending, tries and retry to zero for its ID. Never reset application history for a delivery issue.
