#!/usr/bin/env bash
# Installs or updates nightly-backup on the server (run as root from this folder). Idempotent.
# Discord alerts use ops-watch's webhook (/etc/ops-watch/discord-webhook) when it is there.
set -euo pipefail
cd "$(dirname "$0")"
install -d -m 755 /usr/local/lib/nightly-backup
install -d -m 700 /root/backups/nightly
install -m 644 nightly_backup.py /usr/local/lib/nightly-backup/nightly_backup.py
install -m 644 nightly-backup.service nightly-backup.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now nightly-backup.timer
systemctl list-timers nightly-backup.timer --no-pager
