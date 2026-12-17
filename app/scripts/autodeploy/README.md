# Auto-deploy (the VPS deploys itself)

From 16 Dec 2026 GitHub's runners could no longer reach the VPS on port 22 (connection timed out on
every try) although the VPS was fine — sshd listening on :22, firewalld open, fail2ban banning
nobody, reachable from a home PC, no Hostinger firewall. So instead of GitHub connecting in to run
`~/deploy.sh`, the VPS looks for new code itself:

- `mo1-autodeploy.timer` fires every 2 minutes and runs `autodeploy.sh` (installed as
  `/usr/local/sbin/mo1-autodeploy`), as root.
- It fetches `origin/main` in `/home/deploy/mo1` as the `deploy` user. A new commit →
  `~/deploy.sh` as `deploy` (checkout main, pull, npm ci, build, pm2 restart) — the same script the
  GitHub job used to run.
- If `app/scripts/backtest` changed, it restarts `backtest-worker` so the worker trades the new
  rules. A backtest run that restart cuts off is queued again by the worker and replayed.
- A commit whose deploy fails is tried 3 times, then left until the next commit.

The GitHub workflow keeps its build check on every PR, so a commit that does not build is caught
before it is merged.

## Install (once, as root on the VPS)

```
bash /home/deploy/mo1/app/scripts/autodeploy/install.sh
```

Run it again if `autodeploy.sh` ever changes (it is copied out of the home directory, which is 700
and labelled for users, not services).

## Day to day

```
journalctl -u mo1-autodeploy -n 50 --no-pager        what it did
systemctl list-timers mo1-autodeploy.timer --no-pager when it looks next
systemctl start mo1-autodeploy                       look (and deploy) right now
systemctl disable --now mo1-autodeploy.timer         turn it off
```

State is in `/var/lib/mo1-autodeploy/` (`deployed` = the last commit deployed, `failed` = a commit
that failed and how many times).
