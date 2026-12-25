"""Realistic costs a run can ask for (2026-12-06, after the backtest-vs-live audit). Backtest only.

The archive has trades, not quotes, so every fill in this backtest is at the last traded price. Live,
the desk buys at the ask and sells at the bid. The audit of 6 Dec found that gap alone worth most of
the year's result (one tick each way took Rs 4.46 lakh of BB5's Rs 6.0 lakh), concentrated in cheap
options bought in large quantities - exactly what the live book gate refuses.

A run with `spread_ticks` = N > 0 (the dashboard's "Spread" box, run.py --spread-ticks):

  - every position pays N ticks over the last price on entry and gets N ticks under it on exit,
    whatever the exit (stop, ladder, flatten, out-of-band). Applied once, when the position closes
    (position.close_position), so the ladder ran on the prices the archive holds and the cost is
    added on top. The tick is the contract's own (`context["tick"]`, read off its prices by
    gate.contract_tick - 0.01 for the cheap one-paisa contracts), else 0.05, NSE's usual step.
  - the desk's step-cost gate (long v11 / short v7: one tick across the lot must not cost more than
    20% of the risk) is applied to every option rule that does not already carry it, measured on the
    trade's own risk (its ATR stop's rupees for the ATR rules).

Both are off at 0, so a run without the option is exactly the backtest as it was.
"""

TICK = 0.05
FLOOR = 0.05                # a premium never goes under one tick
STEP_CAP_PCT = 20           # the desk's step-cost gate, maxStepCostOfRiskPct

_state = {"spread_ticks": 0}


def configure(spread_ticks=0):
    """Set for one run (runner.run_range); 0 turns it off."""
    _state["spread_ticks"] = int(spread_ticks or 0)


def spread_ticks():
    return _state["spread_ticks"]


def realistic():
    return _state["spread_ticks"] > 0


def on_close(position, price):
    """The exit price after the spread, with the entry raised by the same - once per position."""
    ticks = _state["spread_ticks"]
    if not ticks or price is None or "spread" in position.context:
        return price
    tick = position.context.get("tick") or TICK
    # A stock sold short is sold at the bid and bought back at the ask: the same ticks, the other way.
    way = -1 if (position.context.get("cash") or {}).get("side") == "SHORT" else 1
    paid = position.entry + way * ticks * tick
    got = max(min(FLOOR, tick), price - way * ticks * tick)
    position.context["spread"] = {"ticks": ticks, "tick": tick, "entryLast": position.entry, "exitLast": price}
    position.entry = paid
    return got
