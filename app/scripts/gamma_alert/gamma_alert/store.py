"""The SQLite log: every poll, kept for later backtests, and the memory a restart picks up from.

  snapshots  one row a poll: every number the score used, and the score
  strikes    one row a strike a poll (within STORE_PCT of spot, and the walls): OI, volume, prices, IV
  minutes    the index's 1-minute candles
  alerts     every alert, and whether Telegram took it
"""
import csv
import datetime as dt
import sqlite3
from pathlib import Path

from .signals import Past

STORE_PCT = 4.0
SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
  day TEXT, at TEXT, symbol TEXT, expiry TEXT, scored INTEGER, spot REAL, lot_size INTEGER, minutes_left REAL,
  atm_strike REAL, atm_call REAL, atm_put REAL, straddle REAL, atm_iv REAL, atm_iv_api REAL, iv_low REAL,
  iv_bounce_pct REAL, atm_gamma REAL, atm_gamma_api REAL, call_gex_cr REAL, put_gex_cr REAL, net_gex_cr REAL,
  flip REAL, regime TEXT, range_recent REAL, range_morning REAL, break_high REAL, break_low REAL,
  call_wall REAL, call_wall_oi REAL, call_wall_dist_pct REAL, call_wall_oi_chg_pct REAL, call_wall_vol_x REAL,
  put_wall REAL, put_wall_oi REAL, put_wall_dist_pct REAL, put_wall_oi_chg_pct REAL, put_wall_vol_x REAL,
  p_wall INTEGER, p_compression INTEGER, p_coil INTEGER, p_trigger INTEGER, score INTEGER,
  direction TEXT, wall_strike REAL, notes TEXT, PRIMARY KEY (symbol, at));
CREATE TABLE IF NOT EXISTS strikes (
  day TEXT, at TEXT, symbol TEXT, strike REAL,
  ce_oi REAL, ce_prev_oi REAL, ce_volume REAL, ce_ltp REAL, ce_bid REAL, ce_ask REAL, ce_iv_api REAL,
  pe_oi REAL, pe_prev_oi REAL, pe_volume REAL, pe_ltp REAL, pe_bid REAL, pe_ask REAL, pe_iv_api REAL,
  PRIMARY KEY (symbol, at, strike)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS minutes (
  day TEXT, at TEXT, symbol TEXT, open REAL, high REAL, low REAL, close REAL,
  PRIMARY KEY (symbol, at)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY, day TEXT, at TEXT, symbol TEXT, kind TEXT, direction TEXT, strike REAL,
  score INTEGER, sent INTEGER, text TEXT);
CREATE INDEX IF NOT EXISTS alerts_day ON alerts (day, symbol, kind);
"""


class Store:
    def __init__(self, path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    def _insert(self, table, row):
        self.db.execute(f"INSERT OR REPLACE INTO {table} ({', '.join(row)}) "
                        f"VALUES ({', '.join('?' * len(row))})", list(row.values()))

    def save(self, chain, r, bars, scored):
        day, at = r.at.date().isoformat(), r.at.isoformat(timespec="seconds")
        row = {"day": day, "at": at, "symbol": r.symbol, "expiry": r.expiry.isoformat(), "scored": int(scored),
               "spot": r.spot, "lot_size": r.lot_size, "minutes_left": r.minutes_left}
        row.update({k: getattr(r, k) for k in (
            "atm_strike", "atm_call", "atm_put", "straddle", "atm_iv", "atm_iv_api", "iv_low", "iv_bounce_pct",
            "atm_gamma", "atm_gamma_api", "flip", "regime", "range_recent", "range_morning", "break_high",
            "break_low", "score")})
        row.update(call_gex_cr=r.call_gex, put_gex_cr=r.put_gex, net_gex_cr=r.net_gex,
                   direction=r.wall.direction if r.wall else None, wall_strike=r.wall.strike if r.wall else None,
                   notes="; ".join(r.notes), **{f"p_{k}": int(v) for k, v in r.points.items()})
        for name, w in (("call_wall", r.call_wall), ("put_wall", r.put_wall)):
            if w:
                row.update({name: w.strike, f"{name}_oi": w.oi, f"{name}_dist_pct": w.distance_pct,
                            f"{name}_oi_chg_pct": w.oi_change_pct, f"{name}_vol_x": w.volume_x})
        walls = {w.strike for w in (r.call_wall, r.put_wall) if w}
        with self.db:
            self._insert("snapshots", row)
            for k, pair in chain.strikes.items():
                if k in walls or abs(k - chain.spot) <= STORE_PCT / 100 * chain.spot:
                    out = {"day": day, "at": at, "symbol": r.symbol, "strike": k}
                    for side in ("CE", "PE"):
                        q, s = pair[side], side.lower()
                        out.update({f"{s}_oi": q.oi, f"{s}_prev_oi": q.prev_oi, f"{s}_volume": q.volume,
                                    f"{s}_ltp": q.ltp, f"{s}_bid": q.bid, f"{s}_ask": q.ask, f"{s}_iv_api": q.iv})
                    self._insert("strikes", out)
            self.db.executemany("INSERT OR REPLACE INTO minutes VALUES (?, ?, ?, ?, ?, ?, ?)",
                                [(day, b[0].isoformat(timespec="seconds"), r.symbol, *b[1:5]) for b in bars])

    def history(self, symbol, day):
        """Today's polls so far, for a start in the middle of the day."""
        legs = {}
        for at, k, co, cv, po, pv in self.db.execute(
                "SELECT at, strike, ce_oi, ce_volume, pe_oi, pe_volume FROM strikes WHERE symbol = ? AND day = ?",
                (symbol, day.isoformat())):
            legs.setdefault(at, {}).update({(k, "CE"): (co, cv), (k, "PE"): (po, pv)})
        return [Past(dt.datetime.fromisoformat(at), spot, iv, legs.get(at, {})) for at, spot, iv in self.db.execute(
            "SELECT at, spot, atm_iv FROM snapshots WHERE symbol = ? AND day = ? ORDER BY at",
            (symbol, day.isoformat()))]

    def minutes(self, symbol, day):
        return [(dt.datetime.fromisoformat(r[0]), *r[1:]) for r in self.db.execute(
            "SELECT at, open, high, low, close FROM minutes WHERE symbol = ? AND day = ? ORDER BY at",
            (symbol, day.isoformat()))]

    def add_alert(self, at, symbol, kind, direction, strike, score, sent, text):
        with self.db:
            self._insert("alerts", {"day": at.date().isoformat(), "at": at.isoformat(timespec="seconds"),
                                    "symbol": symbol, "kind": kind, "direction": direction, "strike": strike,
                                    "score": score, "sent": int(sent), "text": text})

    def sent_alerts(self, symbol, day, kind):
        """[(at, direction, strike)] Telegram accepted today."""
        return [(dt.datetime.fromisoformat(at), direction, strike) for at, direction, strike in self.db.execute(
            "SELECT at, direction, strike FROM alerts WHERE symbol = ? AND day = ? AND kind = ? AND sent = 1 "
            "ORDER BY at", (symbol, day.isoformat(), kind))]

    def export(self, folder, day=None):
        """One CSV a table; `day` = that day only. Returns [(path, rows)]."""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        out = []
        for table in ("snapshots", "strikes", "minutes", "alerts"):
            where, args = (" WHERE day = ?", (day.isoformat(),)) if day else ("", ())
            cursor = self.db.execute(f"SELECT * FROM {table}{where} ORDER BY at", args)
            path = folder / f"{table}-{day or 'all'}.csv"
            with path.open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow([c[0] for c in cursor.description])
                n = 0
                for row in cursor:
                    w.writerow(row)
                    n += 1
            out.append((path, n))
        return out
