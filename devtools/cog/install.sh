#!/usr/bin/env bash
# install.sh: playground mode's host pieces (run as root; idempotent). Run again after an engine update.
#   - /usr/local/sbin/astryx-org (devtools/cog/astryx-org), root-owned, and the ONE sudoers line that lets the front's
#     user run it (src/astryx/cog_life.py)
#   - the cog's web services stop in 5 s (uvicorn otherwise waits 90 s for every open browser stream)
#   - astryx-cog-life.timer: `cog_life.py tick` every minute (meter + reap; it does nothing while playground mode is off)
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "install.sh: run as root" >&2; exit 2; }
ENGINE=$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)
SVC=${ASTRYX_USER:-astryx}

install -o root -g root -m 755 "$ENGINE/devtools/cog/astryx-org" /usr/local/sbin/astryx-org
install -d -o root -g root -m 755 /etc/astryx
[ -f /etc/astryx/astryx-org.env ] || printf 'ENGINE=%s\n' "$ENGINE" > /etc/astryx/astryx-org.env
chmod 644 /etc/astryx/astryx-org.env
SUDO=$(mktemp)
echo "$SVC ALL=(root) NOPASSWD: /usr/local/sbin/astryx-org" > "$SUDO"
visudo -cqf "$SUDO" && install -o root -g root -m 440 "$SUDO" /etc/sudoers.d/astryx-org
rm -f "$SUDO"

for u in astryx-observatory.service astryx-observatory-org@.service astryx-canvas@.service; do   # org-home: the cog's own units, one per host
  install -d "/etc/systemd/system/$u.d"
  printf '[Service]\nTimeoutStopSec=5\n' > "/etc/systemd/system/$u.d/stop-timeout.conf"
done

cat > /etc/systemd/system/astryx-cog-life.service <<U   # org-home: the cog's own units, one per host
[Unit]
Description=astryx cog: playground companies (meter tokens, pause the idle, shut down the long-paused)
[Service]
Type=oneshot
User=$SVC
WorkingDirectory=$ENGINE
ExecStart=$ENGINE/venv/bin/python $ENGINE/src/astryx/cog_life.py tick
TimeoutStartSec=300
U
cat > /etc/systemd/system/astryx-cog-life.timer <<'U'   # org-home: the cog's own units, one per host
[Unit]
Description=astryx cog: playground companies, every minute
[Timer]
OnBootSec=2min
OnUnitInactiveSec=60s
AccuracySec=5s
[Install]
WantedBy=timers.target
U
systemctl daemon-reload
systemctl enable --now astryx-cog-life.timer >/dev/null   # org-home: the cog's own units, one per host
echo "install.sh: astryx-org, its sudoers line, stop timeouts and astryx-cog-life.timer are in place"
