"""Settings. Everything comes from .env (see .env.example); secrets are never printed.

Two folders, like the market-data downloader:
  code  - this package, in the MO1 repo
  data  - GAMMA_DATA_DIR (on the VPS /opt/gamma-alert): .env, the token, the SQLite log. Never in git.
"""
import datetime as dt
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
MARKET_OPEN, EXPIRY_CLOSE = dt.time(9, 15), dt.time(15, 30)     # an expiring index option stops at 15:30
WEEKDAYS = ("MON", "TUE", "WED", "THU", "FRI")

# symbol -> [(first expiry it applies to, lot size)]. BSE: 25 from the January 2027 expiries.
LOTS = {"NIFTY": [(dt.date.min, 65)],
        "SENSEX": [(dt.date.min, 20), (dt.date(2027, 1, 1), 25)]}
EXPIRY_DAYS = {"NIFTY": "TUE", "SENSEX": "THU"}


class ConfigError(Exception):
    """A setting that cannot work. The message names the setting, never a secret's value."""


def parse_env(path):
    env = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        m = re.match(r"^\s*(?:export\s+)?([A-Za-z_]\w*)\s*=\s*(.*?)\s*$", line)
        if m:
            v = m.group(2)
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            env[m.group(1)] = v
    return env


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    env: dict = field(repr=False)               # secrets live here; repr=False keeps them out of any print
    provider: str
    symbols: tuple
    expiry_mode: str
    expiry_days: dict
    lot_override: dict
    baseline_start: object                      # dt.time, or None for no morning snapshots
    alert_start: dt.time
    alert_end: dt.time
    poll_minutes: int
    wall_max_pct: float
    compression_minutes: int
    compression_ratio: float
    morning_start: dt.time
    morning_end: dt.time
    iv_bounce_pct: float
    break_minutes: int
    unwind_min_pct: float
    volume_multiple: float
    gamma_source: str
    watch_cooldown: int
    blast_cooldown: int
    start_message: bool

    def lot_size(self, symbol, expiry):
        if self.lot_override.get(symbol):
            return self.lot_override[symbol]
        return [lot for since, lot in LOTS[symbol] if since <= expiry][-1]


def load(data_dir=None, overrides=None):
    data_dir = Path(data_dir or os.environ.get("GAMMA_DATA_DIR") or ROOT)
    env = parse_env(data_dir / ".env") if (data_dir / ".env").exists() else {}
    env.update(overrides or {})

    def text(key, default):
        return (env.get(key) or "").strip() or default

    def number(key, default, low, high, kind=float):
        raw = text(key, str(default))
        try:
            value = kind(raw)
        except ValueError:
            raise ConfigError(f"{key} must be a number, not {raw!r}") from None
        if not low <= value <= high:
            raise ConfigError(f"{key} must be between {low} and {high}, not {raw}")
        return value

    def clock(key, default):
        raw = text(key, default)
        try:
            return dt.datetime.strptime(raw, "%H:%M").time()
        except ValueError:
            raise ConfigError(f"{key} must look like 13:30, not {raw!r}") from None

    def choice(key, default, options):
        value = text(key, default).lower()
        if value not in options:
            raise ConfigError(f"{key} must be one of {', '.join(options)}, not {value!r}")
        return value

    symbols = tuple(dict.fromkeys(s.strip().upper() for s in text("SYMBOLS", "NIFTY,SENSEX").split(",") if s.strip()))
    unknown = [s for s in symbols if s not in LOTS]
    if unknown or not symbols:
        raise ConfigError(f"SYMBOLS can hold {', '.join(LOTS)} - not {', '.join(unknown) or 'nothing'}")
    days = {s: text(f"{s}_EXPIRY_DAY", EXPIRY_DAYS[s]).upper()[:3] for s in symbols}
    for s, d in days.items():
        if d not in WEEKDAYS:
            raise ConfigError(f"{s}_EXPIRY_DAY must be one of {', '.join(WEEKDAYS)}")

    out = Settings(
        data_dir=data_dir, env=env, provider=choice("PROVIDER", "dhan", ("dhan", "kite", "mock")),
        symbols=symbols, expiry_mode=choice("EXPIRY_MODE", "auto", ("auto", "weekday")), expiry_days=days,
        lot_override={s: number(f"{s}_LOT", 0, 0, 10000, int) for s in symbols},
        # "" switches the morning snapshots off; a key that is missing altogether means the default
        baseline_start=None if env.get("BASELINE_START", "x").strip() == "" else clock("BASELINE_START", "09:20"),
        alert_start=clock("ALERT_START", "13:30"), alert_end=clock("ALERT_END", "15:20"),
        poll_minutes=number("POLL_MINUTES", 5, 1, 30, int),
        wall_max_pct=number("WALL_MAX_PCT", 1.0, 0.05, 10),
        compression_minutes=number("COMPRESSION_MINUTES", 30, 10, 120, int),
        compression_ratio=number("COMPRESSION_RATIO", 1.0, 0.05, 5),
        morning_start=clock("MORNING_START", "09:15"), morning_end=clock("MORNING_END", "12:15"),
        iv_bounce_pct=number("IV_BOUNCE_PCT", 8, 0.1, 200),
        break_minutes=number("BREAK_MINUTES", 15, 5, 120, int),
        unwind_min_pct=number("UNWIND_MIN_PCT", 2, 0, 100),
        volume_multiple=number("VOLUME_MULTIPLE", 1.5, 0, 100),
        gamma_source=choice("GAMMA_SOURCE", "calc", ("calc", "api")),
        watch_cooldown=number("WATCH_COOLDOWN_MIN", 30, 0, 600, int),
        blast_cooldown=number("BLAST_COOLDOWN_MIN", 30, 0, 600, int),
        start_message=choice("START_MESSAGE", "yes", ("yes", "no")) == "yes")
    if not out.alert_start < out.alert_end < EXPIRY_CLOSE:
        raise ConfigError("ALERT_START must be before ALERT_END, and ALERT_END before 15:30")
    if out.baseline_start and not MARKET_OPEN <= out.baseline_start <= out.alert_start:
        raise ConfigError("BASELINE_START must be between 09:15 and ALERT_START")
    span = (out.morning_end.hour - out.morning_start.hour) * 60 + out.morning_end.minute - out.morning_start.minute
    if span < out.compression_minutes:
        raise ConfigError("MORNING_START to MORNING_END must be at least COMPRESSION_MINUTES long")
    return out
