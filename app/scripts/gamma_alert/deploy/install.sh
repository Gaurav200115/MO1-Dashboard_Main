#!/usr/bin/env bash
# One-time setup of the Gamma Blast alerts on the VPS. Safe to run again (e.g. after a deploy that
# changed requirements.txt or the files in deploy/). As root:
#
#   RUN_USER=deploy bash /home/deploy/mo1/app/scripts/gamma_alert/deploy/install.sh
#
# RUN_USER is the dashboard's user: it can read the code in the repo and the downloader's Dhan token.
#
# What it does: creates DATA_DIR (/opt/gamma-alert) with data/ state/ export/, a Python venv, a .env
# from .env.example (if there is none) and the systemd service + timer. A new .env is filled from what
# this VPS already has: the Dhan login from the downloader's .env and the Telegram bot from the
# dashboard's .env.local. Nothing secret is printed.
set -euo pipefail

CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="${RUN_USER:-${SUDO_USER:-}}"
DATA_DIR="${DATA_DIR:-/opt/gamma-alert}"
PYTHON="${PYTHON:-python3}"
DHAN_ENV="${DHAN_ENV:-/opt/marketdata/.env}"
APP_ENV="${APP_ENV:-$CODE_DIR/../../.env.local}"

if [ "$(id -u)" -ne 0 ]; then echo "Run it as root (or with sudo)"; exit 1; fi
if [ -z "$RUN_USER" ] || [ "$RUN_USER" = "root" ]; then
  echo "Put RUN_USER=<the dashboard's user> in front, e.g. RUN_USER=deploy"; exit 1
fi
id "$RUN_USER" >/dev/null 2>&1 || { echo "No such user: $RUN_USER"; exit 1; }
as_user() { runuser -u "$RUN_USER" -- "$@"; }
if ! as_user test -r "$CODE_DIR/run.py"; then
  echo "$RUN_USER cannot read $CODE_DIR - run this from that user's copy of the repo."; exit 1
fi
if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
  echo "Python 3.9 or newer is needed (dnf install python3)"; exit 1
fi

echo "code:  $CODE_DIR"
echo "data:  $DATA_DIR"
echo "user:  $RUN_USER"

# --- data folder ----------------------------------------------------------------------------
mkdir -p "$DATA_DIR/data" "$DATA_DIR/state" "$DATA_DIR/export"
chown "$RUN_USER": "$DATA_DIR" "$DATA_DIR/data" "$DATA_DIR/state" "$DATA_DIR/export"
chmod 755 "$DATA_DIR"
chmod 700 "$DATA_DIR/state"                       # may hold a Dhan token

# --- python ---------------------------------------------------------------------------------
if [ ! -x "$DATA_DIR/venv/bin/python" ]; then
  (cd "$DATA_DIR" && as_user "$PYTHON" -m venv "$DATA_DIR/venv")
fi
(cd "$DATA_DIR" && as_user "$DATA_DIR/venv/bin/pip" install -q --disable-pip-version-check -r "$CODE_DIR/requirements.txt")
echo "python packages: installed"

# --- .env -----------------------------------------------------------------------------------
# take FILE KEY [NAME-IN-FILE]: moves one filled-in line into our .env, without showing it
take() {
  local line value
  [ -r "$1" ] || return 1
  line="$(grep -m1 -E "^(export +)?${3:-$2}=" "$1" | tr -d '\r')" || return 1
  value="${line#*=}"
  [ -n "$value" ] || return 1
  grep -v "^$2=" "$DATA_DIR/.env" > "$DATA_DIR/.env.new" || true
  printf '%s=%s\n' "$2" "$value" >> "$DATA_DIR/.env.new"
  cat "$DATA_DIR/.env.new" > "$DATA_DIR/.env"
  rm -f "$DATA_DIR/.env.new"
}
umask 077
if [ ! -f "$DATA_DIR/.env" ]; then
  tr -d '\r' < "$CODE_DIR/.env.example" > "$DATA_DIR/.env"
  if { take "$DHAN_ENV" DHAN_CLIENT_ID || take "$DHAN_ENV" DHAN_CLIENT_ID CLIENT_ID; } \
     && take "$DHAN_ENV" DHAN_PIN && take "$DHAN_ENV" DHAN_TOTP_SECRET; then
    echo ".env: Dhan login copied from the downloader"
  else
    echo ".env: Dhan login NOT found - fill it in"; TODO=1
  fi
  if take "$APP_ENV" TELEGRAM_BOT_TOKEN && take "$APP_ENV" TELEGRAM_CHAT_ID; then
    echo ".env: Telegram bot copied from the dashboard"
  else
    echo ".env: Telegram bot NOT found - fill it in"; TODO=1
  fi
else
  echo ".env: already there - left unchanged"
fi
chown "$RUN_USER": "$DATA_DIR/.env"
chmod 600 "$DATA_DIR/.env"
umask 022

# --- systemd --------------------------------------------------------------------------------
sed -e 's/\r$//' -e "s|@RUN_USER@|$RUN_USER|g" -e "s|@CODE_DIR@|$CODE_DIR|g" -e "s|@DATA_DIR@|$DATA_DIR|g" \
  "$CODE_DIR/deploy/gamma-alert.service.in" > /etc/systemd/system/gamma-alert.service
sed -e 's/\r$//' "$CODE_DIR/deploy/gamma-alert.timer" > /etc/systemd/system/gamma-alert.timer
command -v restorecon >/dev/null 2>&1 && restorecon -R "$DATA_DIR" /etc/systemd/system/gamma-alert.* || true
systemctl daemon-reload
systemctl enable --now gamma-alert.timer >/dev/null
echo "systemd: timer on (weekdays 09:14 IST)"
systemctl list-timers gamma-alert.timer --no-pager || true

# --- a command for everyday use ---------------------------------------------------------------
cat > /usr/local/bin/gamma-alert <<EOT
#!/usr/bin/env bash
# gamma-alert --test-alert | --check | --export [DAY] | --replay FILE   (written by install.sh)
cd "$CODE_DIR" 2>/dev/null || { echo "run it as root or $RUN_USER"; exit 1; }
RUN=("$DATA_DIR/venv/bin/python" run.py "\$@")
export GAMMA_DATA_DIR="$DATA_DIR"
if [ "\$(id -un)" = "$RUN_USER" ]; then exec "\${RUN[@]}"; fi
exec runuser -u "$RUN_USER" -- "\${RUN[@]}"
EOT
chmod 755 /usr/local/bin/gamma-alert

echo
if [ -n "${TODO:-}" ]; then echo "NEXT: nano $DATA_DIR/.env"; fi
echo "Then:  gamma-alert --test-alert     and     gamma-alert --check"
