"""The worker's market-hours pause (backtest/market_hours.py).

    py -3.12 tests/test_market_hours.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backtest import market_hours as mh  # noqa: E402

IST = mh.IST
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got!r}\n      want {want!r}")


def at(y, m, d, hh, mm, ss=0):
    return dt.datetime(y, m, d, hh, mm, ss, tzinfo=IST)


# 2026-12-14 is a Monday, 2026-12-19 a Saturday.
check("Mon 09:14:59 - before the open", mh.in_market_hours(at(2026, 12, 14, 9, 14, 59)), False)
check("Mon 09:15 - paused", mh.in_market_hours(at(2026, 12, 14, 9, 15)), True)
check("Fri 15:14:59 - paused", mh.in_market_hours(at(2026, 12, 18, 15, 14, 59)), True)
check("Fri 15:15 - free again", mh.in_market_hours(at(2026, 12, 18, 15, 15)), False)
check("Sat noon - free", mh.in_market_hours(at(2026, 12, 19, 12, 0)), False)
check("a UTC clock is read in IST: 04:00 UTC Mon = 09:30 IST",
      mh.in_market_hours(dt.datetime(2026, 12, 14, 4, 0, tzinfo=dt.timezone.utc)), True)
check("seconds to 15:15 from 15:00", mh.seconds_to_close(at(2026, 12, 14, 15, 0)), 900.0)
check("seconds to close outside hours", mh.seconds_to_close(at(2026, 12, 14, 16, 0)), 0.0)

# wait_out on a fake clock: sleeps till 15:15, ends the transaction once, logs in and out.
clock = [at(2026, 12, 14, 15, 12)]
slept, lines, ended = [], [], []


def fake_sleep(s):
    slept.append(s)
    clock[0] += dt.timedelta(seconds=s)


waited = mh.wait_out(lines.append, "run x", now=lambda: clock[0], sleep=fake_sleep,
                     before_wait=lambda: ended.append(1))
check("waited", waited, True)
check("woke at 15:15", clock[0], at(2026, 12, 14, 15, 15))
check("slept in pieces of at most a minute", max(slept) <= 60, True)
check("transaction ended once", ended, [1])
check("logged the pause and the resume", len(lines), 2)

clock[0] = at(2026, 12, 14, 16, 0)
check("outside hours it returns at once", mh.wait_out(lines.append, "q", now=lambda: clock[0],
                                                       sleep=fake_sleep), False)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
