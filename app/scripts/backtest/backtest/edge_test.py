"""Quant idea 0: do the desk's A, B and C signals beat random entries? (2026-12-25)

A study, not a strategy: it buys nothing. Every A, B and C signal of the range is listed - the live desk's
rule (long v14 / short v10 params, 1-minute closes, till 13:00), each setup on its own, the first of each
stock a day, with no cap, no money and no option check - and the STOCK is followed from the signal
minute's close: after 30 and 60 minutes, at 15:14, at the next open, and at 15:14 one, two and three
sessions later. NIFTY's move over the same time is taken off. For C a fall counts as a gain.

What each is compared with:
  random day    the same stock at the same clock time on one of the 10 sessions before or the 10 after.
                This is the main test: is there anything special about the moment the rule picks?
  later minute  the same stock and day, a random minute in the 60 after the signal: is it worth acting now?
                Minutes BEFORE the signal are never used: a breakout signal only exists because price had
                just risen, so buying before it would be buying with knowledge of the future.
  random level  the same rule on levels moved to a random place at a similar distance from the close
                (0.5-0.85 or 1.15-1.5 times as far, same side): do our pivots matter at all? 20 sets.
  no OI wall    the same rule with every pivot counted as a level: does the OI wall add anything?
For the first two, one entry is drawn for every signal and the average taken, 1,000 times over.

Marks, fixed beforehand: at 15:14 (and for B also day 2) the average move against NIFTY is above the cost
of the trade, beats 95% of the random days, and has t above 2 counted on days.

The run writes every signal to LOGS/edge-test-<from>_<to>.csv.
"""
import csv
import datetime as dt
import random
from array import array
from collections import defaultdict, deque

from . import db
from .config import IST, LOGS, S, ist_time
from .idea_check import mean, pc, t_stat
from .levels import ConfirmedLevel, SymbolPlan, chain_window, fib_pivots, pivot_levels
from .signals import evaluate_symbol, initial_state

INDEX = "NIFTY"
LEGS = ("A", "B", "C")
SIDE = {"A": 1, "B": 1, "C": -1}
HORIZONS = ("30 min", "60 min", "15:14", "next open", "day 1", "day 2", "day 3")
MAIN = {"A": ("15:14",), "B": ("15:14", "day 2"), "C": ("15:14",)}
FIRST_MINUTE, MINUTES, LAST = 9 * 60 + 15, 360, 359          # 09:15 .. 15:14
FORWARD = 3
SAME_DAY = ("30 min", "60 min", "15:14")
# What a trade has to earn back, percent of its value: charges + slippage on Rs 35,000 (the report's
# section 9): intraday Rs 37 + 35, delivery Rs 77 + 24 + 35.
COST_DAY, COST_HELD = 0.21, 0.39
BIG_ACTION = 0.02
MIN_SIGNALS = 30
NONE = float("nan")


def minute_of(at):
    return at.hour * 60 + at.minute - FIRST_MINUTE


class Tape:
    """One session, small enough to keep a few weeks of them: each stock's closes by minute, and its open."""

    def __init__(self, day, bars):
        self.day, self.close, self.open = day, {}, {}
        for symbol, rows in bars.items():
            closes, last = array("d", [NONE]) * MINUTES, None
            for b in rows:
                m = minute_of(b["at"])
                if 0 <= m < MINUTES:
                    closes[m] = b["close"]
            for m in range(MINUTES):                # a minute without a trade: the last price
                if closes[m] == closes[m]:
                    last = closes[m]
                elif last is not None:
                    closes[m] = last
            if rows and minute_of(rows[0]["at"]) <= 5 and minute_of(rows[-1]["at"]) >= LAST - 5:
                self.close[symbol], self.open[symbol] = closes, rows[0]["open"]

    def at(self, symbol, m):
        got = self.close.get(symbol)
        if got is None or not 0 <= m < MINUTES or got[m] != got[m]:
            return None
        return got[m]


def moves(tapes, i, symbol, m, side, factor=None):
    """The seven moves in %, after NIFTY, from minute m of tapes[i]. None unless every one is there.
    `factor(symbol, day, later day)` is what a price of the first day is multiplied by to meet the later."""
    if i + FORWARD >= len(tapes) or m + 60 > LAST:
        return None
    start, base = tapes[i].at(symbol, m), tapes[i].at(INDEX, m)
    if not start or not base:
        return None
    out = []
    points = [(i, m + 30), (i, m + 60), (i, LAST), (i + 1, None)] + [(i + k, LAST) for k in (1, 2, 3)]
    for j, n in points:
        t = tapes[j]
        now = t.open.get(symbol) if n is None else t.at(symbol, n)
        idx = t.open.get(INDEX) if n is None else t.at(INDEX, n)
        if not now or not idx:
            return None
        f = 1.0
        if j != i and factor is not None:
            f = factor(symbol, tapes[i].day, t.day)
            if abs(f - 1) > BIG_ACTION:
                return None                         # a split or a bonus: the minute data's scale is not certain
        out.append(((now / (start * f) - 1) - (idx / base - 1)) * 100 * side)
    return out


# ---------------- signals of one session ----------------

def first_signals(plan, params, path, cutoff):
    """{leg: (minute, price)}: the first signal of each setup on one stock's day. `path` is
    [(at, close, low, high, ema, last 5-min close)]."""
    out = {}
    for leg in LEGS:
        if (plan.major_resistance if leg == "A" else plan.major_support) is None:
            continue
        state = initial_state(plan)
        for at, close, low, high, ema, last in path:
            if at.time() >= cutoff:
                break
            if evaluate_symbol(plan, state, params, close, ema, last, at, True, {leg}, low=low, high=high):
                out[leg] = (minute_of(at), close)
                break
    return out


def moved_plan(plan, rng):
    """The plan with every level at a random place at a similar distance from the close, on its own side."""
    swap = {}
    for lv in plan.marked:
        times = rng.uniform(0.5, 0.85) if rng.random() < 0.5 else rng.uniform(1.15, 1.5)
        swap[lv.pivot] = ConfirmedLevel(lv.pivot, plan.close + (lv.pivot_value - plan.close) * times, lv.kind,
                                        lv.strike, lv.call_oi, lv.put_oi, lv.gap_pct, lv.reach_pct)

    def of(lv):
        return None if lv is None else swap[lv.pivot]
    return SymbolPlan(plan.symbol, plan.close, plan.lot_size, plan.strike_step, of(plan.major_resistance),
                      of(plan.major_support), [swap[lv.pivot] for lv in plan.marked], plan.adr_pct)


def bare_plan(symbol, session):
    """Pivots alone, no OI: every pivot is a level, the major on each side the one nearest the close."""
    pivots = fib_pivots(*session)
    if pivots is None:
        return None
    close = session[2]
    marked = [ConfirmedLevel(label, value, kind, value, 1.0, 1.0, 0.0, abs(value - close) / close * 100)
              for label, value, kind in pivot_levels(pivots, close) if value > 0]

    def nearest(kind):
        return min((lv for lv in marked if lv.kind == kind), key=lambda lv: lv.reach_pct, default=None)
    return SymbolPlan(symbol, close, 1, None, nearest("resistance"), nearest("support"), marked)


# ---------------- the tally ----------------

class Tally:
    def __init__(self, repeats):
        self.repeats = repeats
        self.rows = {leg: [] for leg in LEGS}                       # (date, moves)
        self.sums = {(pool, leg): [[0.0] * repeats for _ in HORIZONS]
                     for pool in ("random day", "later minute") for leg in LEGS}
        self.used = defaultdict(int)
        self.paired = {key: [0.0] * len(HORIZONS) for key in self.sums}
        self.bare = {leg: [] for leg in LEGS}
        self.sets = defaultdict(lambda: ([0.0] * len(HORIZONS), [0]))
        self.dropped = 0

    def draw(self, pool, leg, own, options, rng):
        """One random entry for this signal in each of the repeats."""
        if not options:
            return
        self.used[(pool, leg)] += 1
        for h, v in enumerate(own):
            self.paired[(pool, leg)][h] += v
        picks = rng.choices(options, k=self.repeats)
        for h, sums in enumerate(self.sums[(pool, leg)]):
            for r, got in enumerate(picks):
                sums[r] += got[h]

    def beaten(self, pool, leg, h):
        """(the random average, % of the repeats the signals beat) on the signals that had a match."""
        n = self.used[(pool, leg)]
        if not n:
            return None, None
        own, sums = self.paired[(pool, leg)][h], self.sums[(pool, leg)][h]
        return sum(sums) / self.repeats / n, sum(own > s for s in sums) / self.repeats * 100

    def add_set(self, number, leg, got):
        total, n = self.sets[(number, leg)]
        n[0] += 1
        for h, v in enumerate(got):
            total[h] += v

    def level_sets(self, leg, h):
        return [total[h] / n[0] for (_, which), (total, n) in self.sets.items() if which == leg and n[0]]


# ---------------- the run ----------------

def run_range(conn, strategies, start, end, floors=None, on_progress=None, **_):
    """The study over [start, end]. Returns (no positions, notes, no ledger, sessions, the report's lines)."""
    from . import runner                                    # late: the runner imports this module
    strategy = strategies[0]
    params, sid = strategy["params"], strategy["id"]
    near, reach = params["neighbourDays"], params["laterMinutes"]
    cutoff = ist_time(params["entryCutoffIst"])
    rng = random.Random(20261225)                           # fixed: the same run gives the same report
    notes = {"signals": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
             "bySetup": defaultdict(int), "symbols": 0, "incomplete": 0}
    sessions = db.trading_days(conn, start, end)
    if not sessions:
        raise SystemExit(f"no trading days between {start} and {end}")
    after = [d for d in db.trading_days(conn, end + dt.timedelta(days=1), end + dt.timedelta(days=45))]
    before = db.trading_days(conn, start - dt.timedelta(days=45), start - dt.timedelta(days=1))[-near:]
    days = before + sessions + after[:near + FORWARD]
    in_range = set(sessions)

    # Every stock any month here trades, so a stock is there on the days around its own signals too.
    by_month = {}
    for d in days:
        by_month.setdefault(d.replace(day=1), None)
    for month in by_month:
        by_month[month] = db.option_universe(conn, month)
    everyone = sorted({s for names in by_month.values() for s in names})
    actions = db.corporate_actions(conn, everyone, days[0], days[-1])

    def factor(symbol, a, b):
        f = 1.0
        for ex, v in actions.get(symbol, ()):
            if a < ex <= b:
                f *= v
        return f

    tally, tapes, events = Tally(params["repeats"]), deque(), {}
    done = 0

    def settle(i):
        """tapes[i]'s signals: every session they and their random days need is loaded by now."""
        window = list(tapes)
        day = window[i].day
        for kind, leg, symbol, m, price in events.pop(day, ()):
            side = SIDE[leg]
            got = moves(window, i, symbol, m, side, factor)
            if got is None:
                tally.dropped += kind == "real"
                continue
            if kind == "bare":
                tally.bare[leg].append((day, got))
            elif kind != "real":
                tally.add_set(kind, leg, got)
            else:
                tally.rows[leg].append((day, symbol, m, price, got))
                other = [moves(window, j, symbol, m, side, factor)
                         for j in range(max(0, i - near), min(len(window), i + near + 1)) if j != i]
                later = [moves(window, i, symbol, n, side, factor) for n in range(m + 1, m + reach + 1)]
                tally.draw("random day", leg, got, [x for x in other if x], rng)
                tally.draw("later minute", leg, got, [x for x in later if x], rng)

    settled = 0                                             # sessions settled so far, counted over `days`
    for position, day in enumerate(days):
        months = {(day + dt.timedelta(days=n)).replace(day=1) for n in (-31, -15, 0, 15, 31)}
        names = sorted({s for month in months for s in by_month.get(month) or ()})
        bars = db.spot_bars(conn, day, names + [INDEX]) if names else {}
        tapes.append(Tape(day, bars))
        if day in in_range:
            events[day] = signals_of(conn, runner, day, strategy, by_month[day.replace(day=1)], bars, cutoff,
                                     rng, notes)
            done += 1
            if on_progress and done % S.PROGRESS_EVERY == 0:
                on_progress(done, len(sessions), day)
        while settled <= position - near - FORWARD:
            settle(settled - (position + 1 - len(tapes)))
            settled += 1
            while len(tapes) > 2 * near + FORWARD + 1:
                tapes.popleft()
    while settled < len(days):                              # the last days: whatever lies ahead of them
        settle(settled - (len(days) - len(tapes)))
        settled += 1

    write_csv(tally, start, end)
    return [], notes, None, len(sessions), report(tally, params, start, end)


def signals_of(conn, runner, day, strategy, universe, bars, cutoff, rng, notes):
    """Every signal of one session: [(kind, leg, symbol, minute, price)] - kind "real", "bare" (no OI
    wall) or the number of a random-level set."""
    params, sid = strategy["params"], strategy["id"]
    prev = db.previous_trading_day(conn, day)
    if prev is None or not universe:
        notes["skipped"]["no option universe for the month"] += 1
        return []
    plans = runner._session_plans(conn, day, prev, [strategy], universe)[sid]
    factors, ohlc = db.adjust_factors(conn, universe, prev, day), db.session_ohlc(conn, prev, universe)
    bare = {s: bare_plan(s, tuple(v * factors.get(s, 1.0) for v in row)) for s, row in ohlc.items()}
    symbols = sorted(s for s in set(plans) | {s for s, p in bare.items() if p} if bars.get(s))
    notes["symbols"] = max(notes["symbols"], len(symbols))
    period, interval = params["emaPeriod"], params["emaIntervalMinutes"]
    seeds = runner._seed_closes(conn, day, prev, symbols, period, interval)
    out = []
    for symbol in symbols:
        clock, path = runner.SymbolClock(period, interval, seeds.get(symbol, [])), []
        for b in bars[symbol]:
            if b["at"].time() >= cutoff:
                break
            clock.push_minute(b)
            path.append((b["at"], b["close"], b["low"], b["high"], clock.value, clock.last_bar_close))

        def add(kind, plan):
            for leg, (m, price) in first_signals(plan, params, path, cutoff).items():
                out.append((kind, leg, symbol, m, price))
                if kind == "real":
                    notes["signals"] += 1
        if symbol in plans:
            add("real", plans[symbol])
            for number in range(params["levelSets"]):
                add(number, moved_plan(plans[symbol], rng))
        if bare.get(symbol):
            add("bare", bare[symbol])
    return out


# ---------------- the report ----------------

def per_day(rows, h):
    days = defaultdict(list)
    for row in rows:
        days[row[0]].append(row[-1][h])
    return [sum(v) / len(v) for _, v in sorted(days.items())]


def report(tally, params, start, end):
    L = [f"IDEA 0 - EDGE TEST  {start} to {end}",
         "How the STOCK moved after each signal, with NIFTY's move taken off. For C a fall is a gain.",
         f"A trade has to earn back about {COST_DAY:.2f}% within the day, {COST_HELD:.2f}% if held overnight."]
    if tally.dropped:
        L.append(f"{tally.dropped} signals left out: prices missing, a split or bonus, or too near the end of the data.")
    for leg in LEGS:
        rows = tally.rows[leg]
        L += ["", f"SETUP {leg}: {len(rows)} signals on {len({r[0] for r in rows})} days"]
        if not rows:
            continue
        L.append(f"  {'after':<11}{'signal':>8}{'t(days)':>9}  |{'random day':>11}{'beats':>7}  |"
                 f"{'later min.':>11}{'beats':>7}  |{'random level':>13}{'beats':>8}  |{'no OI wall':>11}")
        for h, name in enumerate(HORIZONS):
            own = mean([r[-1][h] for r in rows])
            t = t_stat(per_day(rows, h))
            cells = []
            for pool in ("random day", "later minute"):
                average, beats = tally.beaten(pool, leg, h)
                cells.append(f"{pc(average):>11}{'-' if beats is None else f'{beats:.0f}%':>7}  |")
            sets = tally.level_sets(leg, h)
            beats = f"{sum(own > x for x in sets)}/{len(sets)}" if sets else "-"
            L.append(f"  {name:<11}{pc(own):>8}{'-' if t is None else f'{t:.1f}':>9}  |" + "".join(cells)
                     + f"{pc(mean(sets)):>13}{beats:>8}  |{pc(mean([g[h] for _, g in tally.bare[leg]])):>11}")
        L.append("  Year by year (15:14): " + ", ".join(
            f"{year} {pc(mean([r[-1][2] for r in rows if r[0].year == year]))} "
            f"({sum(r[0].year == year for r in rows)})" for year in sorted({r[0].year for r in rows})))
        for name in MAIN[leg]:
            h = HORIZONS.index(name)
            own, t = mean([r[-1][h] for r in rows]), t_stat(per_day(rows, h))
            _, beats = tally.beaten("random day", leg, h)
            cost = COST_DAY if name in SAME_DAY else COST_HELD
            marks = [(f"above the {cost:.2f}% cost", own > cost),
                     ("beats 95% of random days", beats is not None and beats >= 95),
                     ("t above 2", t is not None and t > 2)]
            verdict = ("TOO FEW SIGNALS" if len(rows) < MIN_SIGNALS
                       else "PASSED" if all(ok for _, ok in marks) else "NOT PASSED")
            L.append(f"  {name}: {verdict} - " + ", ".join(f"{text} {'yes' if ok else 'NO'}" for text, ok in marks))
    L += ["", "How to read it",
          "  random day    same stock, same time, on one of the 20 sessions around. 'beats' = in how many of",
          f"                the {params['repeats']:,} random sets the signals did better. 50% is pure luck.",
          "  later min.    same stock and day, a random minute in the next hour.",
          "  random level  the same rule on levels moved to a random place. If it does as well, our levels add",
          f"                nothing. 'beats' counts the {params['levelSets']} sets.",
          "  no OI wall    the same rule on every pivot. If it does as well, the OI wall adds nothing.",
          "  A setup that does not pass at 15:14 should not get more filters as an intraday trade."]
    return L


def write_csv(tally, start, end):
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        with (LOGS / f"edge-test-{start}_{end}.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "setup", "symbol", "time", "price"] + [f"{h} % vs NIFTY" for h in HORIZONS])
            for leg in LEGS:
                for day, symbol, m, price, got in tally.rows[leg]:
                    clock = m + FIRST_MINUTE
                    w.writerow([day, leg, symbol, f"{clock // 60:02d}:{clock % 60:02d}", round(price, 2)]
                               + [round(x, 4) for x in got])
    except OSError:
        pass                                                # the report is what matters; it is stored with the run
