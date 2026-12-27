"""When an alert goes out, and when it is held back as a repeat. Pure functions - no network, no files:
the NIFTY backtest (scripts/backtest, gamma_blast.py) enters on exactly these alerts."""
import datetime as dt

WATCH, BLAST = "watch", "blast"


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
