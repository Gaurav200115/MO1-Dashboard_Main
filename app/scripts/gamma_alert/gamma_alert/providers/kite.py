"""Zerodha Kite Connect v3, over plain HTTP. Kite sends no IV and no Greeks; greeks.py works them out.

Kite allows one /quote call a second FOR THE WHOLE API KEY. If this key also runs the live desk, a
poll here can make one of the desk's quotes wait - one reason Dhan is the default.
"""
import csv
import datetime as dt
import io
import json
from pathlib import Path

import requests

from ..config import IST
from .base import Chain, DataError, Provider, Quote

API = "https://api.kite.trade"
INDEX = {"NIFTY": ("NSE:NIFTY 50", 256265, "NFO"), "SENSEX": ("BSE:SENSEX", 265, "BFO")}
PER_CALL, GAP = 200, 1.1


class Kite(Provider):
    def __init__(self, settings, clock, session=None):
        self.env, self.clock = settings.env, clock
        self.http = session or requests.Session()
        self.contracts, self.last_call = {}, None
        self.oi_units = {}
        if not self.env.get("KITE_API_KEY"):
            raise DataError("KITE_API_KEY is empty in .env")

    def _token(self):
        """Read on every call: the dashboard writes a new session each morning."""
        path = self.env.get("KITE_SESSION_FILE")
        if path:
            try:
                saved = json.loads(Path(path).read_text(encoding="utf-8"))
                if saved["expiresAt"] / 1000 > self.clock.now().timestamp():
                    return saved["accessToken"]
            except (OSError, ValueError, KeyError, TypeError):
                pass
        if self.env.get("KITE_ACCESS_TOKEN"):
            return self.env["KITE_ACCESS_TOKEN"]
        raise DataError("no Kite session today - press Connect Kite on the dashboard, or set KITE_ACCESS_TOKEN")

    def _get(self, path, params=None):
        token = self._token()
        if self.last_call is not None:
            wait = GAP - (self.clock.now() - self.last_call).total_seconds()
            if wait > 0:
                self.clock.sleep(wait)
        self.last_call = self.clock.now()
        try:
            r = self.http.get(f"{API}{path}", params=params, timeout=30, headers={
                "X-Kite-Version": "3", "Authorization": f"token {self.env['KITE_API_KEY']}:{token}"})
        except requests.RequestException as e:
            raise DataError(f"Kite did not answer ({type(e).__name__})") from None
        if r.status_code != 200:
            try:
                why = r.json().get("message", "")
            except (ValueError, AttributeError):
                why = ""
            raise DataError(f"Kite answered HTTP {r.status_code} {why}".strip()[:200])
        return r

    def _load(self, symbol):
        today = self.clock.now().date()
        if self.contracts.get(symbol, (None,))[0] != today:
            rows = csv.DictReader(io.StringIO(self._get(f"/instruments/{INDEX[symbol][2]}").text))
            found = [(dt.date.fromisoformat(r["expiry"]), float(r["strike"]), r["instrument_type"],
                      f"{r['exchange']}:{r['tradingsymbol']}", int(float(r["lot_size"])))
                     for r in rows if r["name"] == symbol and r["instrument_type"] in ("CE", "PE")]
            self.contracts[symbol] = (today, found)
        return self.contracts[symbol][1]

    def expiries(self, symbol):
        return sorted({c[0] for c in self._load(symbol)})

    def chain(self, symbol, expiry, lot_size):
        mine = [c for c in self._load(symbol) if c[0] == expiry]
        if not mine:
            raise DataError(f"Kite lists no {symbol} options for {expiry}")
        index, keys, quotes = INDEX[symbol][0], [c[3] for c in mine], {}
        keys = [index] + keys
        for i in range(0, len(keys), PER_CALL):
            quotes.update(self._get("/quote", [("i", k) for k in keys[i:i + PER_CALL]]).json().get("data") or {})
        spot = float((quotes.get(index) or {}).get("last_price") or 0)
        strikes = {}
        for _, strike, side, key, _ in mine:
            q = quotes.get(key)
            if q:
                depth = q.get("depth") or {}
                best = {s: float(((depth.get(s) or [{}])[0]).get("price") or 0) for s in ("buy", "sell")}
                strikes.setdefault(strike, {"CE": Quote(), "PE": Quote()})[side] = Quote(
                    oi=float(q.get("oi") or 0), volume=float(q.get("volume") or 0),
                    ltp=float(q.get("last_price") or 0), bid=best["buy"], ask=best["sell"])
        if spot <= 0 or not strikes:
            raise DataError(f"Kite sent no {symbol} quotes for {expiry}")
        self.oi_units[symbol] = "shares"
        return Chain(symbol, expiry, self.clock.now(), spot, mine[0][4] or lot_size, strikes)

    def minute_bars(self, symbol, day):
        body = self._get(f"/instruments/historical/{INDEX[symbol][1]}/minute",
                         {"from": f"{day} 09:15:00", "to": f"{day} 15:30:00"}).json()
        out = []
        for c in (body.get("data") or {}).get("candles") or []:
            at = dt.datetime.strptime(c[0], "%Y-%m-%dT%H:%M:%S%z").astimezone(IST)
            out.append((at, float(c[1]), float(c[2]), float(c[3]), float(c[4])))
        return sorted(out)
