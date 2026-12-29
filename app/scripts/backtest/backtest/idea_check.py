"""The marks written under a quant idea's run (2026-12-25): is the result real, or luck and costs?

The marks were fixed in the report before any run ("Step by step plan"), and are the same for every
idea. All of them are read on the money left after the costs this file counts itself, so they do not
depend on the Spread box of the run:

  charges    charges.py - STT, exchange, SEBI, stamp duty
  DP         Rs 23.60 on each delivery sale (Rs 20 + GST). Kotak Neo's own figure is not confirmed. An MTF
             trade's DP charge, interest and pledge fees are in its charges already.
  slippage   0.05% of the value on each side for a stock, 1% of the premium on each side for an option

  1  the average trade is above zero after costs
  2  it beats the market over the very same hours (after costs)
  3  t above 2, counted on DAYS: ten stocks triggered by one NIFTY jump are one piece of proof, not ten
  4  above zero, and ahead of the market, in the first 70% of the days AND in the last 30%
  5  still above zero with double the slippage

Passing all five only allows the next step. It is not final proof.
"""
import math
from collections import defaultdict

from . import charges

DP_RUPEES = 23.60
SLIP_STOCK, SLIP_OPTION = 0.0005, 0.01
BROKERAGE_PCT, GST = 0.20, 1.18         # Kotak Neo's normal delivery rate, if API orders are not free
FIRST_PART = 0.70
MIN_TRADES, T_NEEDED = 30, 2.0


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def t_stat(xs):
    """Average x square root of the count / standard deviation. None under 3 values."""
    n = len(xs)
    if n < 3:
        return None
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m * math.sqrt(n) / sd if sd > 1e-12 else None


def costed(position):
    """One closed trade as the marks read it: its prices before any spread, and every cost."""
    ctx = position.context
    cash, idea, spread = ctx.get("cash"), ctx.get("idea") or {}, ctx.get("spread") or {}
    entry = spread.get("entryLast", position.entry)
    out = spread.get("exitLast", position.exit_price)
    way = -1 if (cash or {}).get("side") == "SHORT" else 1
    bought, sold = entry * position.qty, out * position.qty

    class _P:                               # the same trade at the prices before the spread
        context, qty = {"cash": cash} if cash else {}, position.qty
    _P.entry, _P.exit_price = entry, out
    _P.entry_at, _P.exit_at = getattr(position, "entry_at", None), getattr(position, "exit_at", None)
    fees = charges.of_position(_P)
    delivery = bool(cash) and cash.get("product") in ("CNC", "MTF")
    dp = DP_RUPEES if delivery and cash.get("product") == "CNC" else 0.0      # MTF's is in its charges
    slip = (bought + sold) * (SLIP_STOCK if cash else SLIP_OPTION)
    gross = (sold - bought) * way
    net = gross - fees - dp - slip
    market = idea.get("listPct") if idea.get("listPct") is not None else idea.get("niftyPct")
    return {"date": position.trading_date, "at": position.entry_at, "gross": gross, "fees": fees, "dp": dp,
            "slip": slip, "net": net, "net2": net - slip,
            "netBrokerage": net - (bought + sold) * BROKERAGE_PCT / 100 * GST if delivery else None,
            "pct": gross / bought * 100, "netPct": net / bought * 100,
            "marketPct": None if (market is None or not cash) else market * way}


def net_of(position):
    return costed(position)["net"]


def by_day(rows, key):
    days = defaultdict(list)
    for r in rows:
        if r[key] is not None:
            days[r["date"]].append(r[key])
    return [sum(v) / len(v) for _, v in sorted(days.items())]


def rs(x):
    return "-" if x is None else f"{'-' if x < 0 else '+'}Rs {abs(x):,.0f}"


def pc(x):
    return "-" if x is None else f"{x:+.2f}%"


def _ahead(r):
    return None if r["marketPct"] is None else r["netPct"] - r["marketPct"]


def _part(name, rows):
    ahead = mean([_ahead(r) for r in rows])
    return (f"  {name:<24}{len(rows):>5} trades  {rs(mean([r['net'] for r in rows])):>10} a trade after costs"
            + (f"  {pc(ahead)} against the market" if ahead is not None else ""))


def lines(positions, title, market_name, extra=(), before_ten=False):
    """The whole block, as text lines. `extra` is what the engine wants said about this idea."""
    rows = [costed(p) for p in positions if p.profit is not None]
    out = [f"CHECK OF {title}"]
    if not rows:
        return out + ["No trades, so there is nothing to judge."] + list(extra)
    for r in rows:
        r["ahead"] = _ahead(r)
    days = sorted({r["date"] for r in rows})
    cut = days[min(len(days) - 1, int(len(days) * FIRST_PART))]
    first, last = [r for r in rows if r["date"] < cut], [r for r in rows if r["date"] >= cut]

    def avg(key, rr=rows):
        return mean([r[key] for r in rr])
    net, t = avg("net"), t_stat(by_day(rows, "net"))
    has_market = avg("ahead") is not None
    wins = sum(1 for r in rows if r["net"] > 0)
    out += [f"{len(rows)} trades on {len(days)} days, {wins / len(rows) * 100:.0f}% ended in profit after costs.",
            "",
            "The average trade",
            f"  before costs            {rs(avg('gross')):>10}   ({pc(avg('pct'))})",
            f"  charges                 {rs(-avg('fees')):>10}",
            # An MTF trade's DP charge is inside its charges, so only the slippage is left here.
            f"  {'slippage' if avg('dp') == 0 else 'DP charge + slippage':<24}{rs(-(avg('dp') + avg('slip'))):>10}",
            f"  LEFT                    {rs(net):>10}   ({pc(avg('netPct'))})",
            f"  with double slippage    {rs(avg('net2')):>10}"]
    if avg("netBrokerage") is not None:
        out.append(f"  if Kotak takes 0.20%    {rs(avg('netBrokerage')):>10}   (delivery brokerage on each order)")
    if has_market:
        out.append(f"  {market_name} over the same time: {pc(avg('marketPct'))}, so the trade was "
                   f"{pc(avg('ahead'))} against it after costs")
    out += ["", "Parts", _part(f"first 70% (to {cut})", first), _part("last 30%", last)]
    if before_ten:
        early = [r for r in rows if r["at"].hour < 10]
        out += [_part("entered before 10:00", early), _part("entered from 10:00", [r for r in rows if r["at"].hour >= 10])]

    def both(key):
        return bool(first) and bool(last) and avg(key, first) > 0 and avg(key, last) > 0
    marks = [("above zero after costs", net > 0)]
    if has_market:
        marks.append((f"ahead of {market_name}", avg("ahead") > 0))
    marks += [(f"t above 2 on days (it is {'-' if t is None else f'{t:.2f}'})", t is not None and t > T_NEEDED),
              ("good in both parts", both("net") and (not has_market or both("ahead"))),
              ("above zero with double slippage", avg("net2") > 0)]
    passed = sum(1 for _, ok in marks if ok)
    out += ["", "Marks"] + [f"  {'PASS' if ok else 'FAIL'}  {name}" for name, ok in marks]
    if len(rows) < MIN_TRADES:
        out.append(f"RESULT: too few trades to judge (under {MIN_TRADES}).")
    elif passed == len(marks):
        out.append("RESULT: PASSED every mark. This allows the next step; it is not final proof.")
    else:
        out.append(f"RESULT: NOT PASSED ({passed} of {len(marks)} marks).")
    return out + ([""] + list(extra) if extra else [])
