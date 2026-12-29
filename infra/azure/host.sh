#!/usr/bin/env bash
set -euo pipefail
umask 077
cd /opt/job-hunter
exec 9>/run/job-hunter-maintenance.lock
flock -w 1200 9
export COMPOSE_PROJECT_NAME=job-hunter
compose() { docker compose -f /opt/job-hunter/compose.yaml "$@"; }
select_release() {
    [[ $1 =~ ^[0-9a-f]{40}$ ]] || exit 2
    export RELEASE_SHA="$1"
}
build_release() {
    local sha=$1
    select_release "$sha"
    if ! docker image inspect "job-hunter:$sha" >/dev/null 2>&1; then
        git -C repo archive "$sha" Dockerfile .dockerignore requirements.txt filters.yaml scripts/auth_tg.py src |
            docker build --pull --tag "job-hunter:$sha" -
    fi
}
start_release() {
    select_release "$1"
    compose up --force-recreate --no-build -d --wait --wait-timeout 155 && compose exec -T hunter python -m src.health
}
notify() {
    # Only fixed operational labels reach the owner. No application logs or mail.
    compose run --no-deps --rm -T hunter python - "$1" <<'PY'
import asyncio
import sys
from aiogram import Bot
from src.config import load_settings
async def alert():
    c=load_settings()
    async with Bot(c.bot_token) as bot:
        await bot.send_message(c.my_chat_id, "⚠️ Job Hunter · Azure · " + sys.argv[1])
asyncio.run(alert())
PY
}
refresh() {
    git -C repo fetch -q --no-tags origin refs/heads/main:refs/remotes/origin/main
    local next old
    next=$(git -C repo rev-parse refs/remotes/origin/main)
    old=$RELEASE_SHA
    [[ "$next" != "$old" ]] || return 0
    [[ ! -e hold ]] || return 0
    git -C repo merge-base --is-ancestor "$old" "$next" || { echo 'Non-forward release requires review'; return 1; }
    local verdict
    verdict=$(python3 release.py "$next")
    [[ "$verdict" == ready ]] || return 0
    build_release "$next"
    select_release "$old"
    # Save a verified pre-upgrade snapshot while the current worker is online.
    python3 -c 'import backup; backup.snapshot(backup.DB,backup.DEST/"before-update.db")'
    if start_release "$next"; then
        printf '%s\n' "$next" >current.new
        mv current.new current
        # Only remove the previous image belonging to this application.
        docker image rm "job-hunter:$old" || true
    else
        # Preserve the live database. Never overwrite it with an older snapshot.
        touch hold
        start_release "$old" || echo 'Operator recovery required'
        return 1
    fi
}
case "$1" in
    prepare)
        docker compose version
        test -w /srv/job-hunter/data
        if [[ ! -d repo/.git ]]; then
            git init -q repo
            git -C repo remote add origin https://github.com/ArtemPak289/Job-Hunter.git
        fi
        select_release "$2"
        git -C repo fetch -q --no-tags origin refs/heads/main:refs/remotes/origin/main
        [[ $(git -C repo rev-parse refs/remotes/origin/main) == "$2" ]] || { echo 'Update your local main first'; exit 1; }
        [[ $(python3 release.py "$2") == ready ]] || { echo 'Waiting for main push CI'; exit 1; }
        build_release "$2"
        printf '%s\n' "$2" >candidate
        ;;
    auth)
        select_release "$(cat candidate)"
        if [[ ! -f reader-authorized || ! -s /srv/job-hunter/data/tg_userbot.session ]]; then
            compose run --no-deps --rm hunter python -m scripts.auth_tg
            touch reader-authorized
        fi
        ;;
    start)
        start_release "$(cat candidate)"
        mv candidate current
        rm -f hold
        systemctl daemon-reload
        systemctl enable --now job-hunter-{health,update,backup}.timer
        ;;
    update|health|backup|status|notify)
        select_release "$(cat current)"
        case "$1" in
            update) refresh ;;
            health)
                if ! compose exec -T hunter python -m src.health; then
                    compose restart -t 35 hunter || compose up -d --no-build
                    notify 'Сбой проверки состояния, выполнен перезапуск'
                    sleep 25
                    compose exec -T hunter python -m src.health
                fi
                ;;
            backup)
                compose exec -T hunter python -m src.health
                python3 backup.py
                date -u +%FT%TZ >last-backup
                ;;
            notify) notify "Ошибка задачи $2. Проверь журнал службы." ;;
            status)
                compose ps
                compose exec -T hunter python -m src.health
                systemctl list-timers 'job-hunter-*' --no-pager
                if [[ -e hold ]]; then echo 'Updates paused after rollback'; fi
                if [[ -f last-backup ]]; then
                    echo "Last confirmed Blob backup $(cat last-backup)"
                else
                    echo 'No confirmed Blob backup yet'
                fi
                ;;
        esac
        ;;
    *) exit 2 ;;
esac
