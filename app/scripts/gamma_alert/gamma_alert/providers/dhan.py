"""DhanHQ v2: option chain, expiry list, 1-minute index candles. Needs the paid Data API.

Token, in this order: the downloader's saved one (DHAN_TOKEN_FILE), our own saved one, a new one by
PIN + TOTP, the one pasted in .env. When Dhan refuses it, the next one that differs is tried. Tokens,
the PIN and the TOTP code are never printed: errors carry Dhan's code and text only.
"""
import datetime as dt
import json
import os
from pathlib import Path

import requests

from ..config import IST
from .base import Chain, DataError, Provider, Quote, to_shares

API = "https://api.dhan.co/v2"
AUTH_URL = "https://auth.dhan.co/app/generateAccessToken"
IDS = {"NIFTY": 13, "SENSEX": 51}               # Dhan's instrument master, segment IDX_I
CHAIN_GAP = 3.2                                 # "One unique request is allowed every 3 seconds"
BAD_TOKEN = ("DH-901", "807", "808", "809")


class Dhan(Provider):
    def __init__(self, settings, clock, session=None):
        self.env, self.clock = settings.env, clock
        self.http = session or requests.Session()
        self.own_file = settings.data_dir / "state" / "dhan_token.json"
        self.token, self.refused = None, set()
        self.last_chain = None
        self.oi_units = {}
        if not self.env.get("DHAN_CLIENT_ID"):
            raise DataError("DHAN_CLIENT_ID is empty in .env")

    # ---- the token ----
    def _saved(self, path):
        try:
            saved = json.loads(Path(path).read_text(encoding="utf-8"))
            expiry = dt.datetime.fromisoformat(saved["expiry"])
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=IST)
            if expiry - self.clock.now() > dt.timedelta(minutes=5):
                return saved["accessToken"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def _generate(self):
        import pyotp
        secret, pin = self.env.get("DHAN_TOTP_SECRET", "").replace(" ", "").upper(), self.env.get("DHAN_PIN")
        try:
            code = pyotp.TOTP(secret).now()
        except (ValueError, TypeError):
            raise DataError("DHAN_TOTP_SECRET in .env is not a TOTP secret (letters A-Z and digits 2-7)") from None
        try:
            r = self.http.post(AUTH_URL, params={"dhanClientId": self.env["DHAN_CLIENT_ID"], "pin": pin,
                                                 "totp": code}, timeout=30)
            body = r.json()
        except (requests.RequestException, ValueError) as e:       # its text can quote the URL, PIN included
            raise DataError(f"the Dhan login did not answer ({type(e).__name__})") from None
        token = body.get("accessToken") if isinstance(body, dict) else None
        if not token:
            why = (body.get("errorMessage") or body.get("message")) if isinstance(body, dict) else None
            raise DataError(f"Dhan refused the PIN / TOTP login: {why or f'HTTP {r.status_code}'}")
        expiry = (self.clock.now() + dt.timedelta(hours=23)).isoformat(timespec="seconds")
        self.own_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.own_file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"accessToken": token, "expiry": expiry}, fh)
        os.replace(tmp, self.own_file)
        return token

    def _next_token(self):
        for path in (self.env.get("DHAN_TOKEN_FILE"), self.own_file):
            token = self._saved(path) if path else None
            if token and token not in self.refused:
                return token
        pasted = self.env.get("DHAN_ACCESS_TOKEN")
        if self.env.get("DHAN_PIN") and self.env.get("DHAN_TOTP_SECRET"):
            return self._generate()
        if pasted and pasted not in self.refused:
            return pasted
        raise DataError("no working Dhan token: set DHAN_PIN and DHAN_TOTP_SECRET (or a fresh "
                        "DHAN_ACCESS_TOKEN) in .env")

    # ---- calls ----
    def _post(self, path, payload):
        for attempt in (1, 2, 3):
            if self.token is None:
                self.token = self._next_token()
            try:
                r = self.http.post(f"{API}{path}", json=payload, timeout=20, headers={
                    "Accept": "application/json", "Content-Type": "application/json",
                    "access-token": self.token, "client-id": self.env["DHAN_CLIENT_ID"]})
            except requests.RequestException as e:
                raise DataError(f"Dhan did not answer ({type(e).__name__})") from None
            try:
                body = r.json()
            except ValueError:
                body = {}
            if r.status_code == 200 and isinstance(body, dict) and body.get("status", "success") == "success":
                return body
            code, text = _error(body)
            if (r.status_code in (401, 403) or code in BAD_TOKEN) and attempt < 3:
                self.refused.add(self.token)
                self.token = None
                continue
            raise DataError(f"Dhan answered HTTP {r.status_code} {code} {text}".strip()[:200])

    def expiries(self, symbol):
        body = self._post("/optionchain/expirylist", {"UnderlyingScrip": IDS[symbol], "UnderlyingSeg": "IDX_I"})
        return sorted(dt.date.fromisoformat(d) for d in body.get("data") or [])

    def chain(self, symbol, expiry, lot_size):
        if self.last_chain is not None:
            wait = CHAIN_GAP - (self.clock.now() - self.last_chain).total_seconds()
            if wait > 0:
                self.clock.sleep(wait)
        self.last_chain = self.clock.now()
        data = self._post("/optionchain", {"UnderlyingScrip": IDS[symbol], "UnderlyingSeg": "IDX_I",
                                           "Expiry": expiry.isoformat()}).get("data") or {}
        spot = float(data.get("last_price") or 0)
        strikes = {float(k): {"CE": _quote(v.get("ce")), "PE": _quote(v.get("pe"))}
                   for k, v in (data.get("oc") or {}).items()}
        if spot <= 0 or not strikes:
            raise DataError(f"Dhan sent an empty {symbol} option chain for {expiry}")
        out = Chain(symbol, expiry, self.clock.now(), spot, lot_size, strikes)
        self.oi_units[symbol] = to_shares(out)
        return out

    def minute_bars(self, symbol, day):
        # the request the market-data downloader uses, measured to work (Dhan's page shows dates only)
        body = self._post("/charts/intraday", {
            "securityId": str(IDS[symbol]), "exchangeSegment": "IDX_I", "instrument": "INDEX", "interval": "1",
            "oi": False, "fromDate": f"{day} 09:00:00", "toDate": f"{day} 15:30:00"})
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        out = []
        for ts, o, h, l, c in zip(*(data.get(k) or [] for k in ("timestamp", "open", "high", "low", "close"))):
            at = dt.datetime.fromtimestamp(int(ts), IST)
            if at.date() == day:
                out.append((at, float(o), float(h), float(l), float(c)))
        return sorted(out)


def _error(body):
    """(code, text) from either of Dhan's two error shapes."""
    if not isinstance(body, dict):
        return "", ""
    if body.get("errorCode"):
        return str(body["errorCode"]), str(body.get("errorMessage") or "")
    inner = body.get("data") if isinstance(body.get("data"), dict) else body.get("remarks")
    if isinstance(inner, dict) and inner:
        code, text = next(iter(inner.items()))
        return str(code), str(text)
    return "", ""


def _quote(leg):
    leg = leg or {}
    gamma, iv = (leg.get("greeks") or {}).get("gamma"), leg.get("implied_volatility")
    return Quote(oi=float(leg.get("oi") or 0), volume=float(leg.get("volume") or 0),
                 ltp=float(leg.get("last_price") or 0), bid=float(leg.get("top_bid_price") or 0),
                 ask=float(leg.get("top_ask_price") or 0), iv=float(iv) if iv else None,
                 gamma=float(gamma) if gamma else None,
                 prev_oi=None if leg.get("previous_oi") is None else float(leg["previous_oi"]))
