"""Backtest command line. Run from app/scripts/backtest (or /opt/backtest on the VPS).

    py -3.12 run.py check                         the mirror, and both databases
    py -3.12 run.py coverage                      what the archive actually holds
    py -3.12 run.py levels   --day 2026-10-15     the overnight levels for one session
    py -3.12 run.py session  --day 2026-10-15     replay one session, print the trades
    py -3.12 run.py now      --from A --to B      replay a range here and now
    py -3.12 run.py queue    --from A --to B      hand it to the worker
    py -3.12 run.py recharge                      re-price every stored run's charges
                                                  at today's rates (Kotak Neo)

Every command that replays takes --setups, defaulting to all of them:

    --setups A        the long break-and-retrace, on its own
    --setups B        the long support-hold-and-cross, on its own
    --setups C        the short, on its own
    --setups A B C    all three, sharing the desk's three-position cap
    --setups ORB      the NIFTY 15-minute opening range - backtest only, never
                      live, and always in a run of its own
    --setups A-ADR B-ADR C-ADR
                      the same three legs with the retrace measured in each
                      stock's 14-session average daily range instead of a fixed
                      percent - backtest only, and never mixed with A, B or C
    --setups A-PB B-PB C-PB
                      A and C stopped at the pullback low, R 550-800 - backtest only
    --setups A-DL B-DL C-DL
                      the live ADR rule plus a 1,700 daily loss limit on the day's
                      net closed P&L - backtest only
    --setups A-SK B-SK C-SK
                      the live ADR rule, the major level picked with 5x skew for
                      R1/R3/S1/S3 and any skew for R2/S2/P - backtest only
    --setups A-NIFTY B-NIFTY C-NIFTY
                      the live A, B and C on NIFTY's weekly options: NIFTY's own
                      pivots + weekly-chain OI, R 650, each setup at most once
                      a day, max 3 open - backtest only
    --setups A-ATR B-ATR C-ATR
                      the -SK legs with the SL at the stock's 5-min ATR(14) / 3
                      in premium points, ladder in each trade's own R
    --setups A-ATR600 B-ATR600 C-ATR600
                      the same ATR SL, ladder in fixed Rs 600 steps - both
                      backtest only
    --setups A-2X B-2X C-2X
                      -ATR600 with A allowed twice a stock (fresh setup after
                      the first A closes) - backtest only
    --setups A-OEMA B-OEMA C-OEMA
                      -ATR600 with A entering only when the option is above its
                      own 1-min 21 EMA - backtest only
    --setups A-ATR2 B-ATR2 C-ATR2  /  A-ATR1 B-ATR1 C-ATR1
                      -ATR600 with A's SL at ATR/2 (or ATR/1), no move to cost
                      for A and no A from 12:00 - backtest only
    --setups A-F B-F C-F  /  A-FA B-FA C-FA
                      ATR600 with fewer entries: -F = A no cost move + till
                      12:00, C skipped under 0.2% stock ATR; -FA = all of it on
                      every setup - backtest only
    --setups A-NATR2 B-NATR2 C-NATR2  /  A-NATR1 B-NATR1 C-NATR1
    --setups B-NLVL2  /  B-NLVL1
                      NIFTY weekly on the ATR600 exit, SL = NIFTY 5-min ATR/2 (or
                      /1), re-arm, 2 entries a day, none on expiry day; -NLVL =
                      B only, at R1/S1/S2 - backtest only
    --setups OIS5-A1 (one of OI<S|B><5|10>-A<1|2|3>, each alone)
                      NIFTY OI reversal at pivot + OI levels: single/both sides,
                      OI 5%/10% in 15 min, SL NIFTY ATR/1,/2,/3 - backtest only
    --setups PVC-A1  /  PVC-A2 (each alone)
                      NIFTY pivot continuation with OI: break of a pivot with
                      call OI since the open, pullback to the 5-min 21 EMA, SL
                      NIFTY ATR/1 or /2, trail +15 -> +10 - backtest only
    --setups ORB15-40 / ORB30 / ORB45-40 (each alone)
                      NIFTY 15 / 30 / 45-min opening range from 09:15, lines at
                      range high/low +- 40%, 1-min close beyond -> ATM call/put,
                      stop the other side of the range, 1 a day - backtest only
    --setups ORB15-40S / -40BE / -40TR, ORB30S / ORB30BE / ORB30TR (each alone)
                      the same, shorts only (the first break decides); BE = stop
                      to the entry at +1R; TR = then 1R behind NIFTY's best
    --setups A-BB5 B-BB5 C-BB5  /  A-BB15 B-BB15 C-BB15
                      -ATR600 + Bollinger middle band (21 EMA on 5 / 15-min):
                      long above it, short below it; on the wrong side wait up to
                      60 min for a 1-min cross - backtest only
    --setups A-ATRF B-ATRF C-ATRF
                      -ATR600 exactly, but the SL is the stock's full 5-min ATR
                      (not ATR/3) for A, B and C - backtest only
    --setups A-RB
                      setup A re-break on the ATR600 exit: under the level after
                      the retrace -> 1-min close back over it; stayed over it ->
                      touch the 21 EMA, then a 5-min close over it - backtest only
    --setups C-RB     the mirror for C (1-min close back under the support / 5-min
                      close under the EMA); runs with A-RB or alone - backtest only
    --setups A-ATR600U C-ATR600U
                      ATR600U: back past the level -> retrace within 0.15% of the
                      21 EMA, then a 1-min close back over it; never back -> a
                      1-min close at the EMA. SL 5-min ATR capped Rs 1,000 a lot,
                      ATR600 exit - backtest only
    --setups A-RBF C-RBF
                      A-RB / C-RB entries with ATRF's risk (SL = full 5-min ATR)
                      and +Rs 35,000 a month on a capital run - backtest only
    --setups A-EQ B-EQ C-EQ
                      ATR600 on the stock itself, intraday 5x: risk Rs 650, SL
                      5-min ATR (>= 0.3%), sized within free margin (use
                      --capital 20000) - backtest only

    daycheck --day D  the stocks the desk traded on D: desk numbers vs the archive, and
                      ATR600U (or --setups) replayed on just those - saved in Mongo
                      day_checks

    candles --day D   the stocks the desk traded on D: their whole 1-minute day (OHLC,
                      volume, 21 EMA, ATR) and each trade's option minutes - saved in
                      Mongo trade_candles, read-only on the archive

`levels` and `session` print and store nothing. `now`, `queue`, `daycheck` and `candles` write to
Mongo.
"""
import argparse
import datetime as dt
import sys

from backtest import db as archive
from backtest.config import S
from backtest.levels import chain_window, plan_for_stock
from backtest.ledger import LOT_STEP_RUPEES
from backtest.runner import data_revision, fingerprint, replay_session, run_range
from backtest.strategies import (ALL_SETUPS, SETUPS, STRATEGIES, check_against_registry,
                                 describe, selection)

# Every leg the desk runs, by default. Narrow it with --setups to find out which
# leg is carrying the result. Backtest-only rules (ORB, the ADR legs) are only
# ever asked for.
DEFAULT_SETUPS = [s for s, meta in SETUPS.items()
                  if not STRATEGIES[meta["strategy"]].get("backtestOnly")]


def _results():
    """Imported on use, not at the top.

    `check`, `coverage`, `levels` and `session` touch nothing but PostgreSQL, and
    there is no reason they should refuse to run on a machine that has no Mongo
    driver installed. Only the commands that store a run need it.
    """
    from backtest import results
    return results


def _date(text):
    return dt.date.fromisoformat(text)


def _money(value):
    return f"{'-' if value < 0 else '+'}Rs {abs(round(value)):,}"


# ---------------- check ----------------

def cmd_check(args):
    drift = check_against_registry()
    if drift:
        print("the strategy mirror has DRIFTED from registry.ts:")
        for line in drift:
            print("  " + line)
    else:
        print("strategy mirror matches registry.ts")

    try:
        with archive.connect() as conn:
            row = conn.execute("SELECT count(*) FROM trading_calendar WHERE trading_day").fetchone()
        print(f"PostgreSQL ok - {row[0]:,} trading days in the calendar")
    except Exception as exc:
        print(f"PostgreSQL FAILED - {type(exc).__name__}")
        return 1

    try:
        results = _results()
        mongo = results.client()
        db = results.database(mongo)
        print(f"MongoDB ok - {db[results.RUNS].count_documents({}):,} runs stored")
    except Exception as exc:
        print(f"MongoDB FAILED - {type(exc).__name__}")
        return 1
    return 1 if drift else 0


# ---------------- coverage ----------------

def cmd_coverage(args):
    """What the archive holds. This is what decides which ranges are worth offering."""
    with archive.connect() as conn:
        print("OPTIONS (option_1min) - the binding constraint\n")
        row = conn.execute(
            "SELECT count(DISTINCT symbol), min(ts)::date, max(ts)::date, count(*) "
            "FROM option_1min WHERE symbol <> ALL(%s)", (archive.INDEX_SYMBOLS,)).fetchone()
        if not row or not row[0]:
            print("  EMPTY - no option minute data at all. Nothing is backtestable yet.")
        else:
            stocks, first, last, rows = row
            print(f"  {stocks} stocks, {first} to {last}, {rows:,} rows")

        print("\n  complete stock-days by month (all 14 series downloaded):")
        for month, days, symbols in conn.execute(
                "SELECT date_trunc('month', d)::date AS m, count(*) AS stock_days, "
                "       count(DISTINCT symbol) AS symbols FROM ("
                "  SELECT symbol, d FROM done WHERE dataset = 'options_1min' "
                "  GROUP BY symbol, d HAVING count(*) >= %s) x "
                "GROUP BY m ORDER BY m", (archive.OPTION_SERIES_PER_DAY,)):
            print(f"    {month:%Y-%m}   {days:>6,} stock-days   {symbols:>3} stocks")

        print("\nNIFTY OPTIONS (index_options_1min) - for the opening-range rule\n")
        row = conn.execute(
            "SELECT min(d), max(d), count(*) FROM ("
            "  SELECT d FROM done WHERE dataset = %s AND series LIKE %s GROUP BY d HAVING count(*) >= %s) x",
            (archive.INDEX_DATASET, archive.INDEX_TRADED_SERIES, archive.INDEX_SERIES_PER_DAY)).fetchone()
        if not row or not row[2]:
            print("  none yet - add index_options_1min to the downloader's DATASETS")
        else:
            print(f"  {row[2]} complete days, {row[0]} to {row[1]}")

        print("\nSPOT (spot_1min)\n")
        row = conn.execute(
            "SELECT count(DISTINCT symbol), min(ts)::date, max(ts)::date FROM spot_1min").fetchone()
        if row and row[0]:
            print(f"  {row[0]} symbols, {row[1]} to {row[2]}")

        print("\nNSE FILES\n")
        for table in ("cm_bhavcopy", "fo_bhavcopy"):
            row = conn.execute(
                f"SELECT min(trade_date), max(trade_date), count(*) FROM {table}").fetchone()
            if row and row[2]:
                print(f"  {table:<14} {row[0]} to {row[1]}, {row[2]:,} rows")

        print("\nMONTHLY OPTION UNIVERSE (liquidity_rank)\n")
        for month, n in conn.execute(
                "SELECT month, count(*) FROM liquidity_rank WHERE selected "
                "GROUP BY month ORDER BY month"):
            print(f"  {month:%Y-%m}   {n} stocks")

        print("\nOUTSTANDING GAPS\n")
        rows = list(conn.execute(
            "SELECT dataset, count(*), max(attempts) FROM gaps GROUP BY dataset ORDER BY 2 DESC"))
        if not rows:
            print("  none")
        for dataset, n, attempts in rows:
            print(f"  {dataset:<16} {n:>6,} pieces   up to {attempts} attempts")
    return 0


# ---------------- levels ----------------

def cmd_levels(args):
    strategy = STRATEGIES[args.strategy]
    with archive.connect() as conn:
        day = args.day
        prev = archive.previous_trading_day(conn, day)
        if prev is None:
            print(f"no trading day before {day}")
            return 1
        universe = [args.symbol] if args.symbol else archive.option_universe(conn, day)
        meta = archive.lot_sizes(conn, universe)
        factors = archive.adjust_factors(conn, universe, prev, day)
        ohlc = archive.session_ohlc(conn, prev, universe)

        print(f"levels for {day}, built from {prev}\n")
        header = f"{'symbol':<14}{'close':>10}{'major resistance':>28}{'major support':>28}"
        print(header)
        print("-" * len(header))

        found = 0
        for symbol in sorted(ohlc):
            info = meta.get(symbol)
            if not info or not info.get("lot_size"):
                continue
            factor = factors.get(symbol, 1.0)
            high, low, close = (v * factor for v in ohlc[symbol])
            expiry = archive.levels_expiry(conn, prev, symbol)
            if expiry is None:
                continue
            chain = chain_window(archive.option_chain(conn, prev, symbol, expiry), close)
            plan = plan_for_stock(symbol, (high, low, close), chain,
                                  info["lot_size"], info.get("strike_step"),
                                  strategy["params"])
            if plan is None:
                continue
            found += 1

            def show(level):
                if level is None:
                    return "-"
                skew = level.skew()
                return (f"{level.pivot} {level.pivot_value:.2f} @{level.strike:g} "
                        f"{'inf' if skew == float('inf') else f'{skew:.1f}'}x")

            print(f"{symbol:<14}{close:>10.2f}{show(plan.major_resistance):>28}"
                  f"{show(plan.major_support):>28}")
            if args.verbose:
                for level in plan.marked:
                    print(f"{'':<14}  {level.pivot:<3} {level.pivot_value:>9.2f} "
                          f"strike {level.strike:<9g} gap {level.gap_pct:.3f}%  "
                          f"{level.kind}")
        print(f"\n{found} stocks have a tradeable plan")
    return 0


# ---------------- one session ----------------

def cmd_session(args):
    strategy_ids, chosen = selection(args.setups)
    strategies = [STRATEGIES[s] for s in strategy_ids]
    with archive.connect() as conn:
        positions, notes = replay_session(conn, args.day, strategies, S.GATE_FLOORS,
                                          setups=chosen)

    print(f"{args.day}: setups {describe(args.setups)} - {notes['symbols']} stocks watched, "
          f"{notes['signals']} signals, {len(positions)} trades\n")
    if notes["bySetup"]:
        print("signals by setup: " +
              ", ".join(f"{k} x{v}" for k, v in sorted(notes["bySetup"].items())))
    if notes["rejected"]:
        print("refused: " + ", ".join(f"{k} x{v}" for k, v in sorted(notes["rejected"].items())))
    if notes["skipped"]:
        print("skipped: " + ", ".join(f"{k} x{v}" for k, v in sorted(notes["skipped"].items())))
    if not positions:
        return 0

    header = (f"{'symbol':<12}{'setup':<6}{'pivot':<6}{'strike':>9}{'in':>7}{'entry':>9}"
              f"{'out':>7}{'exit':>9}  {'reason':<13}{'gate':<8}{'profit':>10}")
    print("\n" + header)
    print("-" * len(header))
    for p in sorted(positions, key=lambda x: x.entry_at):
        entered = p.entry_at.strftime("%H:%M")
        left = p.exit_at.strftime("%H:%M") if p.exit_at else "-"
        print(f"{p.symbol:<12}{p.setup:<6}{p.context['pivot']:<6}{p.strike:>9g}"
              f"{entered:>7}{p.entry:>9.2f}{left:>7}{p.exit_price:>9.2f}  "
              f"{p.exit_reason:<13}{p.gate:<8}{_money(p.profit):>10}")
    net = sum(p.profit for p in positions)
    print(f"\nnet {_money(net)}")
    return 0


# ---------------- the day check ----------------

def cmd_daycheck(args):
    """The stocks the desk traded on --day: its numbers against the archive, and a rule (ATR600U by
    default) replayed on just those stocks. Saved in Mongo `day_checks` (daycheck.py)."""
    from backtest import daycheck
    results = _results()
    mongo = results.client()
    try:
        with archive.connect() as conn:
            doc = daycheck.run(conn, results.database(mongo), args.day, args.setups, args.symbols,
                               S.GATE_FLOORS)
    finally:
        mongo.close()
    print("\n".join(daycheck.summary_lines(doc)))
    print("\nsaved in Mongo day_checks, id " + doc["_id"])
    return 0


# ---------------- the trend-day study ----------------

def cmd_trendstudy(args):
    """Desk paper trades stopped out on a day that kept going our way, and what they had in common
    at entry (trend_study.py). Writes LOGS/trend-study-<from>_<to>/ and, unless --no-mongo, Mongo
    `trend_study`."""
    from backtest import trend_study
    results = _results()
    end = args.end or dt.date.today()
    mongo = results.client()
    try:
        mdb = results.database(mongo)
        with archive.connect() as conn:
            rows, skipped, total = trend_study.run(conn, mdb, args.start, end)
        text = trend_study.report(rows, skipped, total, args.start, end)
        folder = trend_study.save(rows, text, args.start, end, None if args.no_mongo else mdb)
    finally:
        mongo.close()
    print(text)
    print(f"\nsaved: {folder}/trades.csv and report.txt"
          + ("" if args.no_mongo else f"; Mongo trend_study id {args.start}_{end}"))
    return 0


def cmd_candles(args):
    """The stocks the desk traded on --day: their whole 1-minute day and each trade's option
    minutes, from the archive. Saved in Mongo `trade_candles` (candles.py)."""
    from backtest import candles
    results = _results()
    mongo = results.client()
    try:
        with archive.connect() as conn:
            doc = candles.run(conn, results.database(mongo), args.day, args.symbols)
    finally:
        mongo.close()
    print("\n".join(candles.summary_lines(doc)))
    print("\nsaved in Mongo trade_candles, id " + doc["_id"])
    return 0


# ---------------- a range ----------------

def _lot_step(args):
    """Rs 35,000 a lot when --grow-lots is given (with --capital), else None."""
    return LOT_STEP_RUPEES if args.capital and args.grow_lots else None


def _prepare(conn, args):
    revision = data_revision(conn, args.start, args.end, args.setups)
    run_id, payload = fingerprint(args.setups, args.start, args.end,
                                  S.GATE_FLOORS, revision, args.capital, _lot_step(args),
                                  args.spread_ticks, args.fixed_capital)
    return run_id, payload


def cmd_queue(args):
    with archive.connect() as conn:
        run_id, payload = _prepare(conn, args)
    results = _results()
    mongo = results.client()
    db = results.database(mongo)
    results.ensure_indexes(db)

    existing = results.find_run(db, run_id)
    if existing and existing.get("status") == "done":
        print(f"already run: {run_id}\n  {existing['trades']} trades, "
              f"net {_money(existing['summary']['net'])}")
        return 0
    if existing and existing.get("status") in ("queued", "running"):
        print(f"already {existing['status']}: {run_id}")
        return 0

    results.queue_run(db, run_id, payload, args.setups, args.start, args.end)
    print(f"queued {run_id} - {args.start} to {args.end}")
    return 0


def cmd_now(args):
    with archive.connect() as conn:
        run_id, payload = _prepare(conn, args)
        results = _results()
        mongo = results.client()
        db = results.database(mongo)
        results.ensure_indexes(db)

        existing = results.find_run(db, run_id)
        if existing and existing.get("status") == "done" and not args.force:
            print(f"already run: {run_id}\n  {existing['trades']} trades, "
                  f"net {_money(existing['summary']['net'])}\n"
                  f"  pass --force to replay it anyway")
            return 0

        results.queue_run(db, run_id, payload, args.setups, args.start, args.end)
        results.record_conditions(db, run_id, payload)
        if results.claim_run(db, run_id, force=args.force) is None:
            print(f"{run_id} is already running elsewhere - not starting a second copy")
            return 1

        def progress(done, total, day):
            print(f"  {done}/{total}  {day}", end="\r", flush=True)
            results.set_progress(db, run_id, done, total, day)

        positions, report = run_range(conn, args.setups, args.start, args.end,
                                      S.GATE_FLOORS, on_progress=progress, capital=args.capital,
                                      lot_step=_lot_step(args), spread_ticks=args.spread_ticks,
                                      fixed_capital=args.fixed_capital)
        results.save_results(db, run_id, positions, report)

    print(" " * 40, end="\r")
    s = report["summary"]
    print(f"\nrun {run_id}")
    print(f"  {report['sessions']} sessions, {report['signals']} signals, {s['trades']} trades")
    win_rate = "-" if s["winRate"] is None else f"{s['winRate'] * 100:.0f}%"
    profit_factor = "-" if s["profitFactor"] is None else f"{s['profitFactor']:.2f}"
    print(f"  net {_money(s['net'])}   win rate {win_rate}   "
          f"PF {profit_factor}   max DD {_money(s['maxDrawdown'])}")
    if len(report["bySetup"]) > 1:
        print("\n  by setup:")
        for setup, st in report["bySetup"].items():
            pf = "-" if st["profitFactor"] is None else format(st["profitFactor"], ".2f")
            print(f"    {setup} {SETUPS[setup]['side']:<6} {st['signals']:>4} signals  "
                  f"{st['trades']:>4} trades  net {_money(st['net']):>13}  PF {pf}")
    ex = report["summaryExApprox"]
    print(f"  excluding approx-gated trades: {ex['trades']} trades, net {_money(ex['net'])}")
    print(f"  gate: {report['gateCounts']}")
    if report["rejected"]:
        print(f"  refused: {report['rejected']}")
    if report["skipped"]:
        print(f"  skipped: {report['skipped']}")
    if report.get("ledger"):
        lg = report["ledger"]
        print(f"  ledger: Rs {lg['capital']:,.0f} -> Rs {lg['final']:,.0f}  (low Rs {lg['low']:,.0f}, "
              f"peak Rs {lg['peak']:,.0f}, deepest fall {_money(lg['maxDrawdown'])} / {lg['maxDrawdownPct']:.1f}%, "
              f"{lg['skipped']} trades skipped for capital)")
        if lg.get("accountMultiple"):
            print(f"  2x account rule: trades used at most 1/{lg['accountMultiple']} of the account "
                  f"(Rs {lg['capital'] / lg['accountMultiple']:,.0f} at the start), the rest was the M2M reserve")
        if lg.get("monthlyTopUpRupees"):
            print(f"  top-up: Rs {lg['monthlyTopUpRupees']:,.0f} a month, paid in Rs {lg['paidIn']:,.0f} in all, "
                  f"profit on it {_money(lg['profit'])}")
        if lg.get("lotStepRupees"):
            print(f"  lots: 1 per Rs {lg['lotStepRupees'] * (lg.get('accountMultiple') or 1):,.0f} in the account, "
                  f"ended at {lg['lots']}")
    if report["incompleteStockDays"]:
        print(f"  stock-days with incomplete option data: {report['incompleteStockDays']}")
    return 0


def cmd_recharge(args):
    """Every finished run, re-priced at charges.RATES - for when the rates change."""
    from backtest import charges
    from backtest.runner import summarise
    results = _results()
    mongo = results.client()
    db = results.database(mongo)
    runs = list(db[results.RUNS].find({"status": "done"}, {"setups": 1, "bySetup": 1, "from": 1, "to": 1}))
    print(f"re-pricing {len(runs)} runs at {charges.BROKER} rates")
    for run in runs:
        s = results.recharge_run(db, run, summarise)
        print(f"  {run['_id']}  {run.get('from')} .. {run.get('to')}  {','.join(run.get('setups') or [])}: "
              f"{s['trades']} trades, charges {_money(-s['charges'])}, "
              f"after charges {_money(s['netAfterCharges'])}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("check").set_defaults(fn=cmd_check)
    sub.add_parser("coverage").set_defaults(fn=cmd_coverage)
    sub.add_parser("recharge").set_defaults(fn=cmd_recharge)

    p = sub.add_parser("levels")
    p.add_argument("--day", type=_date, required=True)
    p.add_argument("--symbol")
    p.add_argument("--strategy", default="breakout-retrace-21ema")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(fn=cmd_levels)

    p = sub.add_parser("session")
    p.add_argument("--day", type=_date, required=True)
    p.add_argument("--setups", nargs="+", default=DEFAULT_SETUPS, choices=ALL_SETUPS)
    p.set_defaults(fn=cmd_session)

    p = sub.add_parser("daycheck")
    p.add_argument("--day", type=_date, required=True)
    p.add_argument("--setups", nargs="+", default=["A-ATR600U", "C-ATR600U"], choices=ALL_SETUPS)
    p.add_argument("--symbols", nargs="+", default=None,
                   help="default: the stocks the desk traded that day")
    p.set_defaults(fn=cmd_daycheck)

    p = sub.add_parser("candles")
    p.add_argument("--day", type=_date, required=True)
    p.add_argument("--symbols", nargs="+", default=None,
                   help="default: the stocks the desk traded that day")
    p.set_defaults(fn=cmd_candles)

    p = sub.add_parser("trendstudy")
    p.add_argument("--from", dest="start", type=_date, required=True)
    p.add_argument("--to", dest="end", type=_date, default=None, help="default: today")
    p.add_argument("--no-mongo", action="store_true", help="files only, nothing written to Mongo")
    p.set_defaults(fn=cmd_trendstudy)

    for name, fn in (("queue", cmd_queue), ("now", cmd_now)):
        p = sub.add_parser(name)
        p.add_argument("--from", dest="start", type=_date, required=True)
        p.add_argument("--to", dest="end", type=_date, required=True)
        p.add_argument("--setups", nargs="+", default=DEFAULT_SETUPS, choices=ALL_SETUPS)
        p.add_argument("--capital", type=float, default=None,
                       help="start a capital ledger with this many rupees in the account (e.g. 40000): "
                            "trades may use only half of it (2x account rule, the rest is the M2M reserve) - "
                            "a trade is taken only if its premium fits in that half less what is open")
        p.add_argument("--spread-ticks", type=int, default=0, choices=(0, 1, 2),
                       help="realistic costs: pay this many ticks (0.05) over the last price on entry and "
                            "get as many under it on exit, plus the desk's step-cost gate on every option rule")
        p.add_argument("--fixed-capital", action="store_true",
                       help="with --capital: profits are not traded with - trades may use half the "
                            "starting capital at most")
        p.add_argument("--grow-lots", action="store_true",
                       help="with --capital: 1 lot per Rs 35,000 of the usable half - Rs 70,000 in the "
                            "account (140,000 = 2 lots ...), never coming down")
        if name == "now":
            p.add_argument("--force", action="store_true")
        p.set_defaults(fn=fn)

    args = parser.parse_args()
    if getattr(args, "start", None) and args.end is None:          # trendstudy: to today
        args.end = dt.date.today()
    if getattr(args, "start", None) and args.start > args.end:
        parser.error("--from is after --to")
    if getattr(args, "start", None) and (args.end - args.start).days > S.MAX_RANGE_DAYS:
        parser.error(f"range longer than {S.MAX_RANGE_DAYS} days")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
