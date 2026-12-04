"""The stock itself instead of its option: intraday, leveraged (A/B/C-EQ, 2026-12-04). Backtest only.

As Gaurav specified it: the ATR600 rule's entries (A, B and C exactly as -ATR600 takes them), but
the trade buys the stock for a long and sells it short for a short, intraday, on margin. What
changes is the size and the stop, both in the stock's own price:

  stop    R per share = the stock's 5-minute ATR(14) at entry (divisor 1), never tighter than
          minStopPct (0.3%) of the price - the A analysis of 26 Nov found stops under 0.1% of the
          stock won 17% of the time against 60% over 0.3%
  size    shares = the smallest of
            riskRupees (650) / R                         - a full stop loses Rs 650
            maxPositionRupees (2.5 lakh) / price         - no giant position on a quiet stock
            free margin x leverage (5) / price           - what the capital allows
          free margin = the capital (the run's ledger balance, else cashCapitalRupees, Rs 20,000)
          less the margin already in open trades (their value / leverage). Under 1 share: skipped.
  ladder  ATR600's, in rupees on the whole position: cost at +Rs 900, +Rs 600 locked at +Rs 1,200,
          then every +Rs 600 - whatever the size.

Everything else is the -ATR600 rule's: the levels, the three slots, the 15:15 flatten. No option is
chosen, so the option book gate does not apply.

A short is run through the same long-side ladder on the price mirrored around twice its entry
(K - price, K = 2 x entry): its stop above the entry becomes a stop below, a fall becomes a rise,
and the profit (entry - exit) x shares comes out of the usual (exit' - entry) x shares. The trade
document turns the prices back (results.py), so a short reads as sold at the entry and bought back
at the exit.
"""
import math

from .atr_stop import arm
from .gate import CLEAR
from .position import open_position

LONG, SHORT = "LONG", "SHORT"


def applies(strategy):
    return strategy["params"].get("underlying") == "cash"


def margin(position):
    """The margin a cash position holds: its value at entry over the leverage."""
    cash = position.context.get("cash")
    if cash:
        return cash["entryValue"] / cash["leverage"]
    return position.entry * position.qty


def free_margin(capital, open_positions):
    return capital - sum(margin(p) for p in open_positions)


def size(spot, atr, risk, free):
    """(shares, R per share, which limit set the size). shares 0 when nothing fits."""
    stop = max(atr / risk["atrStopDivisor"], spot * risk["minStopPct"] / 100)
    limits = {
        "risk": math.floor(risk["riskRupees"] / stop + 1e-9),
        "position cap": math.floor(risk["maxPositionRupees"] / spot + 1e-9),
        "margin": math.floor(max(free, 0.0) * risk["leverage"] / spot + 1e-9),
    }
    bound = min(limits, key=lambda k: limits[k])
    return max(limits[bound], 0), stop, bound


def mirror_bar(bar, k):
    return {**bar, "open": k - bar["open"], "high": k - bar["low"], "low": k - bar["high"],
            "close": k - bar["close"]}


def series(position, stock_bars):
    """(by_strike, band) for fills.step_position: the stock's minutes as one contract at strike 0,
    mirrored for a short. Every minute the stock printed is 'inside' the band."""
    cash = position.context["cash"]
    k = cash["mirror"]
    bars = {}
    for minute, bar in stock_bars.items():
        b = dict(bar, strike=0.0, offset=0, spot=bar["close"])
        bars[minute] = mirror_bar(b, k) if k else b
    return {0.0: bars}, {minute: (0.0, 0.0) for minute in stock_bars}


def real_price(position, price):
    """A price as the stock printed it: the mirror turned back for a short."""
    k = (position.context.get("cash") or {}).get("mirror")
    return (k - price) if (k and price is not None) else price


def open_cash(strategy, leg_risk, signal, side, spot, atr, free, notes, trading_date):
    """A cash position at the signal minute's close, sized and stopped as above - or None."""
    if atr is None:
        notes["rejected"]["no 5-min ATR yet"] += 1
        return None
    shares, stop, bound = size(spot, atr, leg_risk, free)
    if shares < 1:
        notes["rejected"]["not enough margin for 1 share"] += 1
        return None
    rupees = shares * stop
    sized = dict(strategy, risk=dict(leg_risk, rupeesPerTrade=rupees, lots=1))
    position = open_position(signal, sized, {"price": spot}, shares, None, 0.0, "EQ", CLEAR, trading_date)
    position.context["cash"] = {
        "side": side,
        "mirror": 2 * spot if side == SHORT else None,
        "leverage": leg_risk["leverage"],
        "entryValue": round(spot * shares, 2),
        "stopPerShare": round(stop, 4),
        "atrStop": round(atr / leg_risk["atrStopDivisor"], 4),
        "minStop": round(spot * leg_risk["minStopPct"] / 100, 4),
        "riskRupees": round(rupees, 2),
        "sizedBy": bound,
        "freeMarginAtEntry": round(free, 2),
    }
    plan = {"atr": atr, "period": leg_risk["atrPeriod"], "intervalMinutes": leg_risk["atrIntervalMinutes"],
            "divisor": leg_risk["atrStopDivisor"], "points": stop, "rupees": rupees,
            "ladderBasis": "fixed", "ladderRupees": leg_risk["rupeesPerTrade"]}
    return arm(position, plan, leg_risk)
