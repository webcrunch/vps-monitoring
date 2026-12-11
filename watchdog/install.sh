#!/usr/bin/env bash
# Installs or updates ops-watch on the server (run as root from this folder). Idempotent.
# The Discord webhook is not in git: put its URL in /etc/ops-watch/discord-webhook (mode 600).
set -euo pipefail
cd "$(dirname "$0")"
install -d -m 755 /usr/local/lib/ops-watch
install -d -m 700 /etc/ops-watch /var/lib/ops-watch
install -m 644 ops_watch.py /usr/local/lib/ops-watch/ops_watch.py
install -m 644 ops-watch.service ops-watch.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now ops-watch.timer
[ -f /etc/ops-watch/discord-webhook ] || echo "Note: no /etc/ops-watch/discord-webhook yet; messages go to the journal only."
systemctl list-timers ops-watch.timer --no-pager
