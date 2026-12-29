"""A capital ledger for a backtest run (2026-11-28, as Gaurav asked for it).

A run can start with a capital - Rs 35,000 by default from the dashboard - and
from then on its balance decides which trades are taken:

  balance    the capital plus every closed trade's profit, less its charges
             (charges.py), carried across the whole run, day after day
  a trade    is taken only if its premium (price x qty) fits in what is free:
             the balance less the premium already sitting in open trades. A
             trade that does not fit is skipped, never made room for by closing
             another, and counted as `not enough capital (ledger)`.
  size       1 lot - the balance decides whether a trade fits, never how big
             it is, so a run stays comparable with every other run. Unless the
             run asks for lots to grow (below).

Lots that grow with the balance (2026-11-29, as Gaurav asked for it): with a lot
step of Rs 35,000, the balance buys 1 lot per Rs 35,000 - Rs 35,000 is 1 lot,
Rs 70,000 two, Rs 105,000 three - read at each entry off the balance of closed
trades. The count never comes down: a loss after reaching 2 lots keeps 2 lots.
The trade's risk is scaled with it - rupees per trade times the lots - so the stop, target and ladder sit at the same
premium points as at 1 lot: the Rs 600 ladder is Rs 600 a lot. A trade whose
premium at that size does not fit in what is free is skipped, as before; it is
never taken at fewer lots.

Money moves when a trade closes, at its exit minute, before that minute's new
signals are looked at - a stop at 10:04 frees its premium for a signal at 10:04.

The ledger keeps one row a day (open, closed P&L, charges, trades, skipped,
close) and the headline a capital curve is read by: the lowest balance, the
peak, the deepest fall from a peak in rupees and percent, and the longest run of
days spent below a previous peak. A balance at or under zero takes nothing more.

The account holds twice what trades use (2026-12-11, Gaurav's rule, for every backtest, the paper
desk and live): the capital is the money in the trading account, and trades may use only half of
it - the other half stays in the account untouched, as the reserve for the day's M2M. So a trade
fits only if its premium fits in half the balance (half the starting capital at most, with fixed
capital) less what open trades already hold, and lots that grow buy 1 lot per
Rs 35,000 of that usable half - 1 lot per Rs 70,000 in the account. The balance, its peak and its
falls are still the whole account's.
"""
from . import charges

# The balance that buys one more lot, when a run asks for lots to grow - of the usable half.
LOT_STEP_RUPEES = 35000

# The account holds this many times what trades may use: half for trades, half as the M2M reserve.
ACCOUNT_MULTIPLE = 2

# Risk amounts quoted per lot, scaled with the lot count.
_PER_LOT_RUPEES = ("rupeesPerTrade", "atrMaxRiskRupees")


def scale_risk(risk, lots):
    """A trade's risk at `lots` x its rule's lots: every rupee amount quoted per
    trade grows with it, so every distance in premium points stays the same."""
    if lots == 1:
        return risk
    out = dict(risk, lots=risk["lots"] * lots)
    for key in _PER_LOT_RUPEES:
        if out.get(key) is not None:
            out[key] = out[key] * lots
    return out


def scale_strategy(strategy, lots):
    """The rule with its risk at `lots`. A per-leg override (`legRisk`) that quotes a
    rupee amount per lot - the live desk's v13 / v9 A and C: Rs 600 ladder, Rs 1,000
    stop cap - is scaled the same way; its other keys apply on top unchanged."""
    if lots == 1:
        return strategy
    out = dict(strategy, risk=scale_risk(strategy["risk"], lots))
    if strategy.get("legRisk"):
        out["legRisk"] = {
            leg: {k: (v * lots if k in _PER_LOT_RUPEES and v is not None else v) for k, v in over.items()}
            for leg, over in strategy["legRisk"].items()}
    return out


def premium_of(position):
    """What an open trade holds of the balance: its premium - or, for a stock bought on MTF
    (mtf_swing.py), only the own money in it; the broker lends the rest."""
    own = ((getattr(position, "context", None) or {}).get("cash") or {}).get("ownMoney")
    return position.entry * position.qty if own is None else own


class Ledger:
    def __init__(self, capital, lot_step=None, fixed=False):
        self.capital = float(capital)
        self.balance = self.capital
        # Fixed capital (2026-12-06): profits are not traded with - what a trade may use is the
        # starting capital at most, however high the balance has run (a loss still shrinks it).
        self.fixed = bool(fixed)
        self.lot_step = float(lot_step) if lot_step else None
        self.lots = self._lots_for(self.capital)
        self.peak = self.capital
        self.low = self.capital
        self.max_drawdown = 0.0          # rupees, <= 0
        self.max_drawdown_pct = 0.0      # percent of the peak it fell from, <= 0
        self.skipped = 0
        self.days = []
        self._day = None

    # ---- the size ----
    def _lots_for(self, balance):
        if self.lot_step is None:
            return 1
        return max(1, int(balance / ACCOUNT_MULTIPLE // self.lot_step))

    def lots_now(self):
        """The lots the next trade is sized at: one per lot step of the usable half of the
        balance, never fewer than already reached. Always 1 without a lot step."""
        self.lots = max(self.lots, self._lots_for(self.balance))
        return self.lots

    # ---- the day ----
    def start_day(self, day):
        self._day = {"date": str(day), "open": round(self.balance, 2), "pnl": 0.0, "charges": 0.0,
                     "trades": 0, "skipped": 0}

    def end_day(self):
        if self._day is None:
            return
        self._day["close"] = round(self.balance, 2)
        self._day["lots"] = self.lots
        self._day["pnl"] = round(self._day["pnl"], 2)
        self._day["charges"] = round(self._day["charges"], 2)
        self.days.append(self._day)
        self._day = None

    # ---- trades ----
    def account(self):
        """The money in the account: the balance, or with fixed capital no more than the capital."""
        return min(self.balance, self.capital) if self.fixed else self.balance

    def trading_capital(self):
        """The money trades may use: half the account - the other half is the M2M reserve."""
        return self.account() / ACCOUNT_MULTIPLE

    def free(self, open_positions):
        """What a new trade can use: the trading capital less the premium in open trades."""
        return self.trading_capital() - sum(premium_of(p) for p in open_positions)

    def fits(self, open_positions, position):
        return self.balance > 0 and premium_of(position) <= self.free(open_positions) + 1e-9

    def skip(self):
        self.skipped += 1
        if self._day is not None:
            self._day["skipped"] += 1

    def close(self, position):
        """Books a closed trade: profit less charges into the balance."""
        if position.profit is None or "ledger" in position.context:
            return
        cost = charges.of_position(position)
        self.balance += position.profit - cost
        if self._day is not None:
            self._day["pnl"] += position.profit
            self._day["charges"] += cost
            self._day["trades"] += 1
        self.peak = max(self.peak, self.balance)
        self.low = min(self.low, self.balance)
        fall = self.balance - self.peak
        if fall < self.max_drawdown:
            self.max_drawdown = fall
        if self.peak > 0:
            self.max_drawdown_pct = min(self.max_drawdown_pct, fall / self.peak * 100)
        position.context["ledger"] = {"balanceAfter": round(self.balance, 2), "charges": round(cost, 2)}

    # ---- the record ----
    def report(self):
        # Read on the balance less the top-ups paid in so far, so a deposit never ends a fall.
        longest, run, peak, paid = 0, 0, self.capital, 0.0
        for day in self.days:
            paid += day.get("deposit", 0.0)
            close = day["close"] - paid
            peak = max(peak, close)
            run = run + 1 if close < peak - 1e-9 else 0
            longest = max(longest, run)
        out = {
            "capital": round(self.capital, 2),
            "accountMultiple": ACCOUNT_MULTIPLE,
            "final": round(self.balance, 2),
            "peak": round(self.peak, 2),
            "low": round(self.low, 2),
            "maxDrawdown": round(self.max_drawdown, 2),
            "maxDrawdownPct": round(self.max_drawdown_pct, 2),
            "longestUnderwaterDays": longest,
            "skipped": self.skipped,
            "fixedCapital": self.fixed,
            "lotStepRupees": self.lot_step,
            "lots": self.lots,
            "days": self.days,
        }
        return out
