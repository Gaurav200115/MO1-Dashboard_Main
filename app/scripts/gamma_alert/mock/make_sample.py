"""Writes sample_expiry_day.json: a made-up NIFTY expiry (seed fixed, so always the same file).

A normal morning, a tight afternoon under a 25,100 call wall, IV creeping up from 13:20, and at 14:20 a
break upwards while the wall's writers buy back. Prices are Black-76 on the made-up IV. It shows how the
alerts behave; it says nothing about how often a real day looks like this.

    python mock/make_sample.py
"""
import json
import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gamma_alert import greeks  # noqa: E402

rng = random.Random(20261229)
OPEN, LOT = 9 * 60 + 15, 65
STRIKES = range(24700, 25351, 50)


def clock(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def path():
    """[(minute, open, high, low, close)]"""
    price, out = 24960.0, []
    for m in range(OPEN, 15 * 60 + 30):
        start = price
        if m < 12 * 60 + 15:
            price += rng.gauss(0, 9) + (24990 - price) * 0.03
        elif m < 14 * 60 + 16:
            price += rng.gauss(0, 2.2) + (25030 - price) * 0.12
        elif m < 14 * 60 + 36:
            price += 6.5 + rng.gauss(0, 2)
        else:
            price += rng.gauss(0, 4) + (25150 - price) * 0.08
        wick = abs(rng.gauss(0, 1.5))
        out.append((m, start, max(start, price) + wick, min(start, price) - wick, price))
    return out


def iv(m):
    """Falls to its low at 13:20, creeps up after it, jumps with the break."""
    base = 0.29 - 0.04 * min(1, (m - OPEN) / 245)
    return base + 0.0009 * max(0, m - 13 * 60 - 20) + (0.02 if m >= 14 * 60 + 18 else 0)


def main():
    bars = path()
    close = {m: c for m, _, _, _, c in bars}
    oi = {(k, s): LOT * int(1000 * (70 if s == "ce" else 60) * math.exp(-((k - (25150 if s == "ce" else 24900)) / 160) ** 2) + 9000)
          for k in STRIKES for s in ("ce", "pe")}
    oi[25100, "ce"], oi[24900, "pe"] = LOT * 220000, LOT * 150000
    volume = {key: 0 for key in oi}
    snapshots = []
    for m in range(OPEN + 5, 15 * 60 + 21, 5):
        spot = close[m - 1]
        t = greeks.years(15 * 60 + 30 - m)
        strikes = {}
        for k in STRIKES:
            legs = {}
            for s in ("ce", "pe"):
                running = (k, s) == (25100, "ce") and 14 * 60 + 18 <= m <= 14 * 60 + 40
                oi[k, s] = int(oi[k, s] / LOT * (0.93 if running else 1 + rng.gauss(0.001, 0.004))) * LOT
                volume[k, s] += LOT * int(oi[k, s] / LOT * 0.12 * (3.5 if running else rng.uniform(0.8, 1.2)))
                price = greeks.black76(s.upper(), spot * math.exp(greeks.RATE * t), k, t, iv(m) + abs(k - spot) / spot * 1.5)
                price = max(0.05, round(price * 20) / 20)
                legs[s] = [oi[k, s], volume[k, s], price, max(0.05, round(price - 0.05, 2)), round(price + 0.05, 2)]
            strikes[str(k)] = legs
        if m >= 12 * 60 + 30:                           # a small file: the morning is in the minute bars
            snapshots.append({"time": clock(m), "spot": round(spot, 2), "strikes": strikes})
    out = {"note": "made-up day, see make_sample.py", "symbol": "NIFTY", "expiry": "2026-12-29", "lot_size": LOT,
           "minute_bars": [[clock(m)] + [round(x, 2) for x in rest] for m, *rest in bars], "snapshots": snapshots}
    target = Path(__file__).with_name("sample_expiry_day.json")
    target.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8", newline="\n")
    print(target, f"{target.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
