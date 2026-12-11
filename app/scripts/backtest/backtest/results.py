"""Writing a run and its trades to MongoDB.

A backtest trade is stored in **the same shape as a live trade**, plus `runId`
and `gate`. That is the whole reason results go to Mongo rather than PostgreSQL:
the Trade Analysis page already knows how to filter, bucket and chart a
`strategy_trades` document, so a backtest trade in the same shape gets the pivot
filter, the "how far it ran" panel, the trailing what-if and the equity curve
with no new screens.

The shape is `StrategyTrade` in app/src/lib/strategy/types.ts. Two details from
there that are easy to get wrong and silently break the page:

  - `Fill.at`, `LadderStep.at` and `Retracement.at` are **epoch milliseconds**,
    not dates. `openedAt` and `closedAt` are real dates.
  - `exit.reason` lives on the `sell` object, not beside it.
"""
import datetime as dt
from types import SimpleNamespace

from pymongo import MongoClient, ReturnDocument, UpdateOne

from . import charges
from .config import mongo_db_name, need
from .strategies import STRATEGIES

RUNS = "backtest_runs"
TRADES = "backtest_trades"
META = "backtest_meta"


def client():
    return MongoClient(need("MONGO_CONNECTION_STRING"), serverSelectionTimeoutMS=20000)


def database(mongo):
    return mongo[mongo_db_name()]


def _ms(at):
    """Epoch milliseconds, the unit every `at` in a stored trade uses."""
    if at is None:
        return None
    if isinstance(at, dt.datetime):
        return int(at.timestamp() * 1000)
    return int(at)


def _tradingsymbol(symbol, expiry, strike, option_type):
    """A readable contract name.

    Synthesised rather than looked up: the live desk takes it from the Kite
    instrument dump, which the archive does not carry. It is a label on the
    row, and nothing keys off it.
    """
    return f"{symbol}{expiry:%y%b}".upper() + f"{strike:g}{option_type}"


def _level_doc(level):
    skew = level.skew()
    return {"pivot": level.pivot, "kind": level.kind, "value": level.pivot_value,
            "strike": level.strike,
            "skew": None if skew == float("inf") else skew,
            "gapPct": level.gap_pct}


def _real(position, price):
    """A cash short's price turned back from its mirror (cash.py); every other price as it is."""
    cash = position.context.get("cash")
    k = cash.get("mirror") if cash else None
    return (k - price) if (k and price is not None) else price


def trade_document(position, run_id):
    """One closed position as a `strategy_trades`-shaped document."""
    strategy = STRATEGIES[position.strategy_id]
    # From the contract rather than the setup: every rule buys its option, so a
    # call is a long and a put a short - and the NIFTY opening-range leg trades
    # either, depending on which edge broke.
    side = "LONG" if position.option_type == "CE" else "SHORT"
    context = position.context
    cash = context.get("cash")
    if cash:
        side = cash["side"]

    trigger = {
        "setup": position.setup,
        "level": {"pivot": context["pivot"], "kind": context["levelKind"],
                  "value": context["pivotValue"], "strike": context["levelStrike"],
                  "skew": context["skew"], "gapPct": context["gapPct"]},
        "basis": None,
        "crossedAt": None,
        "ema": context["emaAtEntry"],
        "retracement": (None if not context.get("retracement") else {
            "extreme": context["retracement"]["extreme"],
            "emaGapPct": context["retracement"]["emaGapPct"],
            "at": _ms(context["retracement"]["at"]),
            "turnPct": context["retracement"]["turnPct"],
            # A-RB / C-RB (and -RBF) only: which entry it took - "re-break" (1-min close back over /
            # under the level) or "ema-close" (stayed past the level; 5-min close past the EMA).
            **({"path": context["retracement"]["path"]} if context["retracement"].get("path") else {})}),
        "spot": context["spotAtEntry"],
    }
    # Only the ADR variant's trades carry this, so every other trade keeps
    # exactly the live shape.
    if context.get("adr"):
        trigger["adr"] = dict(context["adr"])
    # Likewise only the pullback-stop variant's A/C trades: the R it sized from
    # the pullback, whether that was raised to the floor, and where the stock
    # stop and the premium backstop sat.
    if context.get("pullbackStop"):
        trigger["pullbackStop"] = dict(context["pullbackStop"])

    # ATR-stop variants only: the ATR read at entry, the stop it set and the
    # rupee unit the ladder stepped in (this trade's own R, or the fixed 600).
    if context.get("atrStop"):
        trigger["atrStop"] = dict(context["atrStop"])

    # NIFTY OI-reversal rule only (oi_levels.py): the zone's OI changes that fired it, the level's
    # source and share, the gap at the open, and the NIFTY-price stop it ran on.
    if context.get("oiSignal"):
        trigger["oiSignal"] = dict(context["oiSignal"])
    # NIFTY pivot-continuation rule only: the OI strikes and their call OI change at the break and
    # at the entry, P, the ATR and the NIFTY-price stop.
    if context.get("pivotCont"):
        trigger["pivotCont"] = dict(context["pivotCont"])
    # The opening-range rules: the range, its lines and the NIFTY stop.
    if context.get("openingRange"):
        trigger["openingRange"] = dict(context["openingRange"])
    # Opened below P, S1 break (open_s1.py): the day's open, P, S1, the signal close and the cutoff.
    if context.get("openS1"):
        trigger["openS1"] = dict(context["openS1"])
    # -BB5 / -BB15: the middle band at entry, when the signal came, and how long it waited for the cross.
    if context.get("bollinger"):
        trigger["bollinger"] = dict(context["bollinger"])
    # -RV / -RVX / -RVR: the relative volume at the signal; the stock trail (-RVX, voltrail.py) and the
    # trade a re-entry came back for (-RVR).
    if context.get("relVol"):
        trigger["relVol"] = dict(context["relVol"])
    if context.get("volTrail"):
        from .voltrail import record
        trigger["volTrail"] = record(context["volTrail"])
    if context.get("reentry"):
        trigger["reentry"] = dict(context["reentry"])
    # Cash trades only (A/B/C-EQ): the side, the stop per share and what set it, the limit that
    # bound the size, the margin, and the rupees a full stop costs.
    if cash:
        trigger["cash"] = {k: v for k, v in cash.items() if k != "mirror"}

    # Every trade, replayed again under the live exit and the 1.5R break-even
    # (what_if.py), for the analysis page's what-if.
    what = None
    if context.get("whatIf"):
        what = {key: {"exitPrice": w["exitPrice"], "exitAt": _ms(w["exitAt"]), "reason": w["reason"],
                      "profit": w["profit"], "step": w["step"]}
                for key, w in context["whatIf"].items()}

    # Break-even variants only: when the stop moved to the entry price.
    if context.get("breakeven"):
        trigger["breakeven"] = {"at": _ms(context["breakeven"]["at"]),
                                "atR": context["breakeven"]["atR"]}

    return {
        "_id": f"{run_id}:{position.symbol}:{_ms(position.entry_at)}:{position.setup}",
        "runId": run_id,
        "gate": position.gate,

        "strategyId": position.strategy_id,
        "strategyVersion": position.strategy_version,
        "strategyName": strategy["name"],
        "setup": position.setup,
        "setupLabel": strategy["setupLabels"][position.setup],

        "tradingDate": position.trading_date,
        "symbol": position.symbol,
        "side": side,
        "instrument": ({
            "tradingsymbol": position.symbol,
            "strike": None,
            "type": "EQ",
            "expiry": None,
            "lotSize": 1,
        } if cash else {
            "tradingsymbol": _tradingsymbol(position.symbol, position.expiry,
                                            position.strike, position.option_type),
            "strike": position.strike,
            "type": position.option_type,
            "expiry": position.expiry.isoformat(),
            "lotSize": position.qty // strategy["risk"]["lots"],
        }),
        "qty": position.qty,

        "buy": {"price": position.entry, "at": _ms(position.entry_at)},
        "sell": ({"price": _real(position, position.exit_price), "at": _ms(position.exit_at),
                  "reason": position.exit_reason}
                 if position.exit_price is not None else None),
        "profit": position.profit,

        "stop": _real(position, position.stop),
        "target": _real(position, position.target),
        "step": position.step,
        "riskPerUnit": position.risk_per_unit,
        # Zerodha's estimated charges on the round trip (charges.py); the page
        # computes the same itself, this is for reading the trade on its own.
        "charges": round(charges.of_position(position), 2),
        "riskCapped": position.risk_capped,

        "mtm": None,
        "status": "closed" if position.exit_price is not None else "open",
        "ladder": [{"at": _ms(s["at"]), "step": s["step"], "stop": _real(position, s["stop"]),
                    "target": _real(position, s["target"]), "locked": s["locked"]}
                   for s in position.ladder],
        "trigger": trigger,
        "whatIf": what,
        # Runs with a capital ledger: the balance once this trade was booked.
        "balanceAfter": (context.get("ledger") or {}).get("balanceAfter"),

        "paper": True,
        "openedAt": position.entry_at,
        "closedAt": position.exit_at,
    }


def find_run(db, run_id):
    return db[RUNS].find_one({"_id": run_id})


def queue_run(db, run_id, payload, setup_ids, start, end, requested_by=None):
    """Records a run as queued, unless it is already there.

    `$setOnInsert` so re-queuing an existing fingerprint is a no-op: that is
    what makes "this backtest has already been run" the default answer instead
    of a silent recompute.
    """
    db[RUNS].update_one(
        {"_id": run_id},
        {"$setOnInsert": {
            "_id": run_id,
            "setups": sorted(setup_ids),
            "strategyIds": [s["id"] for s in payload["strategies"]],
            "strategies": payload["strategies"],
            "from": str(start), "to": str(end),
            "fillRule": payload["fillRule"],
            "gateFloors": payload["floors"],
            "dataRevision": payload["dataRevision"],
            "conditions": payload["conditions"],
            "capitalRupees": payload.get("capitalRupees"),
            "lotStepRupees": payload.get("lotStepRupees"),
            "spreadTicks": payload.get("spreadTicks"),
            "fixedCapital": payload.get("fixedCapital"),
            "status": "queued",
            "progress": {"done": 0, "total": None, "day": None},
            "requestedBy": requested_by,
            "queuedAt": dt.datetime.now(dt.timezone.utc),
            "startedAt": None, "finishedAt": None, "error": None,
        }},
        upsert=True)
    return find_run(db, run_id)


def claim_run(db, run_id, force=False):
    """Claims one named run. None when it is not claimable.

    `claim_next` takes whatever is at the head of the queue, which is right for
    the worker and wrong for a foreground run - that one must take *its own*
    row or it would replay one range while marking another as running.
    """
    status = {"$in": ["queued", "done", "failed"]} if force else "queued"
    return db[RUNS].find_one_and_update(
        {"_id": run_id, "status": status},
        {"$set": {"status": "running",
                  "startedAt": dt.datetime.now(dt.timezone.utc),
                  "error": None}},
        return_document=ReturnDocument.AFTER)


def claim_next(db):
    """Takes one queued run and marks it running. None when there is nothing to do."""
    return db[RUNS].find_one_and_update(
        {"status": "queued"},
        {"$set": {"status": "running",
                  "startedAt": dt.datetime.now(dt.timezone.utc),
                  "error": None}},
        sort=[("queuedAt", 1)])


def record_conditions(db, run_id, payload):
    """Writes onto the run everything that decided its result but was not part of
    the id: the gate floors, the rule versions and how much of the archive existed.

    The id is only what was asked for, because the dashboard has to be able to
    compute it. These are what make a stale or differently-configured result
    visible instead of silently reused.
    """
    db[RUNS].update_one({"_id": run_id}, {"$set": {
        "gateFloors": payload["floors"],
        "dataRevision": payload["dataRevision"],
        "conditions": payload["conditions"],
        "fillRule": payload["fillRule"],
        "setupDetail": payload["setups"],
        "strategies": payload["strategies"],
    }})


def set_progress(db, run_id, done, total, day):
    db[RUNS].update_one({"_id": run_id},
                        {"$set": {"progress": {"done": done, "total": total,
                                               "day": str(day)}}})


def save_results(db, run_id, positions, report):
    """Writes the trades and finishes the run.

    Trades first, then the run is marked done: a reader that sees `done` can
    rely on every trade being there. Written with a deterministic `_id` and an
    upsert so a re-run of the same fingerprint replaces its own rows rather
    than doubling them.
    """
    if positions:
        db[TRADES].bulk_write(
            [UpdateOne({"_id": doc["_id"]}, {"$set": doc}, upsert=True)
             for doc in (trade_document(p, run_id) for p in positions)],
            ordered=False)

    db[RUNS].update_one({"_id": run_id}, {"$set": {
        "status": "done",
        "finishedAt": dt.datetime.now(dt.timezone.utc),
        "sessions": report["sessions"],
        "summary": report["summary"],
        "summaryExApprox": report["summaryExApprox"],
        "gateCounts": report["gateCounts"],
        "bySetup": report["bySetup"],
        "setups": report["setups"],
        "rejected": report["rejected"],
        "skipped": report["skipped"],
        "signals": report["signals"],
        "incompleteStockDays": report["incompleteStockDays"],
        "ledger": report.get("ledger"),
        "trades": report["summary"]["trades"],
        "chargesBroker": charges.BROKER,
        "error": None,
    }})


def _stored_position(doc):
    """A stored trade, read back as just enough of a Position to be summarised."""
    sell = doc.get("sell") or {}
    return SimpleNamespace(entry=doc["buy"]["price"], exit_price=sell.get("price"), qty=doc["qty"],
                           profit=doc.get("profit"), entry_at=doc.get("openedAt"),
                           exit_at=doc.get("closedAt"), gate=doc.get("gate"), setup=doc.get("setup"))


def recharge_run(db, run, summarise):
    """Re-prices a finished run's charges at today's rates (charges.RATES).

    Every trade's `charges` and the run's summaries are recomputed from the
    stored trades; nothing else moves - the trades, the net before charges, the
    win rate and the per-leg signal counts are what they were. Used when the
    rates change (Zerodha -> Kotak Neo, 2026-11-25), so the runs list reads the
    same as a fresh run would.
    """
    docs = list(db[TRADES].find({"runId": run["_id"]},
                                {"buy": 1, "sell": 1, "qty": 1, "profit": 1, "openedAt": 1,
                                 "closedAt": 1, "gate": 1, "setup": 1}))
    positions = [_stored_position(d) for d in docs]
    if docs:
        db[TRADES].bulk_write(
            [UpdateOne({"_id": d["_id"]}, {"$set": {"charges": round(charges.of_position(p), 2)}})
             for d, p in zip(docs, positions)],
            ordered=False)
    stored_legs = run.get("bySetup") or {}
    legs = sorted(set(run.get("setups") or []) | set(stored_legs))
    summary = summarise(positions)
    db[RUNS].update_one({"_id": run["_id"]}, {"$set": {
        "summary": summary,
        "summaryExApprox": summarise([p for p in positions if p.gate == "clear"]),
        "bySetup": {s: dict(summarise([p for p in positions if p.setup == s]),
                            signals=stored_legs.get(s, {}).get("signals", 0))
                    for s in legs},
        "chargesBroker": charges.BROKER,
    }})
    return summary


def fail_run(db, run_id, message):
    db[RUNS].update_one({"_id": run_id}, {"$set": {
        "status": "failed",
        "finishedAt": dt.datetime.now(dt.timezone.utc),
        "error": str(message)[:2000],
    }})


def ensure_indexes(db):
    db[TRADES].create_index("runId")
    db[TRADES].create_index([("runId", 1), ("tradingDate", 1)])
    db[RUNS].create_index([("status", 1), ("queuedAt", 1)])


def save_coverage(db, coverage):
    """Publishes what the archive holds, so the screen can show it.

    One document, overwritten. It is a snapshot of someone else's database, not
    a record worth keeping history of.
    """
    db[META].update_one(
        {"_id": "coverage"},
        {"$set": {"_id": "coverage", "coverage": coverage,
                  "updatedAt": dt.datetime.now(dt.timezone.utc)}},
        upsert=True)


def read_coverage(db):
    return db[META].find_one({"_id": "coverage"})
