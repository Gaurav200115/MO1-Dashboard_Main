"""The day check (2026-12-09, as Gaurav asked for it): one session, the stocks the desk traded.

    python run.py daycheck --day 2026-12-09

For the day given it reads, from Mongo, what the desk did (`strategy_trades`, its ATR600 shadows
`paper_shadows` - retired 2026-12-12, so days after that have none - real orders `live_orders`),
and then, from the archive:

  1. checks the desk's numbers against the archive's own minute data, trade by trade: the stock's
     price at the signal minute, the 21 EMA (5-min), the 5-min ATR(14), the level, and the option's
     real 1-minute prices at the entry and the exit - and the first minute the archive's option
     low reached the desk's stop and the ATR600 shadow's stop;
  2. replays a rule (ATR600U by default) on **only those stocks**, and keeps every trade;
  3. traces that rule's state minute by minute on each of those stocks, so a stock that did not
     trade says why (never broke, never came back to the EMA, ...).

Everything is saved in Mongo `day_checks` (one document per day, replaced on a re-run) and the
headline is printed. It writes nothing else and changes no run.
"""
import datetime as dt
from collections import defaultdict

from . import charges
from . import db
from .config import IST
from .runner import (SymbolClock, _seed_atr, _seed_closes, _session_plans, replay_session)
from .signals import evaluate_symbol, initial_state
from .strategies import STRATEGIES, leg_of, selection

COLLECTION = "day_checks"
DEFAULT_SETUPS = ["A-ATR600U", "C-ATR600U"]
EMA_PERIOD, EMA_INTERVAL = 21, 5
ATR_PERIOD, ATR_INTERVAL = 14, 5
MAX_EVENTS = 80


def _minute(ms):
    """Epoch ms -> the IST minute it falls in."""
    return dt.datetime.fromtimestamp(ms / 1000, IST).replace(second=0, microsecond=0)


def _hhmm(at):
    return at.strftime("%H:%M") if at else None


def _r(x, n=2):
    return None if x is None else round(float(x), n)


def desk_day(mdb, day):
    """What the desk did that day: its trades, their ATR600 shadows, real orders."""
    d = day.isoformat()
    trades = list(mdb["strategy_trades"].find({"tradingDate": d}).sort("openedAt", 1))
    shadows = {s.get("tradeId"): s for s in mdb["paper_shadows"].find({"tradingDate": d})}
    live = list(mdb["live_orders"].find({"tradingDate": d}))
    return trades, shadows, live


def _series(conn, day, prev, symbol, bars):
    """{minute: (ema, atr)} after each of the day's 1-minute bars - the values the replay reads
    at that minute (the EMA of closed 5-min bars, the ATR of closed 5-min bars)."""
    seeds = _seed_closes(conn, day, prev, [symbol], EMA_PERIOD, EMA_INTERVAL)
    clock = SymbolClock(EMA_PERIOD, EMA_INTERVAL, seeds.get(symbol, []))
    atr = _seed_atr(conn, day, prev, [symbol], ATR_PERIOD, ATR_INTERVAL)[symbol]
    out = {}
    for bar in bars:
        clock.push_minute(bar)
        atr.push_minute(bar)
        out[bar["at"]] = (clock.value, atr.value, clock.last_bar_close)
    return out


def check_trade(conn, day, trade, shadow, spot, series, plan):
    """The desk's recorded numbers against the archive's, for one trade."""
    inst = trade.get("instrument") or {}
    trig = trade.get("trigger") or {}
    buy, sell = trade.get("buy") or {}, trade.get("sell") or {}
    filled = _minute(buy["at"]) if buy.get("at") else None
    # The desk decides on a minute's close and buys at the start of the next minute.
    signal_minute = filled - dt.timedelta(minutes=1) if filled else None
    out = {
        "symbol": trade["symbol"], "setup": trade.get("setup"), "side": trade.get("side"),
        "contract": inst.get("tradingsymbol"), "lotSize": inst.get("lotSize"), "qty": trade.get("qty"),
        "signalMinute": _hhmm(signal_minute), "filledAt": _hhmm(filled),
        "exitAt": _hhmm(_minute(sell["at"])) if sell.get("at") else None,
        "exitReason": sell.get("reason"), "deskProfit": _r(trade.get("profit")),
        "desk": {"spot": _r(trig.get("spot")), "ema": _r(trig.get("ema")),
                 "level": (trig.get("level") or {}).get("pivot"),
                 "levelValue": _r((trig.get("level") or {}).get("value")),
                 "buy": buy.get("price"), "sell": sell.get("price"), "stop": _r(trade.get("stop")),
                 "riskPerUnit": _r(trade.get("riskPerUnit"), 3),
                 "atr": _r(shadow.get("atr"), 3) if shadow else None,
                 "shadowStopPoints": _r(shadow.get("stopPoints"), 3) if shadow else None,
                 "shadowProfit": _r(shadow.get("profit")) if shadow else None,
                 "shadowExit": (shadow.get("exit") or {}).get("price") if shadow else None,
                 "shadowExitReason": (shadow.get("exit") or {}).get("reason") if shadow else None},
    }
    bar = spot.get(signal_minute) if signal_minute else None
    ema, atr, _ = series.get(signal_minute, (None, None, None)) if signal_minute else (None, None, None)
    major = None
    if plan is not None:
        level = plan.major_resistance if trade.get("side") == "LONG" else plan.major_support
        major = {"pivot": level.pivot, "value": _r(level.pivot_value)} if level else None
    out["archive"] = {"spotClose": _r(bar["close"]) if bar else None,
                      "spotHigh": _r(bar["high"]) if bar else None, "spotLow": _r(bar["low"]) if bar else None,
                      "ema": _r(ema), "atr": _r(atr, 3), "majorLevel": major}

    # The option's real minutes, on the desk's own contract.
    opt = {}
    try:
        expiry = dt.date.fromisoformat(inst["expiry"])
        by_strike, _ = db.option_day(conn, day, trade["symbol"], expiry, inst["type"])
        bars = by_strike.get(float(inst["strike"])) or by_strike.get(inst["strike"]) or {}
    except (KeyError, ValueError, TypeError):
        bars = {}
    if bars:
        def ohlc(at):
            b = bars.get(at)
            return None if b is None else {"open": b["open"], "high": b["high"], "low": b["low"],
                                           "close": b["close"], "volume": b["volume"]}
        opt["signalMinute"] = ohlc(signal_minute)
        opt["fillMinute"] = ohlc(filled)
        exit_minute = _minute(sell["at"]) if sell.get("at") else None
        opt["exitMinute"] = ohlc(exit_minute)
        # CE for longs, PE for shorts: the desk always holds the option long, so a stop is a low.
        entry = buy.get("price")
        stops = {"deskStop": trade.get("stop")}
        if shadow and entry is not None and shadow.get("stopPoints") is not None:
            stops["shadowStop"] = entry - shadow["stopPoints"]
        hits = {}
        for name, level in stops.items():
            hit = next((at for at in sorted(bars) if filled and at >= filled and bars[at]["low"] <= level), None)
            hits[name] = {"stop": _r(level), "firstMinute": _hhmm(hit)}
        opt["stopHits"] = hits
        after = [bars[at] for at in sorted(bars) if filled and at >= filled]
        if after:
            hi = max(after, key=lambda b: b["high"])
            opt["highAfterEntry"] = {"price": hi["high"], "at": _hhmm(hi["at"])}
        opt["minutes"] = len(bars)
    out["archiveOption"] = opt or None
    return out


def trace(conn, day, prev, strategies, plans, symbols, bars, cutoff):
    """The rule's state on each stock, minute by minute: every change of phase or note."""
    period = strategies[0]["params"]["emaPeriod"]
    interval = strategies[0]["params"]["emaIntervalMinutes"]
    seeds = _seed_closes(conn, day, prev, symbols, period, interval)
    out = {}
    for symbol in symbols:
        events = []
        clock = SymbolClock(period, interval, seeds.get(symbol, []))
        states = {st["id"]: initial_state(plans[st["id"]][symbol]) for st in strategies
                  if symbol in plans[st["id"]]}
        last = {}
        for bar in bars.get(symbol, []):
            clock.push_minute(bar)
            minute = bar["at"]
            for st in strategies:
                if st["id"] not in states:
                    continue
                state = states[st["id"]]
                legs = {leg_of(st, s) for s in st["setups"]}
                signal = evaluate_symbol(plans[st["id"]][symbol], state, st["params"], bar["close"],
                                         clock.value, clock.last_bar_close, minute, minute.time() < cutoff, legs,
                                         low=bar.get("low"), high=bar.get("high"))
                leg = "A" if "A" in legs else "C"
                now = (state.phase_a, state.rb_went_below, state.note) if leg == "A" else \
                      (state.phase_c, state.rc_went_above, state.note)
                if signal is not None or now != last.get(leg):
                    if len(events) < MAX_EVENTS:
                        events.append({"at": _hhmm(minute), "leg": leg, "phase": now[0],
                                       "wentBack": now[1], "note": now[2], "close": bar["close"],
                                       "ema": _r(clock.value),
                                       **({"signal": signal.retracement.get("path")} if signal else {})})
                    last[leg] = now
        plan = next((plans[st["id"]][symbol] for st in strategies if symbol in plans[st["id"]]), None)
        out[symbol] = {
            "resistance": ({"pivot": plan.major_resistance.pivot, "value": _r(plan.major_resistance.pivot_value)}
                           if plan and plan.major_resistance else None),
            "support": ({"pivot": plan.major_support.pivot, "value": _r(plan.major_support.pivot_value)}
                        if plan and plan.major_support else None),
            "prevClose": _r(plan.close) if plan else None,
            "events": events,
        }
    return out


def _trade_row(p):
    stop = p.context.get("atrStop") or {}
    retr = p.context.get("retracement") or {}
    cost = charges.of_position(p)
    return {
        "symbol": p.symbol, "setup": p.setup, "path": retr.get("path"),
        "pivot": p.context.get("pivot"), "levelValue": _r(p.context.get("pivotValue")),
        "strike": p.strike, "optionType": p.option_type, "qty": p.qty,
        "entryAt": _hhmm(p.entry_at), "entry": _r(p.entry), "spot": _r(p.context.get("spotAtEntry")),
        "ema": _r(p.context.get("emaAtEntry")),
        "atr": _r(stop.get("atr"), 3), "slPoints": _r(stop.get("points"), 3), "slRupees": _r(stop.get("rupees")),
        "capped": stop.get("capped"), "atrPoints": _r(stop.get("atrPoints"), 3), "stop": _r(stop.get("stop")),
        "exitAt": _hhmm(p.exit_at), "exit": _r(p.exit_price), "exitReason": p.exit_reason,
        "profit": _r(p.profit), "charges": _r(cost), "net": _r(p.profit - cost),
    }


def run(conn, mdb, day, setups=None, symbols=None, floors=None):
    setups = setups or DEFAULT_SETUPS
    trades, shadows, live = desk_day(mdb, day)
    symbols = sorted(symbols or {t["symbol"] for t in trades})
    doc = {"_id": day.isoformat(), "day": day.isoformat(), "setups": setups, "symbols": symbols,
           "createdAt": dt.datetime.now(dt.timezone.utc),
           "desk": {"trades": len(trades), "liveOrders": len(live),
                    "net": _r(sum(t.get("profit") or 0 for t in trades)),
                    "shadowNet": _r(sum((s.get("profit") or 0) for s in shadows.values()))}}
    prev = db.previous_trading_day(conn, day)
    bars = db.spot_bars(conn, day, symbols) if symbols else {}
    doc["archive"] = {"previousSession": prev.isoformat() if prev else None,
                      "spotMinutes": {s: len(bars.get(s, [])) for s in symbols}}
    if not symbols or prev is None or not any(bars.values()):
        doc["status"] = "no archive data for the day yet" if symbols else "the desk traded nothing that day"
        mdb[COLLECTION].replace_one({"_id": doc["_id"]}, doc, upsert=True)
        return doc

    strategy_ids, chosen = selection(setups)
    strategies = [STRATEGIES[s] for s in strategy_ids]
    plans = _session_plans(conn, day, prev, strategies, symbols)

    # 1. the desk's numbers against the archive's
    checks = []
    for t in trades:
        sym = t["symbol"]
        spot = {b["at"]: b for b in bars.get(sym, [])}
        series = _series(conn, day, prev, sym, bars.get(sym, []))
        plan = next((plans[sid].get(sym) for sid in strategy_ids if plans[sid].get(sym)), None)
        checks.append(check_trade(conn, day, t, shadows.get(t["_id"]), spot, series, plan))
    doc["deskChecks"] = checks

    # 2. the rule on only those stocks
    positions, notes = replay_session(conn, day, strategies, floors, setups=chosen, only_symbols=symbols)
    rows = [_trade_row(p) for p in sorted(positions, key=lambda p: p.entry_at)]
    doc["rule"] = {"trades": rows, "gross": _r(sum(r["profit"] for r in rows)),
                   "charges": _r(sum(r["charges"] for r in rows)), "net": _r(sum(r["net"] for r in rows)),
                   "signals": notes["signals"], "rejected": dict(notes["rejected"]),
                   "skipped": dict(notes["skipped"])}

    # 3. why each stock did or did not trade
    cutoff = dt.time(*(int(x) for x in strategies[0]["params"]["entryCutoffIst"].split(":")))
    doc["trace"] = trace(conn, day, prev, strategies, plans, [s for s in symbols if bars.get(s)], bars, cutoff)
    doc["status"] = "done"
    mdb[COLLECTION].replace_one({"_id": doc["_id"]}, doc, upsert=True)
    return doc


def summary_lines(doc):
    """The headline the command prints."""
    out = [f"{doc['day']}: desk {doc['desk']['trades']} trades, net {doc['desk']['net']} "
           f"(ATR600 shadow {doc['desk']['shadowNet']}), live orders {doc['desk']['liveOrders']}",
           f"stocks: {', '.join(doc['symbols']) or '-'}", f"status: {doc.get('status')}"]
    if doc.get("status") != "done":
        return out
    out.append("\ndesk vs archive (signal minute):")
    for c in doc["deskChecks"]:
        d, a = c["desk"], c["archive"]
        o = (c.get("archiveOption") or {}).get("fillMinute") or {}
        out.append(f"  {c['symbol']:<11} {c['signalMinute']} spot {d['spot']} / {a['spotClose']}  ema {d['ema']} / "
                   f"{a['ema']}  atr {d['atr']} / {a['atr']}  buy {d['buy']} / option {o.get('open')}-{o.get('close')}")
    rule = doc["rule"]
    out.append(f"\n{', '.join(doc['setups'])} on these stocks: {len(rule['trades'])} trades, gross {rule['gross']}, "
               f"charges {rule['charges']}, net {rule['net']}")
    for r in rule["trades"]:
        out.append(f"  {r['symbol']:<11} {r['setup']:<10} {r['path'] or '':<9} {r['entryAt']} @ {r['entry']} "
                   f"SL {r['slPoints']} ({'capped' if r['capped'] else 'ATR'}) -> {r['exitAt']} @ {r['exit']} "
                   f"{r['exitReason']}  {r['net']}")
    if rule["rejected"]:
        out.append(f"  refused: {rule['rejected']}")
    return out
