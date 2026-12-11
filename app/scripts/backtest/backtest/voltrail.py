"""The -RVX exit - backtest only: on a high-volume trade the stop lives on the stock and trails it.

Gaurav's pick (2026-12-11), from the trend-day study: on trades taken at relative volume >= 2x
(relvol.py) the desk's stop shook out the trend days - a normal 0.2% dip within minutes, or a
trailing rung after +0.5% - and most of those stocks were back past the entry within a minute. So
for those trades only:

  stop     on the STOCK, 2 x its 5-min ATR(14) from the entry spot (below for a long, above for a
           short) - wider than the desk's stop - decided on 1-minute CLOSES, so a wick through it
           does not end the trade.
  trail    a chandelier: the stop follows the best price since entry (highest high for a long,
           lowest low for a short) at 2 x the 5-min ATR as it stands that minute. It only ever
           tightens. No rupee ladder, no move to cost, no target: the trade ends on this stop or
           at the 15:15 flatten.
  exit     the option's close in the minute the stock closed through the stop (the desk decides
           on the close); if the option did not print that minute, its next print's open.
  backstop a premium stop Rs 2,000 a lot under the fill, standing in for the exchange SL live
           would rest - catastrophe only; reason "backstop".
  R        reported as 2 x ATR x an assumed ATM delta of 0.5, in premium per unit - what the
           stock stop is worth on the option at the start.

A trade under 2x keeps the desk's own stop and ladder exactly. The ATR is the run's own AtrClock
(the same 5-min ATR the A/C stop reads), as of the last closed bar - never the forming one.
"""
from .position import PREMIUM_FLOOR, apply_bar

ASSUMED_DELTA = 0.5


def _sign(side):
    return 1 if side == "LONG" else -1


def arm(position, side, spot, atr, spec, lots=1):
    """Fits a just-opened high-volume position to the stock trail. Returns it."""
    mult = spec["atrMultiple"]
    sign = _sign(side)
    level = spot - sign * mult * atr
    raw = position.entry - spec["backstopRupees"] * lots / position.qty
    position.risk_capped = raw <= PREMIUM_FLOOR
    position.stop = PREMIUM_FLOOR if position.risk_capped else raw
    position.risk_per_unit = mult * atr * ASSUMED_DELTA
    position.context["volTrail"] = {
        "side": side, "atrMultiple": mult, "atrAtEntry": atr, "spot": spot,
        "initialLevel": level, "level": level, "best": spot,
        "backstop": position.stop, "backstopRupees": spec["backstopRupees"] * lots,
        "hitAtMs": None, "hitClose": None, "moves": 0,
    }
    return position


def watch(position, bar, minute, atr):
    """One minute of the stock, for a trailing position: the stop is checked on the close first,
    then the best price and the trail move. A minute that closes through the stop ends it."""
    vt = position.context.get("volTrail")
    if vt is None or bar is None or minute <= position.entry_at or vt["hitAtMs"] is not None:
        return
    sign = _sign(vt["side"])
    if (bar["close"] - vt["level"]) * sign <= 0:
        vt["hitAtMs"] = int(minute.timestamp() * 1000)
        vt["hitClose"] = bar["close"]
        vt["_hitAt"] = minute
        return
    best = bar["high"] if sign > 0 else bar["low"]
    if (best - vt["best"]) * sign > 0:
        vt["best"] = best
    if atr:
        new = vt["best"] - sign * vt["atrMultiple"] * atr
        if (new - vt["level"]) * sign > 0:
            vt["level"] = new
            vt["moves"] += 1


def apply_trail_bar(position, bar, risk, at):
    """One minute of the option for a trailing position: the premium backstop on the bar's low
    (inside the minute, so first), then the stock stop if it fired, else hold."""
    vt = position.context["volTrail"]
    if bar["low"] <= position.stop:
        return {"action": "exit", "price": min(bar["open"], position.stop), "reason": "backstop"}
    hit = vt.get("_hitAt")
    if hit is not None:
        price = bar["close"] if at == hit else bar["open"]
        beyond = (vt["level"] - vt["spot"]) * _sign(vt["side"]) > 0
        return {"action": "exit", "price": price, "reason": "trail-stop" if beyond else "stop"}
    return {"action": "hold"}


def applies(position):
    return position.context.get("volTrail") is not None


def record(vt):
    """What a stored trade keeps (no datetimes)."""
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in vt.items() if not k.startswith("_")}


__all__ = ["arm", "watch", "apply_trail_bar", "applies", "record", "apply_bar"]
