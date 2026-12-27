"""The Gamma Blast alerts, traded over the NIFTY archive (2026-12-27).

The live alerts (app/scripts/gamma_alert) score every NIFTY expiry afternoon 0-4 and only send messages.
This buys an option on them, so the score can be judged on a year of expiries. The scoring is not copied:
`gamma_alert.signals.read` and the repeat rule `gamma_alert.repeats.blocked` are imported and run on the
archive's minutes, as they run on the live chain. (The worker loads them once: after a change in
app/scripts/gamma_alert alone, restart backtest-worker.)

  GB4     every Gamma Blast alert (4/4): 1 lot of the ATM call (up) or put (down)
  GB3     every alert, watchlist (3/4) and blast: towards the wall the score is about
  GB1400  the yardstick: the ATM call AND the ATM put at 14:00 on every expiry, no score

  entry   a poll at 14:20 sees the minutes up to 14:19; the trade is bought at the open of 14:21 - a minute
          to read the message and press the button. No entry on a poll after 15:10
  stop    half the entry premium. Once the premium has doubled: half the highest premium since entry (so
          the entry price at first). Tested on each minute's low before its high may raise it
  exit    15:20 at the latest. One trade open at a time, 2 a day (GB1400: its two at once)

What the archive cannot give, and what is done about it:
  - The minutes hold ATM+-10 (500 points each way), the live chain every strike. A strike outside is known
    by its last open interest seen today, else by yesterday's close (F&O bhavcopy). So a bigger wall far
    away counts here as it does live, and takes the "wall nearby" point away.
  - A held contract whose strike has left ATM+-10 has no minutes any more. It is 500 points in or out of
    the money by then, within two hours of its end: its price is what it is worth against spot.
  - No bid / ask. The marks count 1% of the premium on each side; the Spread box works as everywhere.

Every run also prices the plain buy at every scored poll of every expiry (same stop, same exit), both
sides. That gives the two comparisons under a run: the same buy at the same minute on the other expiry
days, and every poll sorted by its score.
"""
import bisect
import datetime as dt
import sys
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

from . import costs, db
from .config import IST
from .idea_check import FIRST_PART, MIN_TRADES, T_NEEDED, by_day, costed, mean, pc, rs, t_stat
from .ledger import Ledger
from .position import Position, close_position

_ALERTS = str(Path(__file__).resolve().parents[2] / "gamma_alert")
if _ALERTS not in sys.path:
    sys.path.append(_ALERTS)                    # last, so nothing of the backtest's own is hidden by it
from gamma_alert import config as alert_config, repeats, signals  # noqa: E402
from gamma_alert.providers.base import Chain, Quote  # noqa: E402

SYMBOL = "NIFTY"
MINUTES = 375                   # 09:15 .. 15:29
FULL_SERIES = 42                # ATM+-10, calls and puts
FRESH = 5                       # a strike without a bar for this many minutes has left the archive's band
ENTRY_TRIES = 3                 # minutes to wait for a first price in the contract
MIN_OI_SHARE = 0.9              # rows of the day that must carry open interest


def minute_of(text):
    """"13:30" -> 255, minutes after 09:15."""
    t = dt.datetime.strptime(text, "%H:%M")
    return (t.hour - 9) * 60 + t.minute - 15


def scoring_settings(params):
    """The live script's settings from the rule's own numbers - never from a .env."""
    return alert_config.load(Path(__file__).resolve().parent, params["scoring"])


# ---------------- one expiry day ----------------

class Day:
    """One expiry's minutes, read as the live script would have seen them."""

    def __init__(self, day, lot_size, spot, rows, yesterday):
        """spot {minute: (o, h, l, c)}; rows [(minute, strike, side, o, h, l, c, volume, oi, spot)];
        yesterday {strike: {"CE": oi, "PE": oi}}."""
        self.day, self.lot_size, self.yesterday = day, lot_size, yesterday
        self.spot = dict(spot)
        self.legs = defaultdict(dict)                   # (strike, side) -> {minute: (o, h, l, c)}
        flow, self.band = defaultdict(list), {}         # (minute, volume so far, OI); minute -> (low, high strike)
        with_oi = 0
        for m, strike, side, o, h, l, c, volume, oi, at_spot in sorted(rows, key=lambda r: r[0]):
            key = (strike, side)
            self.legs[key][m] = (o, h, l, c)
            before = flow[key][-1] if flow[key] else (None, 0, 0)
            flow[key].append((m, before[1] + (volume or 0), before[2] if oi is None else oi))
            with_oi += oi is not None
            low, high = self.band.get(m, (strike, strike))
            self.band[m] = (min(low, strike), max(high, strike))
            if m not in self.spot and at_spot:          # an index minute the archive lacks
                self.spot[m] = (at_spot,) * 4
        self.flow = {k: ([x[0] for x in v], v) for k, v in flow.items()}
        self.oi_share = with_oi / len(rows) if rows else 0.0
        self.bars = [(self.at(m), *self.spot[m]) for m in sorted(self.spot)]
        self._bar_minutes = sorted(self.spot)

    def at(self, minute, second=0):
        return dt.datetime.combine(self.day, dt.time(9, 15), tzinfo=IST) + dt.timedelta(minutes=minute, seconds=second)

    def bars_before(self, minute):
        return self.bars[:bisect.bisect_left(self._bar_minutes, minute)]

    def chain(self, poll):
        """The option chain of a poll at `poll` minutes after 09:15, built only from the minutes before it.
        None when the archive has no spot or no options for that moment."""
        now = self.spot.get(poll - 1)
        strikes, far, outside = {}, {"CE": (0, None), "PE": (0, None)}, set()

        def put(strike, side, quote):
            strikes.setdefault(strike, {"CE": Quote(), "PE": Quote()})[side] = quote
        for (strike, side), (minutes, flow) in self.flow.items():
            i = bisect.bisect_left(minutes, poll) - 1
            if i < 0:
                continue
            m, volume, oi = flow[i]
            if m >= poll - FRESH:
                put(strike, side, Quote(oi=oi, volume=volume, ltp=self.legs[strike, side][m][3]))
            elif oi > far[side][0]:
                far[side] = (oi, strike)
        if now is None or not strikes:
            return None
        for strike, pair in self.yesterday.items():
            for side in ("CE", "PE"):
                seen = self.flow.get((strike, side))
                if (not seen or seen[0][0] >= poll) and pair.get(side, 0) > far[side][0]:
                    far[side] = (pair[side], strike)
        for side, (oi, strike) in far.items():          # only the heaviest one outside can be the wall
            if strike is not None and strikes.get(strike, {}).get(side, Quote()).oi < oi:
                put(strike, side, Quote(oi=oi))
                outside.add((strike, side))
        chain = Chain(SYMBOL, self.day, self.at(poll, 5), now[3], self.lot_size, strikes)
        chain.outside = outside
        return chain

    def price_bar(self, strike, side, minute):
        """(bar, True when it is a worth-against-spot price); None when nothing is known of that minute."""
        bar = self.legs.get((strike, side), {}).get(minute)
        if bar is not None:
            return bar, False
        band, spot = self.band.get(minute), self.spot.get(minute)
        if band is None or spot is None or band[0] <= strike <= band[1]:
            return None
        o, h, l, c = spot
        if side == "CE":
            return tuple(max(costs.FLOOR, x - strike) for x in (o, h, l, c)), True
        return tuple(max(costs.FLOOR, strike - x) for x in (o, l, h, c)), True


def load_day(conn, day):
    """(Day, None), or (None, why the day cannot be replayed)."""
    lot = db.index_lot_size(conn, day, SYMBOL, day)
    if not lot:
        return None, "no lot size in the NSE file (before July 2024)"
    if db.index_coverage(conn, day, SYMBOL) < db.INDEX_SERIES_PER_DAY:
        return None, "options not downloaded"
    rows = db.index_option_minutes(conn, day, SYMBOL, day)
    if not rows:
        return None, "options not downloaded"
    spot = {(b["at"].hour - 9) * 60 + b["at"].minute - 15: (b["open"], b["high"], b["low"], b["close"])
            for b in db.spot_bars(conn, day, [SYMBOL]).get(SYMBOL, [])}
    prev = db.previous_trading_day(conn, day)
    yesterday = db.option_chain(conn, prev, SYMBOL, day, instrument="OPTIDX") if prev else {}
    out = Day(day, lot, spot, rows, yesterday)
    if out.oi_share < MIN_OI_SHARE:
        return None, "no minute open interest stored"
    return out, None


def polls(settings):
    """[(minutes after 09:15, scored)] - the live script's own times."""
    def m(t):
        return (t.hour - 9) * 60 + t.minute - 15
    first, last, step = m(settings.alert_start), m(settings.alert_end), settings.poll_minutes
    morning = m(settings.baseline_start) if settings.baseline_start else first
    early = [x for x in range(first - step, morning - 1, -step)][::-1]
    return [(x, False) for x in early] + [(x, True) for x in range(first, last + 1, step)]


def read_day(day, settings):
    """{poll: Reading} of the scored polls, each read with the day's earlier polls behind it."""
    history, out = [], {}
    for poll, scored in polls(settings):
        chain = day.chain(poll)
        if chain is None:
            continue
        r = signals.read(chain, day.bars_before(poll), history, settings)
        past = signals.past_of(chain, r)
        for key in chain.outside:                       # an old figure: no change in OI is read off it
            past.legs.pop(key, None)
        history.append(past)
        if scored:
            out[poll] = r
    return out


# ---------------- the exit ----------------

def play(day, strike, side, start, risk, exit_minute):
    """One option bought at the open of `start` (or the first minute after it with a price), walked to its
    exit. None when it cannot be bought."""
    found = next(((m, day.legs[strike, side][m]) for m in range(start, min(start + ENTRY_TRIES, exit_minute))
                  if m in day.legs.get((strike, side), {})), None)
    if found is None or found[1][0] <= costs.FLOOR:
        return None
    first, entry = found[0], found[1][0]
    out = SimpleNamespace(minute=first, entry=entry, exit=None, exit_minute=None, reason=None, peak=entry,
                          stop=max(costs.FLOOR, entry * (1 - risk["stopPct"] / 100)), steps=[], by_spot=False,
                          best=entry, held=None)
    stop_first, last = out.stop, (first, entry)
    for m in range(first, exit_minute + 1):
        got = day.price_bar(strike, side, m)
        if got is None:
            continue
        (o, h, l, c), by_spot = got
        if m == exit_minute:                            # 15:20: whatever the first price is
            last = (m, o)
            if out.exit is None:
                out.by_spot |= by_spot
            break
        out.best = max(out.best, h)
        if out.held is None and l <= stop_first:        # the same trade with its first stop only
            out.held = min(o, stop_first)
        if out.exit is None:
            out.by_spot |= by_spot
            if l <= out.stop:
                out.exit, out.exit_minute = min(o, out.stop), m
                out.reason = ("trail-stop" if out.stop > entry else "breakeven" if out.stop == entry else "stop")
            elif h > out.peak:
                out.peak = h
                if h >= entry * risk["doubleAt"]:
                    out.stop = max(out.stop, h * (1 - risk["trailPct"] / 100))
                    # One line in the trade's ladder for every multiple of the entry it reached.
                    for multiple in range(len(out.steps) + 2, int(h / entry + 1e-9) + 1):
                        out.steps.append((m, multiple, out.stop))
        last = (m, c)
    if out.exit is None:
        out.exit_minute, out.exit, out.reason = last[0], last[1], "eod-flatten"
    if out.held is None:
        out.held = last[1]
    return out


# ---------------- the run ----------------

class _Sent:
    """The live script's list of alerts already sent, for one day."""

    def __init__(self):
        self.rows = []

    def add(self, r, kind):
        self.rows.append((kind, r.at, r.wall.direction, r.wall.strike))

    def sent_alerts(self, symbol, day, kind):
        return [(at, d, k) for found, at, d, k in self.rows if found == kind]


def _sides(r):
    return "CE" if r.wall.direction == "UP" else "PE"


def orders(readings, params, settings):
    """[(poll, reading, side, kind)] - what the rule would buy, before the one-at-a-time and 2-a-day limits."""
    if params["fixedPoll"]:
        poll = minute_of(params["fixedPoll"])
        r = readings.get(poll)
        return [(poll, r, side, "plain") for side in ("CE", "PE")] if r and r.atm_strike else []
    sent, out = _Sent(), []
    for poll, r in readings.items():
        kind, why = repeats.blocked(r, sent, settings)
        if kind is None or why:
            continue
        sent.add(r, kind)
        if kind == repeats.BLAST or params["minScore"] <= 3:
            out.append((poll, r, _sides(r), kind))
    return out


def _facts(r, kind):
    """What the score saw, kept on the trade."""
    w = r.wall
    keep = {"alert": kind, "poll": f"{r.at:%H:%M}", "score": r.score, "points": dict(r.points),
            "minutesLeft": round(r.minutes_left), "atmIv": r.atm_iv, "ivLow": r.iv_low, "atmGamma": r.atm_gamma,
            "netGexCrore": r.net_gex, "flip": r.flip, "rangeRecent": r.range_recent, "rangeMorning": r.range_morning}
    if w:
        keep.update(wallSide=w.side, wallStrike=w.strike, wallOi=w.oi, wallDistancePct=w.distance_pct,
                    wallOiChangePct=w.oi_change_pct, wallVolumeX=w.volume_x)
    return {k: round(v, 6) if isinstance(v, float) else v for k, v in keep.items()}


def _position(strategy, setup, day, r, side, kind, got, lots):
    qty, entry = day.lot_size * lots, got.entry
    wall = r.wall if kind != "plain" else None
    p = Position(
        symbol=SYMBOL, setup=setup, trading_date=day.day.isoformat(), strategy_id=strategy["id"],
        strategy_version=strategy["version"], option_type=side, expiry=day.day, strike=r.atm_strike, qty=qty,
        entry=entry, entry_at=day.at(got.minute), risk_per_unit=entry * strategy["risk"]["stopPct"] / 100,
        risk_capped=False, stop=got.stop, target=entry * (len(got.steps) + 2), step=len(got.steps) + 1,
        ladder=[{"at": day.at(m), "step": n, "stop": stop, "target": entry * (n + 1), "locked": (stop - entry) * qty}
                for m, n, stop in got.steps],
        context={"pivot": "WALL" if wall else "14:00", "pivotValue": wall.strike if wall else r.spot,
                 "levelStrike": wall.strike if wall else r.atm_strike,
                 "levelKind": "resistance" if side == "CE" else "support", "skew": None, "gapPct": None,
                 "spotAtEntry": r.spot, "emaAtEntry": None, "retracement": None, "tick": costs.TICK,
                 "idea": dict(_facts(r, kind), peakX=round(got.peak / entry, 3), bestX=round(got.best / entry, 3),
                              heldPrice=round(got.held, 2), pricedBySpot=got.by_spot)})
    if lots != 1:
        p.context["lots"] = lots
    return p


def _outcome(day, entry, out, minute):
    """A plain buy, costed like a trade of the run (1 lot, before any Spread box)."""
    return costed(SimpleNamespace(entry=entry, exit_price=out, qty=day.lot_size, context={},
                                  trading_date=day.day.isoformat(), entry_at=day.at(minute)))


def trade_day(day, readings, strategy, setup, settings, notes, ledger=None):
    """The day's trades, in order."""
    params, risk = strategy["params"], strategy["risk"]
    last_poll, exit_minute = minute_of(params["lastEntryPoll"]), minute_of(params["exitAt"])
    done, busy = [], -1
    for poll, r, side, kind in orders(readings, params, settings):
        notes["signals"] += 1
        notes["bySetup"][setup] += 1
        start = poll + params["entryDelayMinutes"]
        why = ("too late to enter" if poll > last_poll else "2 trades taken today" if len(done) >= params["maxTradesPerDay"]
               else "a trade was still open" if kind != "plain" and start <= busy
               else "no ATM price" if not r.atm_strike else None)
        if why:
            notes["rejected"][why] += 1
            continue
        got = play(day, r.atm_strike, side, start, risk, exit_minute)
        if got is None:
            notes["rejected"]["no price in the entry minutes"] += 1
            continue
        p = _position(strategy, setup, day, r, side, kind, got, ledger.lots_now() if ledger is not None else 1)
        # GB1400 holds its call while it buys its put; every other trade starts alone.
        if ledger is not None and not ledger.fits([x for x, _ in done] if kind == "plain" else [], p):
            notes["rejected"]["not enough capital (ledger)"] += 1
            ledger.skip()
            continue
        busy = got.exit_minute
        done.append((p, got))
        if kind != "plain" and ledger is not None:
            _close(p, got, day, ledger)
    for p, got in done:
        if p.exit_price is None:
            _close(p, got, day, ledger)
    return [p for p, _ in done]


def _close(p, got, day, ledger):
    close_position(p, got.exit, day.at(got.exit_minute), got.reason)
    if ledger is not None:
        ledger.close(p)


def plain_buys(day, readings, params, risk):
    """{(poll, side): costed outcome} - the ATM option bought at every scored poll that allows an entry."""
    last_poll, exit_minute, out = minute_of(params["lastEntryPoll"]), minute_of(params["exitAt"]), {}
    for poll, r in readings.items():
        if poll > last_poll or not r.atm_strike:
            continue
        for side in ("CE", "PE"):
            got = play(day, r.atm_strike, side, poll + params["entryDelayMinutes"], risk, exit_minute)
            if got:
                out[poll, side] = _outcome(day, got.entry, got.exit, got.minute)
    return out


def run_range(conn, strategies, start, end, floors, on_progress=None, capital=None, lot_step=None,
              fixed_capital=False):
    """Replays every NIFTY expiry in [start, end]. Returns (positions, notes, ledger, sessions, check lines)."""
    strategy = strategies[0]
    params, risk, setup = strategy["params"], strategy["risk"], strategy["setups"][0]
    settings = scoring_settings(params)
    ledger = Ledger(capital, lot_step, fixed_capital) if capital else None
    notes = {"signals": 0, "incomplete": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
             "bySetup": defaultdict(int)}
    days = db.index_expiry_days(conn, SYMBOL, start, end)
    if not days:
        raise SystemExit(f"no NIFTY expiry days in the archive between {start} and {end}")
    positions, played = [], []
    for i, d in enumerate(days, 1):
        day, why = load_day(conn, d)
        if day is None:
            notes["skipped"][why] += 1
        else:
            wide = db.index_coverage(conn, d, SYMBOL) >= FULL_SERIES
            notes["incomplete"] += not wide
            readings = read_day(day, settings)
            if ledger is not None:
                ledger.start_day(d)
            positions += trade_day(day, readings, strategy, setup, settings, notes, ledger)
            if ledger is not None:
                ledger.end_day()
            played.append(SimpleNamespace(
                date=d.isoformat(), wide=wide, plain=plain_buys(day, readings, params, risk),
                polls={p: (r.score, _sides(r) if r.wall else None, dict(r.points), _trigger_parts(r.wall, settings))
                       for p, r in readings.items()}))
        if on_progress:
            on_progress(i, len(days), d)
    return positions, notes, ledger, len(played), check_lines(strategy, positions, played, notes)


# ---------------- what is written under a run ----------------

def _trigger_parts(w, settings):
    """(spot broke its range, the wall's OI fell enough, its volume was high enough) - the trigger needs all."""
    return (bool(w and w.broke),
            bool(w and w.oi_change_pct is not None and w.oi_change_pct < 0 and w.oi_change_pct <= -settings.unwind_min_pct),
            bool(w and w.volume_x is not None and w.volume_x >= settings.volume_multiple))


def same_minute(played, date, poll, side):
    """The same option bought at the same minute on every OTHER expiry day: the average net result, Rs."""
    return mean([d.plain[poll, side]["net"] for d in played if d.date != date and (poll, side) in d.plain])


def _score_lines(played):
    scored = [x for d in played for x in d.polls.values()]
    best = [max((x[0] for x in d.polls.values()), default=0) for d in played]
    out = ["How often the score got there",
           "  best score of the day     " + ",  ".join(f"{s}/4: {best.count(s)} days" for s in (4, 3, 2, 1, 0) if s in best),
           "  polls with the point      " + ",  ".join(
               f"{name} {sum(1 for x in scored if x[2][key]) / len(scored) * 100:.0f}%"
               for key, name in (("wall", "OI wall"), ("compression", "tight range"), ("coil", "IV coil"),
                                 ("trigger", "trigger"))),
           "  the trigger's three parts " + ",  ".join(
               f"{name} {sum(1 for x in scored if x[3][i]) / len(scored) * 100:.0f}%"
               for i, name in enumerate(("range broken", "wall OI falling", "volume up"))),
           "", "Every poll: the plain ATM buy towards the wall, after costs, by score",
           "  (a check on the score itself - polls 5 minutes apart overlap, so this is not a set of trades)"]
    by_score = defaultdict(list)
    for d in played:
        for poll, (score, side, *_) in d.polls.items():
            if side and (poll, side) in d.plain:
                by_score[score].append(d.plain[poll, side])
    for s in sorted(by_score, reverse=True):
        rows = by_score[s]
        out.append(f"  score {s}  {len(rows):>5} polls  {rs(mean([r['net'] for r in rows])):>10} a lot  "
                   f"{sum(1 for r in rows if r['net'] > 0) / len(rows) * 100:>4.0f}% in profit")
    return out


def check_lines(strategy, positions, played, notes):
    setup, yardstick = strategy["setups"][0], bool(strategy["params"]["fixedPoll"])
    out = [f"CHECK OF {strategy['name']}"]
    if not played:
        return out + ["No expiry day could be replayed: "
                      + ", ".join(f"{k} ({n})" for k, n in notes["skipped"].items())]
    narrow = sum(1 for d in played if not d.wide)
    out.append(f"{len(played)} expiry days, {played[0].date} to {played[-1].date}"
               + (f"; {narrow} of them with ATM+-5 only" if narrow else "")
               + ("".join(f"; {n} skipped: {k}" for k, n in notes["skipped"].items())))
    table = _score_lines(played)
    trades = [(costed(p), p) for p in positions if p.profit is not None]
    if not trades:
        return out + ["No trades: the score never got there.", ""] + table
    lots = [p.context.get("lots", 1) for _, p in trades]
    rows = [r for r, _ in trades]
    for (r, p), n in zip(trades, lots):
        poll = minute_of(p.context["idea"]["poll"])
        plain = same_minute(played, r["date"], poll, p.option_type)
        r["ahead"] = None if plain is None else r["net"] / n - plain
        r["plain"] = plain
    days = sorted({r["date"] for r in rows})
    cut = days[min(len(days) - 1, int(len(days) * FIRST_PART))]
    first, last = [r for r in rows if r["date"] < cut], [r for r in rows if r["date"] >= cut]

    def avg(key, rr=rows):
        return mean([r[key] for r in rr])
    net, t, total = avg("net"), t_stat(by_day(rows, "net")), sum(r["net"] for r in rows)
    out += [f"{len(rows)} trades on {len(days)} days, {sum(1 for r in rows if r['net'] > 0) / len(rows) * 100:.0f}% "
            "ended in profit after costs.", "",
            "The average trade",
            f"  premium paid            {rs(mean([_with_exit(p, None).entry * p.qty for p in positions])).replace('+', ''):>10}",
            f"  before costs            {rs(avg('gross')):>10}   ({pc(avg('pct'))} of the premium)",
            f"  charges                 {rs(-avg('fees')):>10}",
            f"  slippage, 1% a side     {rs(-avg('slip')):>10}",
            f"  LEFT                    {rs(net):>10}   ({pc(avg('netPct'))})",
            f"  with double slippage    {rs(avg('net2')):>10}",
            f"All trades together       {rs(total):>10}   best {rs(max(r['net'] for r in rows))}, "
            f"worst {rs(min(r['net'] for r in rows))}"]
    if not yardstick:
        out += ["", "The same option bought at the same minute on the other expiry days",
                f"  {rs(avg('plain'))} a trade, so the score added {rs(avg('ahead'))} a trade"]
    ideas = [p.context["idea"] for p in positions]
    out += ["", "How far it ran, entry to 15:20 (even after our exit)",
            "  " + ",  ".join(f"{x}x the premium: {sum(1 for i in ideas if i['bestX'] >= x)} of {len(ideas)}" for x in (2, 3, 5, 10)),
            "Exits: " + ", ".join(f"{name} {sum(1 for p in positions if p.exit_reason == key)}" for key, name in (
                ("stop", "first stop"), ("breakeven", "at the entry price"), ("trail-stop", "trailing stop"), ("eod-flatten", "15:20"))
                if any(p.exit_reason == key for p in positions)),
            f"With the first stop only, held to 15:20: "
            f"{rs(mean([costed(_with_exit(p, p.context['idea']['heldPrice']))['net'] for p in positions]))} a trade"]
    by_spot = sum(1 for i in ideas if i["pricedBySpot"])
    if by_spot:
        out.append(f"{by_spot} of them left the stored strikes and were priced against spot for a while.")
    out += ["", "Parts"] + [f"  {name:<24}{len(rr):>5} trades  {rs(avg('net', rr)):>10} a trade after costs"
                            for name, rr in ((f"first 70% (to {cut})", first), ("last 30%", last))]
    out += [""] + table
    if yardstick:
        return out + ["", "This is the yardstick, not an idea: what an expiry-day ATM option earns with no score."]
    marks = [("above zero after costs", net > 0),
             ("ahead of the same buy on other expiries", avg("ahead") is not None and avg("ahead") > 0),
             (f"t above 2 on days (it is {'-' if t is None else f'{t:.2f}'})", t is not None and t > T_NEEDED),
             ("good in both parts", bool(first) and avg("net", first) > 0 and avg("net", last) > 0),
             ("above zero with double slippage", avg("net2") > 0),
             ("above zero without its best trade", total - max(r["net"] for r in rows) > 0)]
    passed = sum(1 for _, ok in marks if ok)
    out += ["", "Marks"] + [f"  {'PASS' if ok else 'FAIL'}  {name}" for name, ok in marks]
    if len(rows) < MIN_TRADES:
        out.append(f"RESULT: too few trades to judge (under {MIN_TRADES}). Read it as a rough idea only.")
    elif passed == len(marks):
        out.append("RESULT: PASSED every mark. This allows the next step; it is not final proof.")
    else:
        out.append(f"RESULT: NOT PASSED ({passed} of {len(marks)} marks).")
    return out


def _with_exit(p, price):
    entry = (p.context.get("spread") or {}).get("entryLast", p.entry)
    return SimpleNamespace(entry=entry, exit_price=price, qty=p.qty, context={}, trading_date=p.trading_date,
                           entry_at=p.entry_at)
