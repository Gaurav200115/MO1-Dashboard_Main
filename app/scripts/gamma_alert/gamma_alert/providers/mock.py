"""A recorded or made-up day from a JSON file, for testing without a broker:

  {"symbol": "NIFTY", "expiry": "2026-12-29", "lot_size": 65,
   "minute_bars": [["09:15", open, high, low, close], ...],
   "snapshots": [{"time": "13:30", "spot": 25012.4,
                  "strikes": {"25000": {"ce": [oi, volume, ltp, bid, ask], "pe": [...]}}}, ...]}

OI and volume are in shares; volume is the day's running total. The clock decides what is visible: a
poll at 13:30 sees only what the file has up to then.
"""
import datetime as dt
import json
from pathlib import Path

from ..config import IST
from .base import Chain, DataError, Provider, Quote


class Mock(Provider):
    def __init__(self, path, clock):
        try:
            self.data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise DataError(f"cannot read the mock file {path}: {type(e).__name__}") from None
        self.clock = clock
        self.expiry = dt.date.fromisoformat(self.data["expiry"])
        self.oi_units = {self.data["symbol"]: "shares"}

    def _at(self, text):
        return dt.datetime.combine(self.expiry, dt.datetime.strptime(text, "%H:%M").time(), IST)

    def first(self):
        """When the file's first snapshot was taken."""
        return self._at(self.data["snapshots"][0]["time"])

    def expiries(self, symbol):
        return [self.expiry] if symbol == self.data["symbol"] else []

    def chain(self, symbol, expiry, lot_size):
        now = self.clock.now()
        seen = [s for s in self.data["snapshots"] if self._at(s["time"]) <= now]
        if symbol != self.data["symbol"] or not seen:
            raise DataError(f"the mock file has no {symbol} snapshot yet")
        snap = seen[-1]
        strikes = {float(k): {side.upper(): Quote(*(float(x) for x in legs[side])) for side in ("ce", "pe")}
                   for k, legs in snap["strikes"].items()}
        return Chain(symbol, expiry, now, float(snap["spot"]), int(self.data.get("lot_size") or lot_size), strikes)

    def minute_bars(self, symbol, day):
        now = self.clock.now()
        return [(self._at(b[0]), *(float(x) for x in b[1:])) for b in self.data["minute_bars"]
                if self._at(b[0]) < now] if day == self.expiry else []
