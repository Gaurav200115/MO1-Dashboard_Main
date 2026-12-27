"""The one shape every data source is turned into. To add a broker, write one class with these three
methods and name it in providers/__init__.py; nothing else has to change."""
import datetime as dt
from dataclasses import dataclass, field


class DataError(Exception):
    """The data could not be read. The message is safe to log: it never holds a token."""


@dataclass
class Quote:
    oi: float = 0.0                 # shares, never lots
    volume: float = 0.0             # shares traded today so far
    ltp: float = 0.0
    bid: float = 0.0
    ask: float = 0.0
    iv: float = None                # the broker's, in %; None if it sends none
    gamma: float = None             # the broker's
    prev_oi: float = None           # yesterday's closing OI

    @property
    def price(self):
        """The middle of bid and ask when they are close together, else the last trade."""
        if self.bid > 0 and self.ask >= self.bid:
            mid = (self.bid + self.ask) / 2
            if self.ask - self.bid <= max(1.0, 0.10 * mid):
                return mid
        return self.ltp


@dataclass
class Chain:
    symbol: str
    expiry: dt.date
    at: dt.datetime
    spot: float
    lot_size: int
    strikes: dict = field(default_factory=dict)     # strike -> {"CE": Quote, "PE": Quote}


class Provider:
    def expiries(self, symbol):
        """[date], the live expiries, nearest first."""
        raise NotImplementedError

    def chain(self, symbol, expiry, lot_size):
        """Chain, every strike of the expiry."""
        raise NotImplementedError

    def minute_bars(self, symbol, day):
        """[(start, open, high, low, close)] of the index today; [] when the source has none."""
        raise NotImplementedError


def to_shares(chain):
    """Turns a chain whose OI came in lots into shares, and says which it was ("shares" / "lots").

    Dhan's NIFTY OI is in shares (measured), but its docs do not say so for SENSEX. Share counts are
    multiples of the lot size nearly everywhere; lot counts are so only by chance.
    """
    values = [q.oi for pair in chain.strikes.values() for q in pair.values() if q.oi > 0]
    if not values or chain.lot_size <= 1:
        return "shares"
    if sum(1 for v in values if v % chain.lot_size == 0) >= len(values) / 2:
        return "shares"
    for pair in chain.strikes.values():
        for q in pair.values():
            q.oi *= chain.lot_size
            q.volume *= chain.lot_size
            if q.prev_oi is not None:
                q.prev_oi *= chain.lot_size
    return "lots"
