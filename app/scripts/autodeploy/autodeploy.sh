#!/usr/bin/env bash
# Pull-based deploy for the MO1 dashboard (2026-12-17).
#
# Why: GitHub's runners stopped reaching the VPS on port 22 (connection timed out, every try, from
# 16 Dec 2026) while the VPS itself was fine - sshd on :22, firewalld open, fail2ban banning nobody,
# reachable from Gaurav's PC. The block sits upstream, in the host's network. So the VPS now asks
# GitHub instead of waiting to be called: an outgoing fetch that no inbound filter can stop.
#
# Run every 2 minutes by mo1-autodeploy.timer, as root (install.sh). Each run:
#   1. fetches origin/main in the live repo, as the repo's user
#   2. if it is the commit last deployed, does nothing
#   3. otherwise runs that user's ~/deploy.sh (checkout main, pull, npm ci, build, pm2 restart)
#   4. if the backtest code changed, restarts backtest-worker so it trades the new rules - the
#      worker queues again any run the restart cut off
# A commit whose deploy fails is tried MAX_TRIES times, then left alone until the next commit, so
# a broken build is not rebuilt every 2 minutes. Everything goes to the journal:
#   journalctl -u mo1-autodeploy -n 50
set -uo pipefail

REPO_USER="${REPO_USER:-deploy}"
REPO_DIR="${REPO_DIR:-/home/deploy/mo1}"
STATE_DIR="${STATE_DIR:-/var/lib/mo1-autodeploy}"
MAX_TRIES="${MAX_TRIES:-3}"
WORKER="${WORKER:-backtest-worker}"

mkdir -p "$STATE_DIR"

# One at a time: a deploy takes minutes and the timer fires every 2.
exec 9>"$STATE_DIR/lock"
if ! flock -n 9; then
  echo "a deploy is still running - skipping this check"
  exit 0
fi

as_user() {
  # A login shell, as `su - deploy` gives: the user's PATH (node, npm, pm2) and HOME.
  runuser -l "$REPO_USER" -c "cd '$REPO_DIR' && $1"
}

if ! as_user "git fetch -q origin main"; then
  echo "git fetch failed - GitHub unreachable? will try again in 2 minutes"
  exit 1
fi
# tail: a login shell may print a banner before the hash.
remote="$(as_user "git rev-parse origin/main" | tail -n1)"
if [ -z "$remote" ]; then echo "could not read origin/main"; exit 1; fi

# First run: whatever is checked out now counts as deployed.
if [ ! -s "$STATE_DIR/deployed" ]; then
  as_user "git rev-parse HEAD" | tail -n1 > "$STATE_DIR/deployed"
fi
deployed="$(cat "$STATE_DIR/deployed")"

if [ "$remote" = "$deployed" ]; then
  exit 0
fi

# A commit that already failed MAX_TRIES times waits for the next one.
tries=0
if [ -s "$STATE_DIR/failed" ]; then
  read -r failed_sha failed_tries < "$STATE_DIR/failed" || true
  if [ "${failed_sha:-}" = "$remote" ]; then
    tries="${failed_tries:-0}"
  fi
fi
if [ "$tries" -ge "$MAX_TRIES" ]; then
  exit 0
fi

echo "deploying ${remote:0:7} (was ${deployed:0:7}), try $((tries + 1)) of $MAX_TRIES"
if runuser -l "$REPO_USER" -c '~/deploy.sh'; then
  echo "$remote" > "$STATE_DIR/deployed"
  rm -f "$STATE_DIR/failed"
  echo "deployed ${remote:0:7}"
  # The worker loads the rules once, at start. Unknown history (a force-push) counts as changed.
  if as_user "git diff --quiet '$deployed' '$remote' -- app/scripts/backtest" 2>/dev/null; then
    echo "backtest code unchanged - $WORKER left running"
  elif systemctl is-enabled --quiet "$WORKER" 2>/dev/null; then
    systemctl restart "$WORKER" && echo "backtest code changed - $WORKER restarted"
  fi
  exit 0
fi

echo "$remote $((tries + 1))" > "$STATE_DIR/failed"
echo "deploy of ${remote:0:7} FAILED (try $((tries + 1)) of $MAX_TRIES) - the site may be on the old build"
exit 1
