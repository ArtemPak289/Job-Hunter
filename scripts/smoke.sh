#!/usr/bin/env bash
# Exercise local mail discovery and a real restart without account credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
dir=$(mktemp -d)
export DB_PATH="$dir/smoke.db" ALERT_DIR="$dir"
export TG_API_ID="" TG_API_HASH="" BOT_TOKEN="" MY_CHAT_ID="" HH_ENABLED=false
export APP_MODE=assist DRY_RUN=true AUTO_APPLY_ENABLED=false LLM_PROVIDER=none
cat >"$dir/alert.eml" <<'MAIL'
Content-Type: text/plain

Junior Java Backend
Example
Tashkent
https://www.linkedin.com/jobs/view/123
MAIL
for run in 1 2; do
    python -m src.main &
    pid=$!
    trap 'kill -TERM "$pid" 2>/dev/null || true' EXIT
    for attempt in {1..45}; do
        kill -0 "$pid"
        if python -m src.health 2>/dev/null && python - <<'PY'
import os,sqlite3
db=sqlite3.connect(os.environ["DB_PATH"])
assert db.execute("SELECT status FROM applications").fetchall()==[("PENDING_APPROVAL",)]
assert db.execute("SELECT count(*) FROM letters").fetchone()==(1,)
PY
        then break; fi
        sleep 1
    done
    python -m src.health
    test "$attempt" -lt 45
    kill -TERM "$pid"
    wait "$pid"
    trap - EXIT
    python - <<'PY'
import os,sqlite3
with sqlite3.connect(os.environ["DB_PATH"]) as db:
    db.execute("DELETE FROM state WHERE name='heartbeat'")
PY
done
echo "Local import and restart passed in $dir"
