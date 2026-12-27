"""One expiry day, from 09:15 to the last poll. Started by a systemd timer every weekday; on a day
that is nobody's expiry it says so and ends."""
import datetime as dt
import time

from . import alerts, signals
from .config import IST, MARKET_OPEN, WEEKDAYS
from .providers.base import DataError

AFTER_THE_MINUTE = 5            # seconds past the mark, so the last 1-minute candle is complete
TRIES, TRY_GAP = 3, 10
FAILED_POLLS_TO_TELL = 2
EXPIRY_TRIES, EXPIRY_GAP = 10, 60


class Clock:
    def now(self):
        return dt.datetime.now(IST)

    def sleep(self, seconds):
        time.sleep(max(0.0, seconds))


class SimClock:
    """Jumps instead of waiting: replays and tests."""

    def __init__(self, start):
        self.t = start

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += dt.timedelta(seconds=max(0.0, seconds))


def poll_times(day, settings):
    """[(when, scored)]: the morning's stored-only polls, then the scored ones."""
    def at(t):
        return dt.datetime.combine(day, t, IST)
    step, out = dt.timedelta(minutes=settings.poll_minutes), []
    t, last = at(settings.alert_start), at(settings.alert_end)
    while t <= last:
        out.append((t, True))
        t += step
    if settings.baseline_start:
        t = at(settings.alert_start) - step
        while t >= at(settings.baseline_start):
            out.insert(0, (t, False))
            t -= step
    return out


def expiring_today(settings, provider, clock, log):
    """The symbols whose options expire today."""
    day, out = clock.now().date(), []
    for symbol in settings.symbols:
        by_day = day.weekday() < 5 and WEEKDAYS[day.weekday()] == settings.expiry_days[symbol]
        if settings.expiry_mode == "weekday":
            if by_day:
                out.append(symbol)
            continue
        for attempt in range(1, EXPIRY_TRIES + 1):
            try:
                if day in provider.expiries(symbol):
                    out.append(symbol)
                break
            except DataError as e:
                log(f"{symbol}: cannot read the expiry list ({e})")
                if attempt == EXPIRY_TRIES:
                    log(f"{symbol}: going by the weekday instead: {'expiry' if by_day else 'no expiry'} today")
                    if by_day:
                        out.append(symbol)
                else:
                    clock.sleep(EXPIRY_GAP)
    return out


class Watch:
    """One symbol's day."""

    def __init__(self, symbol, settings, provider, store, telegram, clock, log):
        self.symbol, self.settings, self.provider = symbol, settings, provider
        self.store, self.telegram, self.clock, self.log = store, telegram, clock, log
        self.day = clock.now().date()
        self.lot = settings.lot_size(symbol, self.day)
        self.history = store.history(symbol, self.day)
        self.bars = store.minutes(symbol, self.day)
        self.failed, self.told, self.bars_failed = 0, False, False

    def _bars(self, chain):
        """Today's candles. Where the source has none, the polls' own spots fill the hole, each standing
        for one poll's length."""
        why = None
        try:
            fresh = [b for b in self.provider.minute_bars(self.symbol, self.day)
                     if b[0] + dt.timedelta(minutes=1) <= chain.at]         # complete ones only
            if fresh:
                self.bars = fresh
            else:
                why = "none sent"
        except DataError as e:
            why = str(e)
        step = self.settings.poll_minutes
        if self.bars and chain.at - self.bars[-1][0] <= dt.timedelta(minutes=step + 1):
            self.bars_failed = False                    # enough for the check: it stops at the last poll
            return self.bars
        if not self.bars_failed:
            last = f"the last one is {self.bars[-1][0]:%H:%M}" if self.bars else "none today"
            self.log(f"{self.symbol}: no fresh 1-minute candles ({why or last}) - the polls' own prices fill in")
        self.bars_failed = True
        end = self.bars[-1][0] + dt.timedelta(minutes=1) if self.bars else None
        return self.bars + [(p.at, p.spot, p.spot, p.spot, p.spot, step) for p in self.history
                            if end is None or p.at >= end]

    def poll(self, scored):
        chain = None
        for attempt in range(1, TRIES + 1):
            try:
                chain = self.provider.chain(self.symbol, self.day, self.lot)
                break
            except DataError as e:
                self.log(f"{self.symbol}: {e} (try {attempt} of {TRIES})")
                if attempt < TRIES:
                    self.clock.sleep(TRY_GAP)
        if chain is None:
            self.failed += 1
            if self.failed >= FAILED_POLLS_TO_TELL and not self.told:
                self.told = self.telegram.send(
                    f"⚠️ Gamma alerts: no {self.symbol} data for {self.failed} polls in a row. No alert can "
                    "come until it is back. Log: journalctl -u gamma-alert -n 50")
            return None
        if self.told:
            self.telegram.send(f"✅ Gamma alerts: {self.symbol} data is back.")
        self.failed, self.told = 0, False

        r = signals.read(chain, self._bars(chain), self.history, self.settings)
        self.history.append(signals.past_of(chain, r))
        self.store.save(chain, r, self.bars, scored)
        self.log(line(r, scored))
        if scored:
            self.alert(r)
        return r

    def alert(self, r):
        kind, why = alerts.blocked(r, self.store, self.settings)
        if kind is None:
            return
        if why:
            self.log(f"{self.symbol}: {kind} alert not repeated - {why}")
            return
        text = alerts.blast_text(r) if kind == alerts.BLAST else alerts.watch_text(r)
        sent = self.telegram.send(text)
        self.store.add_alert(r.at, r.symbol, kind, r.wall.direction, r.wall.strike, r.score, sent, text)
        self.log(f"{self.symbol}: {kind} alert {'sent' if sent else 'NOT sent - tried again at the next poll'}")


def line(r, scored):
    """One log line a poll."""
    p = r.points
    head = f"score {r.score}/4 [" + " ".join(f"{k}:{'Y' if v else '-'}" for k, v in p.items()) + "]"
    walls = "/".join(alerts.num(w.strike) if w else "-" for w in (r.call_wall, r.put_wall))
    gex = "-" if r.net_gex is None else f"{r.net_gex:+,.0f} Cr ({r.regime})"
    text = (f"{r.symbol} {r.at:%H:%M} spot {alerts.num(r.spot, 1)} "
            f"{head if scored else 'baseline'} walls {walls} IV {alerts.num(r.atm_iv, 1)} "
            f"gamma {alerts.num(r.atm_gamma, 5)} GEX {gex} flip {alerts.num(r.flip)}")
    return text + (f" | {'; '.join(r.notes)}" if r.notes and scored else "")


def run_day(settings, provider, store, telegram, clock=None, log=print):
    """Returns the readings of the scored polls."""
    clock = clock or Clock()
    now = clock.now()
    times = poll_times(now.date(), settings)
    if now.weekday() >= 5 or now > times[-1][0] + dt.timedelta(minutes=1):
        log("the market is closed or the last poll is over - nothing to do")
        return []
    opening = dt.datetime.combine(now.date(), MARKET_OPEN, IST)
    if now < opening:
        clock.sleep((opening - now).total_seconds())
    symbols = expiring_today(settings, provider, clock, log)
    if not symbols:
        log(f"{now:%a %d %b}: no {' / '.join(settings.symbols)} expiry today")
        return []
    log(f"{now:%a %d %b}: expiry day for {', '.join(symbols)}")
    watches = [Watch(s, settings, provider, store, telegram, clock, log) for s in symbols]
    if settings.start_message and not any(w.history for w in watches):      # not again after a restart
        telegram.send(f"🟢 Gamma alerts on: {', '.join(symbols)} expiry today. Scoring "
                      f"{settings.alert_start:%H:%M} to {settings.alert_end:%H:%M}.")
    out = []
    for when, scored in times:
        due = when + dt.timedelta(seconds=AFTER_THE_MINUTE)
        now = clock.now()
        if now > when + dt.timedelta(minutes=settings.poll_minutes / 2):
            continue                                    # started late, or the last poll overran
        clock.sleep((due - now).total_seconds())
        for w in watches:
            if w.history and w.history[-1].at >= when:
                continue                                # done before a restart
            try:
                r = w.poll(scored)
            except Exception as e:                      # one bad answer must not end the day
                log(f"{w.symbol}: this poll failed - {type(e).__name__}: {e}")
                r = None
            if r is not None and scored:
                out.append(r)
    log("last poll done - ending for today")
    return out
