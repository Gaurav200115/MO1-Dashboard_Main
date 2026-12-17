#!/usr/bin/env bash
# Installs the pull-based deploy (autodeploy.sh) on the VPS. Run once, as root, from anywhere:
#
#   bash /home/deploy/mo1/app/scripts/autodeploy/install.sh
#
# Safe to run again - it overwrites its own files and nothing else. To turn it off:
#   systemctl disable --now mo1-autodeploy.timer
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "run it as root (or with sudo)" >&2
  exit 1
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_USER="${REPO_USER:-deploy}"
REPO_DIR="${REPO_DIR:-/home/deploy/mo1}"
BIN=/usr/local/sbin/mo1-autodeploy

if [ ! -d "$REPO_DIR/.git" ]; then
  echo "$REPO_DIR is not a git checkout - set REPO_DIR=..." >&2
  exit 1
fi
if ! runuser -l "$REPO_USER" -c 'test -x ~/deploy.sh'; then
  echo "~$REPO_USER/deploy.sh is missing or not executable" >&2
  exit 1
fi

# A copy outside the home directory: home dirs here are 700 and SELinux labels them for users,
# not for services. Re-run this script if autodeploy.sh ever changes.
install -D -m 0755 "$HERE/autodeploy.sh" "$BIN"

cat > /etc/systemd/system/mo1-autodeploy.service <<EOF
[Unit]
Description=MO1 dashboard: deploy origin/main when it has a new commit
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Environment=REPO_USER=$REPO_USER
Environment=REPO_DIR=$REPO_DIR
ExecStart=$BIN
TimeoutStartSec=30min
StandardOutput=journal
StandardError=journal
EOF

cat > /etc/systemd/system/mo1-autodeploy.timer <<'EOF'
[Unit]
Description=MO1 dashboard: look for a new commit on main every 2 minutes

[Timer]
OnBootSec=3min
OnUnitActiveSec=2min
AccuracySec=15s

[Install]
WantedBy=timers.target
EOF

command -v restorecon >/dev/null 2>&1 && restorecon -F "$BIN" /etc/systemd/system/mo1-autodeploy.* || true
systemctl daemon-reload
systemctl enable --now mo1-autodeploy.timer >/dev/null

echo "installed. It checks GitHub every 2 minutes and deploys a new commit on main by itself."
echo "  see what it did:   journalctl -u mo1-autodeploy -n 50 --no-pager"
echo "  next check:        systemctl list-timers mo1-autodeploy.timer --no-pager"
echo "  deploy right now:  systemctl start mo1-autodeploy"
systemctl list-timers mo1-autodeploy.timer --no-pager || true
