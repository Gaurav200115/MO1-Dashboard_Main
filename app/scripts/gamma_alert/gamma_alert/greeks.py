"""Option maths on plain `math` (no numpy, no scipy): price, implied volatility, gamma, GEX.

The same method as the dashboard's NIFTY option chain (lib/marketdata/optionMath.ts), so the two show
the same IV: Black-76 on the synthetic future from put-call parity, minutes left to 15:30 over a
365-day year. On that clock an expiry-day IV reads far above India VIX; that is the clock, not fear.
Gamma does not depend on the clock: it uses IV x square root of time, which the option price fixes.
"""
import math

RATE = 0.065
MINUTES_A_YEAR = 365 * 24 * 60


def norm_pdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def norm_cdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2))


def years(minutes_left):
    return max(1.0, minutes_left) / MINUTES_A_YEAR


def black76(side, f, k, t, sigma, r=RATE):
    df = math.exp(-r * t)
    s = sigma * math.sqrt(t)
    if s <= 0:
        return df * max(0.0, f - k if side == "CE" else k - f)
    d1 = math.log(f / k) / s + 0.5 * s
    d2 = d1 - s
    if side == "CE":
        return df * (f * norm_cdf(d1) - k * norm_cdf(d2))
    return df * (k * norm_cdf(-d2) - f * norm_cdf(-d1))


def implied_vol(side, price, f, k, t, r=RATE):
    """The volatility (0.12 = 12%) that gives `price`; None when the price holds no time value."""
    if not price or min(price, f, k, t) <= 0 or price <= black76(side, f, k, t, 0, r) + 1e-9:
        return None
    lo, hi = 1e-4, 10.0
    if price >= black76(side, f, k, t, hi, r):
        return None
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if black76(side, f, k, t, mid, r) > price:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-7:
            break
    return 0.5 * (lo + hi)


def gamma(s, k, t, sigma, r=RATE):
    """How much delta moves for 1 point of spot. The same for the call and the put."""
    v = sigma * math.sqrt(t)
    if v <= 0:
        return 0.0
    d1 = (math.log(s / k) + r * t) / v + 0.5 * v
    return norm_pdf(d1) / (s * v)


def synthetic_forward(pairs, spot, t, n=3, r=RATE):
    """`pairs` = [(strike, call price, put price)]. Median of K + (C - P)e^rT on the n nearest strikes."""
    near = sorted((p for p in pairs if p[1] and p[2]), key=lambda p: abs(p[0] - spot))[:n]
    values = sorted(k + (c - p) * math.exp(r * t) for k, c, p in near)
    return values[len(values) // 2] if values else spot * math.exp(r * t)


def gex_crore(spot, gamma_, oi_shares):
    """Rupees crore of the index that hedging one strike's OI needs for a 1% move."""
    return spot * spot * gamma_ * oi_shares * 0.01 / 1e7


def net_gex(rows, spot, t):
    """(calls, puts, calls - puts) in Rs crore; rows = [(strike, iv, call OI, put OI)], OI in shares."""
    calls = puts = 0.0
    for k, iv, call_oi, put_oi in rows:
        g = gamma(spot, k, t, iv)
        calls += gex_crore(spot, g, call_oi)
        puts += gex_crore(spot, g, put_oi)
    return calls, puts, calls - puts


def flip_level(rows, spot, t, reach=0.02, step=0.0005):
    """The spot nearest to now where net GEX changes sign; None if it does not within `reach`."""
    best, last = None, None
    for i in range(int(round(2 * reach / step)) + 1):
        s = spot * (1 - reach + i * step)
        value = net_gex(rows, s, t)[2]
        if last is not None and value * last[1] < 0:
            level = last[0] + (s - last[0]) * abs(last[1]) / (abs(last[1]) + abs(value))
            if best is None or abs(level - spot) < abs(best - spot):
                best = level
        if value:
            last = (s, value)
    return best
