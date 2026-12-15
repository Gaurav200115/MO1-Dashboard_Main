"""Which stocks get options each month: the OPTION_STOCKS most liquid, ranked point-in-time.

For month M, the ranking uses the RANK_DAYS trading days before M's first trading day (about the
previous month), so it only knows what was known at the time - no look-ahead. Per stock and day,
on the nearest monthly expiry's 7 strikes nearest the price (ATM-3..ATM+3), calls + puts:
  volume   = contracts traded (NSE's count - the same unit in the old and the new file format)
  turnover = NSE's turnover figure, rupees
  ATM OI   = open interest, in lots
Score = the median daily RANK_BY ("volume" or "turnover"); a stock needs median ATM OI >=
MIN_ATM_OI_LOTS to be ranked. Both medians are stored whichever ranks.

The price that decides ATM is NSE's underlying on the option rows (from 2024-07-08); before that the
stock's official close (CM bhavcopy), else its nearest future's close. The lot size likewise comes
from the rows (from 2024-07-08), else from turnover / (contracts x (strike + premium)) - NSE's
turnover is notional, so that is the lot size of the day - else today's lot size.

Stored in liquidity_rank. A month keeps the ranking it was first given, whatever the settings say
later, so the choice for a month never changes under data that is already downloaded; `rule` says
which settings ranked it (empty: before 2026-12-15, the top 100 by turnover).
"""
import statistics

import pandas as pd

from .. import db
from ..config import S
from ..context import say
from .minute import stock_days

BAND = 3          # ATM-3..ATM+3 - the strikes that are actually traded


def _months(days):
    return sorted({d.replace(day=1) for d in days})


def rule():
    return (f"top {S.OPTION_STOCKS} by {S.RANK_BY}, ATM+-{BAND}, ATM OI >= {S.MIN_ATM_OI_LOTS} lots, "
            f"{S.RANK_DAYS} days")


def _day_scores(b, fallback_spot=None):
    """One trading day's bhavcopy rows (OPTSTK, one stock) -> (volume, turnover, atm_oi_shares,
    lot_size or None) or None. `fallback_spot` (paise) when the rows carry no underlying price."""
    b = b[b.expiry_date >= b.trade_date.iloc[0]]
    if b.empty:
        return None
    b = b[b.expiry_date == b.expiry_date.min()]                     # nearest expiry (monthly for stocks)
    spot = b.underlying_paise.dropna()
    s = spot.iloc[0] if not spot.empty else fallback_spot
    if s is None:
        return None
    sides = b.groupby("strike_paise").option_type.nunique()
    ladder = sorted(sides[sides == 2].index)                       # strikes listing both a call and a put
    if not ladder:
        return None
    atm = min(range(len(ladder)), key=lambda i: abs(ladder[i] - s))
    near = set(ladder[max(0, atm - BAND): atm + BAND + 1])
    nb = b[b.strike_paise.isin(near)]
    return (float(nb.contracts.fillna(0).sum()), float(nb.turnover_rs.fillna(0).sum()),
            float(nb.open_interest.fillna(0).sum()), _lot_size(b))


def _lot_size(b):
    """The day's lot size: NSE's, else turnover / (contracts x (strike + premium)) - NSE's option
    turnover is notional, so this is the lot size (measured 2021-11-15 and 2024-07-05/08: 248-250
    for RELIANCE's 250)."""
    size = b.lot_size.dropna()
    if not size.empty:
        return float(size.iloc[0])
    t = b[(b.contracts.fillna(0) > 0) & (b.turnover_rs.fillna(0) > 0) & b.close_paise.notna()]
    if t.empty:
        return None
    per = t.turnover_rs.astype(float) / (t.contracts.astype(float) * (t.strike_paise + t.close_paise) / 100)
    return float(per.median())


def _prices(conn, symbols, a, b):
    """{(symbol, day): paise} - the stock's official close, else its nearest future's close: the
    price for the days whose option rows carry none (before 2024-07-08)."""
    out = {}
    for sym, d, close in conn.execute(
            "SELECT DISTINCT ON (symbol, trade_date) symbol, trade_date, close_paise FROM fo_bhavcopy "
            "WHERE instrument = 'FUTSTK' AND symbol = ANY(%s) AND trade_date BETWEEN %s AND %s "
            "AND expiry_date >= trade_date AND close_paise IS NOT NULL ORDER BY symbol, trade_date, expiry_date",
            (symbols, a, b)):
        out[(sym, d)] = close
    for sym, d, close in conn.execute(
            "SELECT symbol, trade_date, close_paise FROM cm_bhavcopy WHERE series = 'EQ' AND symbol = ANY(%s) "
            "AND trade_date BETWEEN %s AND %s AND close_paise IS NOT NULL", (symbols, a, b)):
        out[(sym, d)] = close
    return out


def run(ctx):
    """Fills ctx.option_days {symbol: [trading days in the stocks' range whose month selected it]}."""
    conn = ctx.conn
    ranked = {m for (m,) in conn.execute("SELECT DISTINCT month FROM liquidity_rank")}
    allday = ctx.all_sessions
    days = stock_days(ctx)
    candidates = sorted(ctx.fno)
    lot = dict(conn.execute("SELECT symbol, lot_size FROM stocks WHERE lot_size IS NOT NULL"))
    score = 0 if S.RANK_BY == "volume" else 1                      # index into the medians below
    how = rule()

    for month in _months(days):
        if month in ranked:
            continue
        first = min(d for d in allday if d >= month)
        before = [d for d in allday if d < first][-S.RANK_DAYS:]
        if len(before) < 5:
            say(f"liquidity: {month:%Y-%m} has only {len(before)} trading days before it on file - not ranked")
            continue
        rows = conn.execute(
            "SELECT trade_date, symbol, expiry_date, strike_paise, option_type, close_paise, contracts, "
            "open_interest, turnover_rs, underlying_paise, lot_size FROM fo_bhavcopy WHERE instrument = 'OPTSTK' "
            "AND symbol = ANY(%s) AND trade_date BETWEEN %s AND %s", (candidates, before[0], before[-1])).fetchall()
        df = pd.DataFrame(rows, columns=["trade_date", "symbol", "expiry_date", "strike_paise", "option_type",
                                         "close_paise", "contracts", "open_interest", "turnover_rs",
                                         "underlying_paise", "lot_size"])
        price = _prices(conn, candidates, before[0], before[-1]) if df.underlying_paise.isna().any() else {}
        by_symbol = dict(tuple(df.groupby("symbol"))) if not df.empty else {}
        out = []
        for sym in candidates:
            g = by_symbol.get(sym, df.iloc[0:0])
            vol, turn, oi_lots = [], [], []
            for d, day in g.groupby("trade_date"):
                sc = _day_scores(day, price.get((sym, d)))
                if sc is None:
                    continue
                lots = sc[3] or lot.get(sym)
                vol.append(sc[0])
                turn.append(sc[1])
                oi_lots.append(sc[2] / lots if lots else 0.0)
            if not turn:
                out.append([month, sym, before[0], before[-1], 0, None, None, None, None, False,
                            "no option data", how])
                continue
            out.append([month, sym, before[0], before[-1], len(turn), round(statistics.median(turn), 2),
                        round(statistics.median(vol), 1), round(statistics.median(oi_lots), 1), None, False, "",
                        how])
        ok = sorted((r for r in out if r[7] is not None and r[7] >= S.MIN_ATM_OI_LOTS),
                    key=lambda r: -(r[6] if score == 0 else r[5]))
        for i, r in enumerate(ok, 1):
            r[8], r[9] = i, i <= S.OPTION_STOCKS
            r[10] = "" if r[9] else f"rank {i}, outside the top {S.OPTION_STOCKS}"
        for r in out:
            if r[7] is not None and r[7] < S.MIN_ATM_OI_LOTS:
                r[10] = f"ATM open interest {r[7]:,.0f} lots, under {S.MIN_ATM_OI_LOTS}"
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO liquidity_rank (month, symbol, ranked_from, ranked_to, days, turnover_median, "
                "volume_median, atm_oi_lots, rank, selected, note, rule) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (month, symbol) DO NOTHING",
                out)
        conn.commit()
        sel = sum(r[9] for r in out)
        low = sum(1 for r in out if r[7] is not None and r[7] < S.MIN_ATM_OI_LOTS)
        say(f"liquidity: {month:%Y-%m} ranked by {S.RANK_BY} on {before[0]} -> {before[-1]}: {sel} stocks "
            f"selected of {len(candidates)}, {low} under the OI floor")

    chosen = {}
    for month, sym in conn.execute("SELECT month, symbol FROM liquidity_rank WHERE selected AND month = ANY(%s)",
                                   (_months(days),)):
        chosen.setdefault(sym, set()).add(month)
    ctx.option_days = {sym: [d for d in days if d.replace(day=1) in months] for sym, months in chosen.items()}
    this_month = max(_months(ctx.sessions))
    ctx.option_stocks_now = sum(1 for m in chosen.values() if this_month in m)
    say(f"liquidity: options for {len(ctx.option_days)} different stocks across {days[0]} -> {days[-1]}, "
        f"{ctx.option_stocks_now} in {this_month:%Y-%m}")
