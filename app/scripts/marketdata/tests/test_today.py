"""Today's data the same evening (2026-12-06).

What this file pins down, with stand-ins (no PostgreSQL, no Dhan, no NSE):

  - the run's last day is today from TODAY_AFTER (15:45 IST) on, yesterday before it, and the day
    before after midnight; a fixed END_DATE always wins
  - an empty Dhan answer for TODAY is a gap (fetched again later), never "done with 0 bars";
    an empty answer for a past day is still done (a quiet strike, a holiday)
  - the run waits for NSE's F&O bhavcopy for today only on a weekday evening when today is missing,
    checks every TODAY_POLL_MINUTES, and gives up at TODAY_WAIT_UNTIL or the end of the run window

    py -3.12 tests/test_today.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from marketdata import backfill, config, db
from marketdata.config import IST, S
from marketdata.jobs import minute

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def at(d, h, m):
    return dt.datetime.combine(d, dt.time(h, m), tzinfo=IST)


MON = dt.date(2026, 12, 7)          # a Monday
SAT = dt.date(2026, 12, 5)

# ---------------- the run's last day ----------------
check("settings", (S.TODAY_AFTER, S.TODAY_WAIT_UNTIL, S.TODAY_POLL_MINUTES), ("15:45", "23:00", 15))
check("15:44: yesterday", config.end_date(at(MON, 15, 44)), MON - dt.timedelta(days=1))
check("15:45: today", config.end_date(at(MON, 15, 45)), MON)
check("16:00: today", config.end_date(at(MON, 16, 0)), MON)
check("23:59: today", config.end_date(at(MON, 23, 59)), MON)
check("02:00 next day: the evening's day", config.end_date(at(MON + dt.timedelta(days=1), 2, 0)), MON)
check("today_in_range at 16:00", config.today_in_range(at(MON, 16, 0)), True)
check("today_in_range at 02:00", config.today_in_range(at(MON, 2, 0)), False)
S.END_DATE = "2026-11-30"
check("a fixed END_DATE wins", config.end_date(at(MON, 16, 0)), dt.date(2026, 11, 30))
check("a fixed END_DATE: today never 'in range'", config.today_in_range(at(dt.date(2026, 11, 30), 16, 0)), False)
S.END_DATE = None

# ---------------- empty answer for today: a gap, not done ----------------
gaps, done, logged = [], [], []
db.add_gap = lambda conn, ds, sym, series, d, why: gaps.append((sym, d, why))
db.mark_done = lambda conn, ds, sym, series, d, n: done.append((sym, d, n))
db.insert_rows = lambda *a, **k: None


class Conn:
    def commit(self):
        pass


class Ctx:
    conn = Conn()

    def log(self, *a):
        logged.append(a)


today = config.today_ist()
past = today - dt.timedelta(days=3)
empty = lambda body, d: []
minute._handle(Ctx(), "options_1min", "SBIN", "ATM:CALL", [past, today], [([past, today], 200, {}, 0.1, "")],
               empty, "option_1min", [], 10)
check("past day empty: done with 0", done, [("SBIN", past, 0)])
check("today empty: a gap, fetched again later", gaps, [("SBIN", today, minute.NOT_YET)])
gaps.clear(); done.clear()
minute._handle(Ctx(), "spot_1min", "SBIN", "1m", [today], [([today], 200, {}, 0.1, "")],
               lambda body, d: [("row",)], "spot_1min", [], 10)
check("today with bars: done", (done, gaps), ([("SBIN", today, 1)], []))

# ---------------- waiting for today's NSE file ----------------
class RunCtx:
    def __init__(self, sessions, deadline=None):
        self.sessions, self.deadline, self.end = sessions, deadline, sessions[-1] if sessions else None
        self.notes = []
        self.progress = self

    def write(self, state, note=""):
        self.notes.append(note)

    def time_up(self):
        return False


check("weekday evening, today missing: wait", backfill._today_missing(RunCtx([MON - dt.timedelta(days=3)]), at(MON, 16, 5)), True)
check("today already in: no wait", backfill._today_missing(RunCtx([MON]), at(MON, 16, 5)), False)
check("Saturday: no wait", backfill._today_missing(RunCtx([SAT - dt.timedelta(days=1)]), at(SAT, 16, 5)), False)
check("after midnight: no wait", backfill._today_missing(RunCtx([MON]), at(MON + dt.timedelta(days=1), 1, 0)), False)


class Clock:
    def __init__(self, start):
        self.now = start

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += dt.timedelta(seconds=seconds)


def run_wait(start, out_at=None, deadline=None, raise_first=False):
    clock, calls = Clock(start), []

    def get(s, url, want_zip=True):
        calls.append(clock.now.strftime("%H:%M"))
        if raise_first and len(calls) == 1:
            raise RuntimeError("NSE 503")
        return (b"zip" if out_at and clock.now >= out_at else None), 0.1

    got = backfill._wait_for_today(RunCtx([MON - dt.timedelta(days=3)], deadline), get=get, sleep=clock.sleep, clock=clock)
    return got, calls


got, calls = run_wait(at(MON, 16, 10), out_at=at(MON, 17, 0))
check("file out at 17:00: found on the 17:10 check", (got, calls[-1], len(calls)), (True, "17:10", 5))
got, calls = run_wait(at(MON, 16, 10))
check("never out: gives up after the last check before 23:00", (got, calls[-1]), (False, "22:55"))
got, calls = run_wait(at(MON, 16, 10), deadline=at(MON, 17, 0))
check("window closes first: stops before it", (got, calls[-1]), (False, "16:55"))
got, calls = run_wait(at(MON, 16, 10), out_at=at(MON, 16, 0), raise_first=True)
check("an NSE error is not the end: checks again", (got, calls), (True, ["16:10", "16:25"]))
wait_ctx = RunCtx([MON - dt.timedelta(days=3)])
clock = Clock(at(MON, 16, 10))
backfill._wait_for_today(wait_ctx, get=lambda s, url, want_zip=True: (None, 0.1), sleep=clock.sleep, clock=clock)
check("progress written every minute while waiting (dashboard's 5-min stale check)",
      len(wait_ctx.notes), (22 * 60 + 55 - (16 * 60 + 10)))
got, calls = run_wait(at(MON, 23, 30))
check("already past 23:00: one check, no wait", (got, calls), (False, ["23:30"]))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
