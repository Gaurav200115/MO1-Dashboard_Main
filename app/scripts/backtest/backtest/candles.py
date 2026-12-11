"""Trade candles (2026-12-11, as Gaurav asked): the whole 1-minute day of every stock the desk traded.

    python run.py candles --day 2026-12-10

For the day given it reads the desk's trades from Mongo (`strategy_trades`) and, from the archive:

  - each traded stock's 1-minute candles for the whole session - open, high, low, close, volume -
    with the 21 EMA (5-min) and the 5-min ATR(14) as they stood at each minute (the values the
    desk's rule reads: both from closed 5-minute bars, seeded from the previous sessions);
  - each trade's own option contract, minute by minute - open, high, low, close, volume.

So a trade can be read candle by candle against its notes: the colour and wick of the entry candle,
the range it sat in, volume at the break, where the stop was hit. Saved in Mongo `trade_candles`
(one document per day, replaced on a re-run). It reads the archive only and changes nothing else.
"""
import datetime as dt

from . import db
from .daycheck import _series, desk_day

COLLECTION = "trade_candles"


def _hhmm(at):
    return at.strftime("%H:%M")


def _r(x, n=2):
    return None if x is None else round(float(x), n)


def _spot_rows(bars, series):
    rows = []
    for b in bars:
        ema, atr, _ = series.get(b["at"], (None, None, None))
        rows.append({"t": _hhmm(b["at"]), "o": b["open"], "h": b["high"], "l": b["low"], "c": b["close"],
                     "v": b.get("volume", 0), "ema": _r(ema), "atr": _r(atr, 3)})
    return rows


def _option_rows(conn, day, trade):
    inst = trade.get("instrument") or {}
    try:
        expiry = dt.date.fromisoformat(inst["expiry"])
        by_strike, _ = db.option_day(conn, day, trade["symbol"], expiry, inst["type"])
        bars = by_strike.get(float(inst["strike"])) or {}
    except (KeyError, ValueError, TypeError):
        bars = {}
    return [{"t": _hhmm(at), "o": b["open"], "h": b["high"], "l": b["low"], "c": b["close"], "v": b["volume"]}
            for at, b in sorted(bars.items())]


def run(conn, mdb, day, symbols=None):
    trades, _, _ = desk_day(mdb, day)
    symbols = sorted(symbols or {t["symbol"] for t in trades})
    doc = {"_id": day.isoformat(), "day": day.isoformat(), "symbols": symbols,
           "trades": [t["_id"] for t in trades], "createdAt": dt.datetime.now(dt.timezone.utc)}
    prev = db.previous_trading_day(conn, day)
    bars = db.spot_bars(conn, day, symbols) if symbols else {}
    if not symbols or prev is None or not any(bars.values()):
        doc["status"] = "no archive data for the day yet" if symbols else "the desk traded nothing that day"
        mdb[COLLECTION].replace_one({"_id": doc["_id"]}, doc, upsert=True)
        return doc

    # A list, not a dict keyed on the symbol: Mongo keys cannot hold every symbol safely.
    doc["spot"] = [{"symbol": sym, "bars": _spot_rows(bars.get(sym, []), _series(conn, day, prev, sym, bars.get(sym, [])))}
                   for sym in symbols]
    doc["options"] = [{"tradeId": t["_id"], "symbol": t["symbol"],
                       "contract": (t.get("instrument") or {}).get("tradingsymbol"),
                       "bars": _option_rows(conn, day, t)} for t in trades]
    doc["previousSession"] = prev.isoformat()
    doc["status"] = "done"
    mdb[COLLECTION].replace_one({"_id": doc["_id"]}, doc, upsert=True)
    return doc


def summary_lines(doc):
    lines = [f"trade candles {doc['day']}: {doc['status']}"]
    for s in doc.get("spot", []):
        lines.append(f"  {s['symbol']:<12} {len(s['bars']):>4} stock minutes")
    for o in doc.get("options", []):
        lines.append(f"  {str(o['contract']):<28} {len(o['bars']):>4} option minutes")
    return lines
