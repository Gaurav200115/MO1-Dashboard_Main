"""The score: four points, plus net GEX as context. Pure functions - no network, no files.

  1  OI wall      the highest call-OI or put-OI strike is within WALL_MAX_PCT of spot
  2  compression  the last 30-60 minutes' range is tighter than the morning's average range
  3  IV coil      ATM IV is off its low of the day although time is running out
  4  trigger      spot leaves its 15-minute range towards the wall AND the wall's OI falls since the
                  last poll (short covering) AND the wall trades faster than usual

Two things follow from polling every 5 minutes, and both matter for reaching 4:
  - Points 2 and 4 measure the quiet range on the minutes BEFORE this poll's 5 minutes. Otherwise the
    breakout itself would widen the range and take point 2 away just when point 4 arrives.
  - "Change in OI" is since the last poll, not since yesterday: on expiry day the change since
    yesterday can stay positive all afternoon while the writers are already running.

A call wall can only be broken upwards and a put wall downwards. Each side is scored on its own; the
better one is the score.
"""
import datetime as dt
from dataclasses import dataclass, field

from . import greeks
from .config import EXPIRY_CLOSE, IST

SIDES = {"CE": "UP", "PE": "DOWN"}
VOLUME_LOOKBACK = 6             # polls: the 30 minutes before, at 5 minutes a poll
MIN_VOLUME_POLLS = 3
MAX_GAP_POLLS = 2.5             # an OI change across a longer hole than this is not read


@dataclass
class Past:
    """One earlier poll of today: what the comparisons need."""
    at: dt.datetime
    spot: float
    atm_iv: float
    legs: dict                  # (strike, "CE" / "PE") -> (OI, volume so far)


@dataclass
class Wall:
    side: str                   # CE: a call wall. PE: a put wall
    strike: float
    oi: float
    distance_pct: float         # from spot, always positive
    near: bool = False
    broke: bool = False         # spot left its 15-minute range towards this wall
    oi_change_pct: float = None     # since the last poll
    volume_x: float = None          # speed since the last poll / average speed of the 30 minutes before
    trigger: bool = False

    @property
    def direction(self):
        return SIDES[self.side]


@dataclass
class Reading:
    symbol: str
    expiry: dt.date
    at: dt.datetime
    spot: float
    lot_size: int
    minutes_left: float
    break_minutes: int
    atm_strike: float = None
    atm_iv: float = None            # %, ours (greeks.py)
    atm_iv_api: float = None        # %, the broker's
    atm_gamma: float = None
    atm_gamma_api: float = None
    straddle: float = None
    atm_call: float = None
    atm_put: float = None
    iv_low: float = None
    iv_bounce_pct: float = None
    range_recent: float = None
    range_morning: float = None
    break_high: float = None
    break_low: float = None
    call_gex: float = None
    put_gex: float = None
    net_gex: float = None
    flip: float = None
    call_wall: Wall = None
    put_wall: Wall = None
    compression: bool = False
    coil: bool = False
    wall: Wall = None               # the side the score is about
    score: int = 0
    notes: list = field(default_factory=list)

    @property
    def points(self):
        w = self.wall
        return {"wall": bool(w and w.near), "compression": self.compression, "coil": self.coil,
                "trigger": bool(w and w.trigger)}

    @property
    def regime(self):
        if self.net_gex is None:
            return "unknown"
        return "LONG gamma" if self.net_gex >= 0 else "SHORT gamma"


def biggest_wall(chain, side):
    """The strike with the most OI on one side of the chain; the one nearer spot when two are equal."""
    rows = [(pair[side].oi, -abs(k - chain.spot), k) for k, pair in chain.strikes.items() if pair[side].oi > 0]
    if not rows:
        return None
    oi, _, strike = max(rows)
    return Wall(side, strike, oi, abs(strike - chain.spot) / chain.spot * 100)


def bar_range(bars, start, end):
    """(high, low) of the bars starting in [start, end); None when under 80% of the minutes are there.
    `bars` may be minutes or the polls' own spots (5 minutes apart): each says how long it is."""
    inside = [b for b in bars if start <= b[0] < end]
    minutes = (end - start).total_seconds() / 60
    if not inside or sum(b[5] if len(b) > 5 else 1 for b in inside) < 0.8 * minutes:
        return None
    return max(b[2] for b in inside), min(b[3] for b in inside)


def morning_range(bars, day, settings):
    """Average high-low range of the morning's blocks, each as long as the compression window."""
    size = dt.timedelta(minutes=settings.compression_minutes)
    start = dt.datetime.combine(day, settings.morning_start, IST)
    end = dt.datetime.combine(day, settings.morning_end, IST)
    found = []
    while start + size <= end:
        got = bar_range(bars, start, start + size)
        if got:
            found.append(got[0] - got[1])
        start += size
    return sum(found) / len(found) if found else None


def option_side(r, chain, settings):
    """IV, gamma and GEX, written onto the reading."""
    t = greeks.years(r.minutes_left)
    pairs = [(k, p["CE"].price, p["PE"].price) for k, p in chain.strikes.items()]
    forward = greeks.synthetic_forward(pairs, chain.spot, t)

    priced = [k for k, call, put in pairs if call and put]
    if not priced:
        r.notes.append("no strike has both a call and a put price")
        return
    r.atm_strike = atm = min(priced, key=lambda k: (abs(k - chain.spot), k))
    call, put = chain.strikes[atm]["CE"], chain.strikes[atm]["PE"]
    r.atm_call, r.atm_put, r.straddle = call.price, put.price, call.price + put.price
    ivs = [v for v in (greeks.implied_vol("CE", call.price, forward, atm, t),
                       greeks.implied_vol("PE", put.price, forward, atm, t)) if v]
    api = [v for v in (call.iv, put.iv) if v]
    r.atm_iv_api = sum(api) / len(api) if api else None
    api = [v for v in (call.gamma, put.gamma) if v]
    r.atm_gamma_api = sum(api) / len(api) if api else None
    if not ivs:
        r.notes.append("the ATM price holds no time value, so there is no IV")
        return
    atm_vol = sum(ivs) / len(ivs)
    r.atm_iv = atm_vol * 100
    use_api = settings.gamma_source == "api"
    r.atm_gamma = r.atm_gamma_api if use_api and r.atm_gamma_api else greeks.gamma(chain.spot, atm, t, atm_vol)

    rows, broker = [], {}
    for k, pair in chain.strikes.items():
        if pair["CE"].oi <= 0 and pair["PE"].oi <= 0:
            continue
        side = "PE" if k < forward else "CE"            # the out-of-the-money one is all time value
        iv = greeks.implied_vol(side, pair[side].price, forward, k, t) or atm_vol
        rows.append((k, iv, pair["CE"].oi, pair["PE"].oi))
        broker[k] = pair[side].gamma
    r.call_gex, r.put_gex, r.net_gex = greeks.net_gex(rows, chain.spot, t)
    if use_api and any(broker.values()):
        r.call_gex, r.put_gex = (sum(greeks.gex_crore(chain.spot, broker[row[0]] or 0.0, row[i]) for row in rows)
                                 for i in (2, 3))
        r.net_gex = r.call_gex - r.put_gex
    r.flip = greeks.flip_level(rows, chain.spot, t)


def unwinding(wall, chain, at, history, settings):
    """The wall strike's OI change and volume speed since the last poll, written onto the wall."""
    key = (wall.strike, wall.side)
    past = [p for p in history if key in p.legs]
    if not past or past[-1] is not history[-1]:
        return "the wall strike was not in the last poll"
    last = past[-1]
    minutes = (at - last.at).total_seconds() / 60
    if not 0 < minutes <= MAX_GAP_POLLS * settings.poll_minutes:
        return f"the last poll was {minutes:.0f} minutes ago"
    now = chain.strikes[wall.strike][wall.side]
    if last.legs[key][0] > 0:
        wall.oi_change_pct = (now.oi / last.legs[key][0] - 1) * 100
    speeds = []
    for a, b in zip(past, past[1:]):
        gap, traded = (b.at - a.at).total_seconds() / 60, b.legs[key][1] - a.legs[key][1]
        if 0 < gap <= MAX_GAP_POLLS * settings.poll_minutes and traded >= 0:
            speeds.append(traded / gap)
    speeds = speeds[-VOLUME_LOOKBACK:]
    traded = now.volume - last.legs[key][1]
    if len(speeds) < MIN_VOLUME_POLLS or traded < 0:
        return "too few polls yet for the wall's usual volume"
    usual = sum(speeds) / len(speeds)
    if usual > 0:
        wall.volume_x = traded / minutes / usual
    return None


def read(chain, bars, history, settings):
    """Everything about one poll. `bars` = today's minutes [(start, o, h, l, c)]; `history` = today's
    earlier polls [Past], oldest first."""
    at = chain.at
    close = dt.datetime.combine(chain.expiry, EXPIRY_CLOSE, IST)
    r = Reading(chain.symbol, chain.expiry, at, chain.spot, chain.lot_size,
                max(0.0, (close - at).total_seconds() / 60), settings.break_minutes)
    option_side(r, chain, settings)

    # The minutes before this poll's own 5, cut to the whole minute the poll falls in.
    quiet_end = at.replace(second=0, microsecond=0) - dt.timedelta(minutes=settings.poll_minutes)
    recent = bar_range(bars, quiet_end - dt.timedelta(minutes=settings.compression_minutes), quiet_end)
    r.range_morning = morning_range(bars, at.date(), settings)
    if recent:
        r.range_recent = recent[0] - recent[1]
    if r.range_recent is None or r.range_morning is None:
        r.notes.append("not enough minutes for the compression check")
    else:
        r.compression = r.range_recent < settings.compression_ratio * r.range_morning

    if r.atm_iv:
        r.iv_low = min([p.atm_iv for p in history if p.atm_iv] + [r.atm_iv])
        r.iv_bounce_pct = (r.atm_iv / r.iv_low - 1) * 100
        r.coil = r.iv_bounce_pct >= settings.iv_bounce_pct

    box = bar_range(bars, quiet_end - dt.timedelta(minutes=settings.break_minutes), quiet_end)
    if box:
        r.break_high, r.break_low = box
    else:
        r.notes.append("not enough minutes for the breakout range")
    for side in SIDES:
        wall = biggest_wall(chain, side)
        if wall is None:
            continue
        wall.near = wall.distance_pct <= settings.wall_max_pct
        why = unwinding(wall, chain, at, history, settings)
        if why:
            r.notes.append(f"{side} wall: {why}")
        if box:
            middle = (box[0] + box[1]) / 2
            wall.broke = (chain.spot > box[0] and wall.strike >= middle if side == "CE"
                          else chain.spot < box[1] and wall.strike <= middle)
        wall.trigger = (wall.broke
                        and wall.oi_change_pct is not None and wall.oi_change_pct < 0
                        and wall.oi_change_pct <= -settings.unwind_min_pct
                        and wall.volume_x is not None and wall.volume_x >= settings.volume_multiple)
        if side == "CE":
            r.call_wall = wall
        else:
            r.put_wall = wall
    walls = [w for w in (r.call_wall, r.put_wall) if w]
    if walls:
        r.wall = max(walls, key=lambda w: (w.near + w.trigger, w.trigger, -w.distance_pct))
    r.score = sum(r.points.values())
    return r


def past_of(chain, reading):
    return Past(chain.at, chain.spot, reading.atm_iv,
                {(k, side): (q.oi, q.volume) for k, pair in chain.strikes.items() for side, q in pair.items()})
