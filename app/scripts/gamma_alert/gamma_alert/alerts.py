"""What is sent, when it is not sent again, and the Telegram call.

Plain text on purpose, as the dashboard's own messages: Telegram's formatting modes refuse a whole
message over one stray character.
"""
import datetime as dt
import time

import requests

WATCH, BLAST = "watch", "blast"


# ---------------- may it go out? ----------------

def blocked(reading, store, settings):
    """(kind, None) when an alert is due; (kind, why) when it was already sent; (None, None) under 3."""
    if reading.score < 3:
        return None, None
    day, at, wall = reading.at.date(), reading.at, reading.wall
    blasts = store.sent_alerts(reading.symbol, day, BLAST)
    if reading.score >= 4:
        if any((d, k) == (wall.direction, wall.strike) for _, d, k in blasts):
            return BLAST, "this breakout was already sent today"
        since = _minutes_since(at, [t for t, d, _ in blasts if d == wall.direction])
        if since is not None and since < settings.blast_cooldown:
            return BLAST, f"a {wall.direction} alert went out {since:.0f} min ago"
        return BLAST, None
    since = _minutes_since(at, [t for t, _, _ in blasts])
    if since is not None and since < settings.watch_cooldown:
        return WATCH, f"a blast alert went out {since:.0f} min ago"
    since = _minutes_since(at, [t for t, _, _ in store.sent_alerts(reading.symbol, day, WATCH)])
    if since is not None and since < settings.watch_cooldown:
        return WATCH, f"a watchlist alert went out {since:.0f} min ago"
    return WATCH, None


def _minutes_since(now, times):
    # 5 s of slack: polls land a moment after the minute, not always the same moment
    return (now - max(times) + dt.timedelta(seconds=5)).total_seconds() / 60 if times else None


# ---------------- the words ----------------

def num(x, digits=0):
    return "-" if x is None else f"{x:,.{digits}f}"


def lots(r, oi):
    return f"{oi / r.lot_size:,.0f} lots"


def gex_line(r):
    if r.net_gex is None:
        return "Net GEX: not available"
    kind = "pinning" if r.net_gex >= 0 else "explosive"
    flip = f"flip {num(r.flip)}" if r.flip else "no flip within 2%"
    return (f"Net GEX: {'+' if r.net_gex >= 0 else '-'}₹{abs(r.net_gex):,.0f} Cr per 1% "
            f"= {r.regime} ({kind}), {flip}")


def wall_line(r, w):
    name = "Call" if w.side == "CE" else "Put"
    side = "above" if w.strike >= r.spot else "below"
    return f"{name} wall: {num(w.strike)} ({w.distance_pct:.2f}% {side} spot, {lots(r, w.oi)})"


def iv_line(r):
    return f"ATM IV: {num(r.atm_iv, 1)}% (day's low {num(r.iv_low, 1)}%, up {num(r.iv_bounce_pct)}% from it)"


def points_line(r):
    names = {"wall": "OI wall", "compression": "Tight range", "coil": "IV coil", "trigger": "Break + unwinding"}
    return "\n".join(f"{'✅' if ok else '❌'} {names[k]}" for k, ok in r.points.items())


def watch_text(r):
    near = [w for w in (r.call_wall, r.put_wall) if w and w.near] or [r.wall]
    head = ("already breaking, one point missing" if r.points["trigger"] else "coiled")
    return "\n".join([
        f"👀 WATCHLIST - {r.symbol} {head} (3/4)", f"{r.at:%H:%M} | Spot {num(r.spot, 1)}", "",
        *[wall_line(r, w) for w in near], gex_line(r), iv_line(r),
        f"ATM gamma ({num(r.atm_strike)}): {num(r.atm_gamma, 5)}", "", points_line(r)])


def blast_text(r):
    w = r.wall
    up = w.direction == "UP"
    edge, name = (r.break_high, "high") if up else (r.break_low, "low")
    return "\n".join([
        f"🚨 GAMMA BLAST - {r.symbol} {'UP 🟢 (call side)' if up else 'DOWN 🔴 (put side)'} (4/4)",
        f"{r.at:%H:%M} | Spot {num(r.spot, 1)}, broke the {r.break_minutes}-min {name} {num(edge, 1)}", "",
        wall_line(r, w), f"Wall OI: {w.oi_change_pct:+.1f}% in the last poll, volume {w.volume_x:.1f}x usual",
        f"ATM {num(r.atm_strike)}: call ₹{num(r.atm_call, 1)}, put ₹{num(r.atm_put, 1)}", iv_line(r),
        f"ATM gamma: {num(r.atm_gamma, 5)}", gex_line(r), f"Time left: {r.minutes_left:.0f} min", "",
        "An alert, not an order."])


# ---------------- Telegram ----------------

class Telegram:
    def __init__(self, env, log=print, session=None, pause=time.sleep):
        self.token, self.chat = (env.get(k, "").strip() for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"))
        self.http, self.log, self.pause = session or requests.Session(), log, pause

    def send(self, text):
        """True when Telegram took it. Never raises: the log must go on without it."""
        if not self.token or not self.chat:
            self.log("Telegram is not set up: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are empty in .env")
            return False
        for attempt in (1, 2, 3):
            try:
                r = self.http.post(f"https://api.telegram.org/bot{self.token}/sendMessage", timeout=10,
                                   json={"chat_id": self.chat, "text": text[:4096],
                                         "disable_web_page_preview": True})
                if r.status_code == 200:
                    return True
                try:
                    why = f"HTTP {r.status_code}: {r.json().get('description', '')}"
                except (ValueError, AttributeError):
                    why = f"HTTP {r.status_code}"
                retry = r.status_code == 429 or r.status_code >= 500
            except requests.RequestException as e:
                why, retry = type(e).__name__, True         # its text would quote the URL, token included
            if not retry or attempt == 3:
                self.log(f"Telegram did not take the message ({why})")
                return False
            self.pause(2 * attempt)


class Printer:
    """Stands in for Telegram on a replay."""

    def __init__(self, log=print):
        self.log, self.sent = log, []

    def send(self, text):
        self.sent.append(text)
        self.log("\n--- Telegram would get ---\n" + text + "\n--------------------------\n")
        return True
