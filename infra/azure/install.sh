#!/usr/bin/env bash
# Receives one owner-generated archive over host-key-pinned SSH, never via ARM.
set -euo pipefail
umask 077
cloud-init status --wait >/dev/null || { cloud-init status; exit 1; }
systemctl is-active --quiet job-hunter-imds.service
cd /opt/job-hunter
exec 9>/run/job-hunter-maintenance.lock
flock -w 1200 9
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
tar -xf - -C "$work"
install -m 0700 "$work/host.sh" .
install -m 0600 "$work"/{compose.yaml,backup.py,release.py} .
install -m 0644 "$work"/job-hunter*.{service,timer} /etc/systemd/system/
install -m 0600 "$work/account" /etc/job-hunter/
install -m 0640 -g 10001 "$work"/{runtime.env,filters.yaml} /etc/job-hunter/
install -m 0600 -o 10001 -g 10001 "$work/profile.md" /srv/job-hunter/data/
if [[ -f "$work/job_radar.db" && ! -e /srv/job-hunter/data/job_radar.db ]]; then
    install -m 0600 -o 10001 -g 10001 "$work/job_radar.db" /srv/job-hunter/data/
fi
