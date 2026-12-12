"""Market hours: the worker does no backtest work Mon-Fri 09:15-15:15 IST (2026-12-12).

The live desk places real orders in those hours on a 1-vCPU VPS, and a replay is
PostgreSQL-heavy. So in that window the worker claims nothing new, and a run or an
analysis already going pauses at its next day / batch and carries on at 15:15. Paper
trading is the desk's own (Node) and is not touched by any of this.

Weekdays only, no exchange holiday list: on a holiday the worker simply waits too.
`python -m backtest.worker --once` is a manual command and is not held back.
"""
import datetime as dt
import time

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
OPEN = dt.time(9, 15)
CLOSE = dt.time(15, 15)
# Sleep in short pieces, so a stop request or a clock change is noticed.
CHUNK_SECONDS = 60


def ist_now():
    return dt.datetime.now(IST)


def in_market_hours(now=None):
    now = (now or ist_now()).astimezone(IST)
    return now.weekday() < 5 and OPEN <= now.time() < CLOSE


def seconds_to_close(now=None):
    """Seconds until 15:15 IST today; 0 outside market hours."""
    now = (now or ist_now()).astimezone(IST)
    if not in_market_hours(now):
        return 0.0
    close = dt.datetime.combine(now.date(), CLOSE, tzinfo=IST)
    return max(0.0, (close - now).total_seconds())


def wait_out(log, what, now=ist_now, sleep=time.sleep, before_wait=None):
    """Blocks while it is market hours. Returns True if it had to wait.

    `before_wait` runs once before the first sleep - the worker ends its open
    PostgreSQL transaction there, so a paused run holds no snapshot for six hours.
    """
    if not in_market_hours(now()):
        return False
    log(f"{what}: market hours (Mon-Fri 09:15-15:15 IST) - paused till 15:15")
    if before_wait:
        before_wait()
    while in_market_hours(now()):
        sleep(min(CHUNK_SECONDS, max(1.0, seconds_to_close(now()))))
    log(f"{what}: market closed - carrying on")
    return True
