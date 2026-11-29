"""A stand-in archive for NIFTY's weekly options, shared by the NIFTY backtest tests.

As tests/test_nifty_abc.py: previous session 24300 / 23700, close 24000 -> P 24000,
R1 24229.20 (confirmed at 24250), S1 23770.80 (at 23750); lot 65; ADR 1.107%.
The seed sessions' minutes swing 24010 / 23990, so each 5-minute bar is 20 wide
and NIFTY's 5-min ATR starts at 20.
"""
import datetime as dt

from fake_archive import IST, Result

DAY, PREV = dt.date(2026, 10, 15), dt.date(2026, 10, 14)


def at(day, h, m):
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def p(v):
    return int(round(v * 100))


class NiftyArchive:
    def __init__(self, prices, premium=120.0, expiry=DAY + dt.timedelta(days=5)):
        self.prices = prices
        self.premium = premium
        self.expiry = expiry

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if "FROM trading_calendar" in q:
            return Result([(params[0] - dt.timedelta(days=1),)])
        if "FROM spot_1min" in q and "GROUP BY 1" in q:
            rows = [(PREV - dt.timedelta(days=i), p(24120), p(23880), p(24000)) for i in range(13, 0, -1)]
            return Result(rows + [(PREV, p(24300), p(23700), p(23990))])
        if "max(underlying_paise)" in q:
            return Result([(p(24000),)])
        if "min(expiry_date) FROM fo_bhavcopy" in q:
            return Result([(self.expiry,)])
        if "strike_paise, option_type, open_interest FROM fo_bhavcopy" in q:
            rows = []
            for k in range(23000, 25001, 50):
                call, put = (1000.0, 100.0) if k == 24250 else (100.0, 1000.0) if k == 23750 else (500.0, 500.0)
                rows += [(p(k), "CE", call), (p(k), "PE", put)]
            return Result(rows)
        if "SELECT lot_size FROM fo_bhavcopy" in q:
            return Result([(65,)])
        if "max(open_interest) FROM fo_bhavcopy" in q:
            return Result([(10_000_000.0,)])
        if "open_interest, contracts FROM fo_bhavcopy" in q:
            return Result([(5_000_000.0, 200_000)])
        if "FROM done" in q:
            return Result([(22,)])
        if "FROM corporate_actions" in q:
            return Result([])
        if "FROM liquidity_rank WHERE month" in q:
            return Result([])
        if "min(expiry_date) FROM option_1min" in q:
            return Result([(self.expiry,)])
        if "FROM option_1min" in q:
            _, _, side, _, _ = params
            rows = []
            for minute, spot in sorted(self.prices.items()):
                centre = round(spot / 50) * 50
                for k in range(centre - 250, centre + 251, 50):
                    off = (k - centre) // 50
                    v = max(0.05, self.premium - off * 20 * (1 if side == "CE" else -1))
                    rows.append((minute, p(k), off, p(v), p(v), p(v), p(v), 50_000, p(spot)))
            return Result(rows)
        if "FROM spot_1min" in q and "symbol = ANY" in q:
            return Result([("NIFTY", m, p(v), p(v), p(v), p(v), 0) for m, v in sorted(self.prices.items())])
        if "high_paise, low_paise, close_paise FROM spot_1min" in q:
            _, start, end = params
            rows, d = [], start.date()
            while d < end.date():
                for i in range(375):
                    hi, lo = (24010, 24000) if i % 5 == 0 else (24000, 23990) if i % 5 == 4 else (24000, 24000)
                    rows.append((at(d, 9, 15) + dt.timedelta(minutes=i), p(hi), p(lo), p(24000)))
                d += dt.timedelta(days=1)
            return Result(rows)
        if "FROM spot_1min" in q:
            _, start, end = params
            rows, d = [], start.date()
            while d < end.date():
                rows += [(at(d, 9, 15) + dt.timedelta(minutes=i), p(24000)) for i in range(375)]
                d += dt.timedelta(days=1)
            return Result(rows)
        raise AssertionError("unexpected query: " + q[:140])


def path(spec):
    out = {}
    for first, last, price in spec:
        for m in range(first, last + 1):
            out[at(DAY, 9, m)] = float(price)
    return out
