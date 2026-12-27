"""Every rule with numbers that can be worked out by hand, the two brokers' formats, the Telegram
limits, and a whole day through the runner. No network.

    python tests/test_gamma_alert.py
"""
import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from gamma_alert import alerts, config, greeks, providers, runner, signals  # noqa: E402
from gamma_alert.config import IST  # noqa: E402
from gamma_alert.providers.base import Chain, DataError, Quote, to_shares  # noqa: E402
from gamma_alert.providers.dhan import Dhan  # noqa: E402
from gamma_alert.providers.kite import Kite  # noqa: E402
from gamma_alert.providers.mock import Mock  # noqa: E402
from gamma_alert.store import Store  # noqa: E402

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def near(name, got, want, tol=1e-6):
    check(name, want if got is not None and abs(got - want) <= tol else got, want)


def raises(name, kind, call, text=""):
    try:
        call()
        check(name, "no error", kind.__name__)
    except kind as e:
        check(name, text in str(e), True)


tmp = Path(tempfile.mkdtemp())


def settings(**env):
    return config.load(tmp, {k: str(v) for k, v in env.items()})


DAY = dt.date(2026, 12, 29)             # a Tuesday


def at(h, m, s=0, day=DAY):
    return dt.datetime(day.year, day.month, day.day, h, m, s, tzinfo=IST)


# ---------------- settings ----------------
base = settings()
check("the times asked for", (base.alert_start, base.alert_end, base.poll_minutes), (dt.time(13, 30), dt.time(15, 20), 5))
times = runner.poll_times(DAY, base)
check("23 scored polls, 13:30 to 15:20", (sum(s for _, s in times), times[-1][0]), (23, at(15, 20)))
check("the morning is stored from 09:20", (times[0], len(times)), ((at(9, 20), False), 73))
check("no morning polls when it is switched off", len(runner.poll_times(DAY, settings(BASELINE_START=""))), 23)
check("SENSEX lots: 20, from January 2027 25", (base.lot_size("SENSEX", dt.date(2026, 12, 31)), base.lot_size("SENSEX", dt.date(2027, 1, 7))), (20, 25))
check("a lot size in .env wins", settings(NIFTY_LOT=75).lot_size("NIFTY", DAY), 75)
for bad in ({"SYMBOLS": "BANKEX"}, {"ALERT_END": "15:45"}, {"POLL_MINUTES": "five"}, {"PROVIDER": "nse"}, {"NIFTY_EXPIRY_DAY": "XYZ"}):
    raises(f"refused: {bad}", config.ConfigError, lambda: settings(**bad), next(iter(bad)))
check("no secret in a printed Settings", "s3cret" in repr(settings(TELEGRAM_BOT_TOKEN="s3cret")), False)
env_file = tmp / "x.env"
env_file.write_bytes(b"\xef\xbb\xbfA=1\r\nexport B = \"two words\"\r\n# C=3\r\n")
check(".env saved by Windows is read", config.parse_env(env_file), {"A": "1", "B": "two words"})
example = config.parse_env(HERE / ".env.example")
used = (HERE / "gamma_alert" / "config.py").read_text(encoding="utf-8")
defaults = config.load(tmp, example)
check(".env.example holds the built-in defaults",
      {k: v for k, v in vars(defaults).items() if k != "env"}, {k: v for k, v in vars(base).items() if k != "env"})

# ---------------- the maths ----------------
T = greeks.years(105)
near("textbook call: S 100, K 100, 1 year, 20%, no rate", greeks.black76("CE", 100, 100, 1, 0.2, 0), 7.965567, 1e-5)
near("put-call parity", greeks.black76("CE", 105, 100, 1, 0.2) - greeks.black76("PE", 105, 100, 1, 0.2), 5 * 2.718281828 ** -0.065, 1e-6)
for k, side in ((25000, "CE"), (25100, "CE"), (24850, "PE")):
    near(f"IV comes back: {k} {side}", greeks.implied_vol(side, greeks.black76(side, 25010, k, T, 0.28), 25010, k, T), 0.28, 1e-5)
check("a price without time value has no IV", greeks.implied_vol("CE", 99, 25100, 25000, T), None)
near("gamma = how fast delta moves", greeks.gamma(25000, 25050, T, 0.28, 0),
     (greeks.norm_cdf((greeks.math.log(25000.5 / 25050) / (0.28 * T ** .5)) + 0.14 * T ** .5)
      - greeks.norm_cdf((greeks.math.log(24999.5 / 25050) / (0.28 * T ** .5)) + 0.14 * T ** .5)), 1e-7)
near("a quarter of the time = twice the gamma", greeks.gamma(25000, 25000, T / 4, 0.28, 0) / greeks.gamma(25000, 25000, T, 0.28, 0), 2, 1e-3)
near("GEX by hand: 25,000^2 x 0.00243 x 1.43 crore shares", greeks.gex_crore(25000, 0.00243, 220000 * 65), 21718.125, 1e-3)
# The chain of the explanation (27 Dec): 12% on a trading-minute clock is the same root-time as this.
vol = 0.12 * (105 / (252 * 375)) ** .5 / T ** .5
rows = [(k, vol, c * 65, p * 65) for k, c, p in ((24800, 40000, 110000), (24900, 60000, 130000), (25000, 150000, 140000), (25100, 220000, 50000), (25200, 180000, 20000))]
calls, puts, net = greeks.net_gex(rows, 25000, T)
hand = sum(greeks.gex_crore(25000, greeks.gamma(25000, k, T, vol, 0), c - p) for k, _, c, p in rows)
check("net GEX of the worked example, without interest, is +13,620 Cr", abs(hand - 13620) < 5, True)
check("... and interest moves it by less than 1%", abs(net / hand - 1) < 0.01, True)
flip = greeks.flip_level(rows, 25000, T)
check("its flip level is about 24,955", abs(flip - 24956) < 3, True)
near("net GEX is zero at the flip", greeks.net_gex(rows, flip, T)[2] / net, 0, 0.01)
check("no flip when only calls are open", greeks.flip_level([(25000, vol, 100, 0)], 25000, T), None)
near("the synthetic future reads through carry", greeks.synthetic_forward(
    [(k, greeks.black76("CE", 25033, k, T, .28), greeks.black76("PE", 25033, k, T, .28)) for k in range(24900, 25200, 50)], 25010, T), 25033, 1e-6)

# ---------------- a chain to score ----------------
STRIKES = range(24700, 25351, 50)


def chain(when, spot, iv=0.27, call_wall=(25100, 220000), put_wall=(24900, 150000), volume=None, bump=None):
    t, out = greeks.years(15 * 60 + 30 - when.hour * 60 - when.minute), {}
    for k in STRIKES:
        out[float(k)] = {s: Quote(oi=20000 * 65, volume=1e6, ltp=greeks.black76(s, spot, k, t, iv)) for s in ("CE", "PE")}
    out[call_wall[0]]["CE"].oi, out[put_wall[0]]["PE"].oi = call_wall[1] * 65, put_wall[1] * 65
    for (k, s), v in (volume or {}).items():
        out[k][s].volume = v
    return Chain("NIFTY", DAY, when, spot, 65, out)


def minute_bars(until, morning=60.0, quiet=20.0, centre=25000.0, quiet_from=(12, 15)):
    """Every half hour of the morning ranges `morning` points, the afternoon `quiet`."""
    out, t = [], at(9, 15)
    while t < until:
        half = (morning if t < at(*quiet_from) else quiet) / 2
        out.append((t, centre, centre + half, centre - half, centre))
        t += dt.timedelta(minutes=1)
    return out


def past(when, iv=27.0, call_oi=220000, call_volume=0.0, put_oi=150000, put_volume=0.0, spot=25000.0):
    return signals.Past(when, spot, iv, {(25100.0, "CE"): (call_oi * 65, call_volume), (24900.0, "PE"): (put_oi * 65, put_volume)})


def lead_up(until, iv=27.0, speed=1000.0, **kw):
    """Polls every 5 minutes up to `until`, the walls trading `speed` shares a minute."""
    return [past(until - dt.timedelta(minutes=5 * n), iv, call_volume=1e6 - 5 * n * speed, put_volume=1e6 - 5 * n * speed, **kw) for n in range(8, 0, -1)]


now = at(14, 0, 5)
r = signals.read(chain(now, 25000), minute_bars(at(14, 0)), lead_up(now), base)
check("the walls are the strikes with the most OI", (r.call_wall.strike, r.put_wall.strike), (25100, 24900))
near("0.4% away", r.call_wall.distance_pct, 0.4)
check("a wall nearby and a tight range: 2 points", (r.points, r.score), ({"wall": True, "compression": True, "coil": False, "trigger": False}, 2))
near("ATM IV (the 5 seconds past the minute are not in the made-up price)", r.atm_iv, 27, 0.02)
near("90 minutes left", r.minutes_left, 90, 0.1)
check("both ranges", (r.range_recent, r.range_morning), (20.0, 60.0))
far = signals.read(chain(now, 25000, call_wall=(25300, 220000), put_wall=(24700, 150000)), minute_bars(at(14, 0)), [], base)
check("walls 1.2% away do not count", (far.points["wall"], round(far.call_wall.distance_pct, 2)), (False, 1.2))
check("WALL_MAX_PCT moves that", signals.read(chain(now, 25000, call_wall=(25300, 220000)), [], [], settings(WALL_MAX_PCT=1.3)).points["wall"], True)

check("a range as wide as the morning's is not compression", signals.read(chain(now, 25000), minute_bars(at(14, 0), quiet=60), [], base).compression, False)
check("COMPRESSION_RATIO asks for more", signals.read(chain(now, 25000), minute_bars(at(14, 0), quiet=40), [], settings(COMPRESSION_RATIO=0.6)).compression, False)
burst = [b if b[0] < at(13, 55) else (b[0], 25000, 25080, 25000, 25080) for b in minute_bars(at(14, 0))]
check("a breakout in the last 5 minutes does not undo the quiet before it", signals.read(chain(now, 25080), burst, [], base).compression, True)
early = [b if b[0] < at(13, 40) else (b[0], 25000, 25080, 25000, 25080) for b in minute_bars(at(14, 0))]
check("one 20 minutes ago does", signals.read(chain(now, 25080), early, [], base).compression, False)
none = signals.read(chain(now, 25000), [], [], base)
check("without candles there is no point, and it says so", (none.compression, any("compression" in n for n in none.notes)), (False, True))

check("IV 8% off its low is a coil", signals.read(chain(now, 25000, iv=0.27), [], [past(at(13, 0), 24.9)], base).coil, True)
check("7% is not", signals.read(chain(now, 25000, iv=0.27), [], [past(at(13, 0), 25.3)], base).coil, False)
check("nor is a new low", signals.read(chain(now, 25000, iv=0.27), [], [past(at(13, 0), 29)], base).iv_bounce_pct, 0.0)
hold = greeks.black76("CE", 25000, 25000, greeks.years(105), .27)
check("a premium that stands still for 15 minutes is a coil by itself", round((greeks.implied_vol("CE", hold, 25000, 25000, greeks.years(90)) / .27 - 1) * 100), 8)


# ---------------- the trigger ----------------
def trigger(spot=25030, oi=210000, traded=10000, bars=None, history=None, when=now, cfg=base, put=False, **kw):
    """The call wall lost 220,000 -> `oi` lots while `traded` shares went through in 5 minutes (usual: 5,000)."""
    key = (24900.0, "PE") if put else (25100.0, "CE")
    walls = {"put_wall": (24900, oi)} if put else {"call_wall": (25100, oi)}
    got = signals.read(chain(when, spot, volume={key: 1e6 - 5000 + traded}, **walls, **kw),
                       bars or minute_bars(at(14, 0)), lead_up(when) if history is None else history, cfg)
    return got, got.put_wall if put else got.call_wall


r, w = trigger(iv=0.30)
near("OI fell 4.5% since the last poll", w.oi_change_pct, -100 / 22, 1e-6)
near("at twice the usual speed", w.volume_x, 2.0, 1e-6)
check("break + unwinding + the rest = 4", (w.broke, w.trigger, r.score, r.wall.direction), (True, True, 4, "UP"))
check("spot still inside its 15 minutes: no trigger", trigger(spot=25009)[1].trigger, False)
check("OI rising: no trigger", trigger(oi=225000)[1].trigger, False)
check("OI down 1%: under UNWIND_MIN_PCT", trigger(oi=217800)[1].trigger, False)
check("any fall counts at UNWIND_MIN_PCT=0", trigger(oi=219900, cfg=settings(UNWIND_MIN_PCT=0))[1].trigger, True)
check("... but standing still is not a fall", trigger(oi=220000, cfg=settings(UNWIND_MIN_PCT=0))[1].trigger, False)
check("usual volume: no trigger", trigger(traded=5000)[1].trigger, False)
check("a call wall is not broken downwards", trigger(spot=24970)[1].broke, False)
check("a call wall far below was broken long ago", signals.read(chain(now, 25030, call_wall=(24900, 220000)), minute_bars(at(14, 0)), [], base).call_wall.broke, False)
r, w = trigger(spot=24970, oi=140000, put=True, iv=0.30)
check("the same downwards through the put wall", (w.trigger, r.score, r.wall.direction, r.wall.strike), (True, 4, "DOWN", 24900))
check("a poll missed: still read over 10 minutes", trigger(traded=20000, history=lead_up(now)[:-1])[1].trigger, True)
r, w = trigger(history=lead_up(now)[:-4])
check("a 25-minute hole is not read as one jump", (w.trigger, any("minutes ago" in n for n in r.notes)), (False, True))
check("no usual volume yet", trigger(history=lead_up(now)[-2:])[1].trigger, False)
check("the first poll of the day scores without crashing", trigger(history=[])[1].trigger, False)

r = signals.read(chain(now, 25000), minute_bars(at(14, 0)), [], base)
check("calls heavier above: long gamma", (r.regime, r.net_gex > 0), ("LONG gamma", True))
near("net = calls - puts", r.net_gex, r.call_gex - r.put_gex)
check("puts heavier: short gamma", signals.read(chain(now, 25000, call_wall=(25100, 100000), put_wall=(24900, 300000)), [], [], base).regime, "SHORT gamma")
api = chain(now, 25000)
for pair in api.strikes.values():
    for q in pair.values():
        q.gamma, q.iv = 0.002, 13.5
got = signals.read(api, [], [], settings(GAMMA_SOURCE="api"))
near("the broker's gamma when asked for", got.atm_gamma, 0.002)
near("... and in net GEX", got.net_gex, sum(greeks.gex_crore(25000, .002, p["CE"].oi - p["PE"].oi) for p in api.strikes.values()), 1e-6)
near("the broker's IV is kept beside ours", got.atm_iv_api, 13.5)
near("price: the middle of a tight quote", Quote(ltp=40, bid=41, ask=41.5).price, 41.25)
near("... the last trade when the quote is wide", Quote(ltp=40, bid=10, ask=90).price, 40)
dead = chain(now, 25000)
for pair in dead.strikes.values():
    for q in pair.values():
        q.ltp = 0
check("no prices at all: no IV, no GEX, no crash", (signals.read(dead, [], [], base).atm_iv, signals.read(dead, [], [], base).regime), (None, "unknown"))

lots = chain(now, 25000)
for pair in lots.strikes.values():
    for q in pair.values():
        q.oi = q.oi / 65 + 1
check("OI sent in lots is turned into shares", (to_shares(lots), lots.strikes[25100]["CE"].oi), ("lots", 220001 * 65))
check("OI in shares is left alone", (to_shares(chain(now, 25000)), chain(now, 25000).strikes[25100]["CE"].oi), ("shares", 220000 * 65))


# ---------------- brokers ----------------
class Answer:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


class Web:
    """Answers in order, or by a function; remembers what was asked."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def _next(self, method, url, kw):
        self.asked.append((method, url, kw))
        got = self.answers[0](url, kw) if callable(self.answers[0]) else self.answers.pop(0)
        if isinstance(got, Exception):
            raise got
        return got

    def post(self, url, **kw):
        return self._next("POST", url, kw)

    def get(self, url, **kw):
        return self._next("GET", url, kw)


# The answer on Dhan's own page (docs.dhanhq.co, "Get Option Chain"), with a second strike.
LEG = {"average_price": 138.6, "greeks": {"delta": 0.52, "theta": -14.8, "gamma": 0.0011, "vega": 12.6}, "implied_volatility": 13.7,
       "last_price": 140.2, "oi": 6234540, "previous_oi": 5987000, "security_id": 42528, "top_ask_price": 140.3, "top_bid_price": 140.1, "volume": 112345000}
DOC = {"data": {"last_price": 25812.4, "oc": {"25800.000000": {"ce": LEG, "pe": dict(LEG, oi=5876260)}, "25850.000000": {"ce": dict(LEG, oi=0), "pe": None}}}, "status": "success"}
clock = runner.SimClock(at(14, 0))
saved = tmp / "shared.json"
saved.write_text(json.dumps({"accessToken": "shared-token", "expiry": at(15, 40).isoformat()}))
cfg = settings(DHAN_CLIENT_ID="1", DHAN_TOKEN_FILE=saved, DHAN_ACCESS_TOKEN="pasted")
web = Web(Answer(200, DOC), Answer(200, DOC))
d = Dhan(cfg, clock, web)
c = d.chain("NIFTY", DAY, 65)
q = c.strikes[25800.0]["CE"]
check("Dhan's option chain", (c.spot, q.oi, q.prev_oi, q.volume, q.bid, q.ask, q.iv, q.gamma), (25812.4, 6234540, 5987000, 112345000, 140.1, 140.3, 13.7, 0.0011))
check("a missing leg is an empty quote", (c.strikes[25850.0]["PE"].oi, d.oi_units["NIFTY"]), (0, "shares"))
check("what was asked", (web.asked[0][1], web.asked[0][2]["json"]), ("https://api.dhan.co/v2/optionchain", {"UnderlyingScrip": 13, "UnderlyingSeg": "IDX_I", "Expiry": "2026-12-29"}))
check("the downloader's token is used first", web.asked[0][2]["headers"]["access-token"], "shared-token")
before = clock.now()
d.chain("SENSEX", DAY, 20)
check("SENSEX is 51, at least 3 seconds later", (web.asked[1][2]["json"]["UnderlyingScrip"], (clock.now() - before).total_seconds() >= 3), (51, True))
check("the expiry list", Dhan(cfg, clock, Web(Answer(200, {"data": ["2027-01-05", "2026-12-29"], "status": "success"}))).expiries("NIFTY"), [DAY, dt.date(2027, 1, 5)])
stamp = int(at(13, 59).timestamp())
got = Dhan(cfg, clock, Web(Answer(200, {"open": [1, 2], "high": [3, 4], "low": [0, 1], "close": [2, 3], "volume": [0, 0], "timestamp": [stamp - 86400, stamp]}))).minute_bars("NIFTY", DAY)
check("candles: only today's, in IST", got, [(at(13, 59), 2.0, 4.0, 1.0, 3.0)])
refused = Answer(401, {"errorType": "Invalid_Authentication", "errorCode": "DH-901", "errorMessage": "Client ID or user generated access token is invalid or expired."})
web = Web(refused, Answer(200, DOC))
Dhan(cfg, clock, web).chain("NIFTY", DAY, 65)
check("a refused token: the next one is tried", [a[2]["headers"]["access-token"] for a in web.asked], ["shared-token", "pasted"])
web = Web(refused, Answer(200, {"accessToken": "fresh", "expiryTime": "x"}), Answer(200, DOC))
login = settings(DHAN_CLIENT_ID="1", DHAN_TOKEN_FILE=saved, DHAN_PIN="123456", DHAN_TOTP_SECRET="JBSWY3DPEHPK3PXP")
Dhan(login, clock, web).chain("NIFTY", DAY, 65)
check("... a new one by PIN + TOTP", (web.asked[1][1].endswith("generateAccessToken"), web.asked[2][2]["headers"]["access-token"]), (True, "fresh"))
web = Web(Answer(200, DOC))
Dhan(settings(DHAN_CLIENT_ID="1"), clock, web).chain("NIFTY", DAY, 65)
check("... which is saved for the next start", web.asked[0][2]["headers"]["access-token"], "fresh")
clock.t = at(9, 20, day=DAY + dt.timedelta(days=2))
raises("an old saved token is not used", DataError, lambda: Dhan(settings(DHAN_CLIENT_ID="1"), clock, Web()).chain("NIFTY", DAY, 65), "no working Dhan token")
clock.t = at(14, 0)
raises("Data API not paid", DataError, lambda: Dhan(cfg, clock, Web(Answer(400, {"data": {"806": "Data APIs not Subscribed"}, "status": "failed"}))).chain("NIFTY", DAY, 65), "806 Data APIs not Subscribed")
raises("an empty chain is an error, not a zero", DataError, lambda: Dhan(cfg, clock, Web(Answer(200, {"data": {"last_price": 0, "oc": {}}, "status": "success"}))).chain("NIFTY", DAY, 65), "empty")
leak = requests.ConnectionError("https://auth.dhan.co/app/generateAccessToken?pin=123456&totp=999")
(tmp / "state" / "dhan_token.json").unlink()
try:
    Dhan(settings(DHAN_CLIENT_ID="1", DHAN_PIN="123456", DHAN_TOTP_SECRET="JBSWY3DPEHPK3PXP"), clock, Web(leak)).chain("NIFTY", DAY, 65)
except DataError as e:
    check("a failed login never shows the PIN", ("123456" in str(e), "ConnectionError" in str(e)), (False, True))

CSV = ("instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"
       "1,1,NIFTY26DEC25000CE,\"NIFTY\",0,2026-12-29,25000,0.05,65,CE,NFO-OPT,NFO\n2,2,NIFTY26DEC25000PE,\"NIFTY\",0,2026-12-29,25000,0.05,65,PE,NFO-OPT,NFO\n"
       "3,3,NIFTY26DECFUT,\"NIFTY\",0,2026-12-29,0,0.05,65,FUT,NFO-FUT,NFO\n4,4,BANKNIFTY26DEC50000CE,\"BANKNIFTY\",0,2026-12-29,50000,0.05,30,CE,NFO-OPT,NFO\n")


def kite_web(url, kw):
    if "/instruments/NFO" in url:
        return Answer(200, CSV)
    if "/historical/" in url:
        return Answer(200, {"data": {"candles": [["2026-12-29T13:59:00+0530", 1, 3, 0, 2, 0]]}})
    leg = {"last_price": 41, "volume": 6500, "oi": 13000, "depth": {"buy": [{"price": 40.9}], "sell": [{"price": 41.1}]}}
    return Answer(200, {"data": {"NSE:NIFTY 50": {"last_price": 25010.5}, "NFO:NIFTY26DEC25000CE": leg, "NFO:NIFTY26DEC25000PE": dict(leg, oi=6500)}})


session = tmp / "session.json"
session.write_text(json.dumps({"accessToken": "kt", "expiresAt": at(23, 0).timestamp() * 1000}))
web = Web(kite_web)
k = Kite(settings(KITE_API_KEY="key", KITE_SESSION_FILE=session), clock, web)
check("Kite: the expiry", k.expiries("NIFTY"), [DAY])
c = k.chain("NIFTY", DAY, 65)
check("Kite: one strike, both legs", (c.spot, {x: (v["CE"].oi, v["PE"].oi, v["CE"].price) for x, v in c.strikes.items()}), (25010.5, {25000.0: (13000, 6500, 41.0)}))
check("Kite: candles", k.minute_bars("NIFTY", DAY), [(at(13, 59), 1.0, 3.0, 0.0, 2.0)])
check("Kite: the dashboard's session", web.asked[0][2]["headers"]["Authorization"], "token key:kt")
clock.t = at(23, 30)
raises("yesterday's session is not used", DataError, lambda: k.chain("NIFTY", DAY, 65), "no Kite session")

# ---------------- what goes out, and what does not ----------------
db = Store(":memory:")


def due(score, minute, direction="UP", strike=25100.0, send=True):
    """What `blocked` says at 14:<minute>; a due alert is then recorded as sent."""
    side = "CE" if direction == "UP" else "PE"
    full = score == 4
    r = signals.Reading("NIFTY", DAY, at(14, minute, 5), 25000, 65, 60, 15, compression=True, coil=True, score=score,
                        wall=signals.Wall(side, strike, 1, 0.4, near=True, trigger=full))
    kind, why = alerts.blocked(r, db, base)
    if kind and not why and send:
        db.add_alert(r.at, "NIFTY", kind, direction, strike, score, True, "x")
    return kind, why is None


check("score 2: silence", due(2, 0), (None, True))
check("score 3: watchlist", due(3, 0), ("watch", True))
check("... not again 5 minutes later", due(3, 5), ("watch", False))
check("score 4 is never held back by a watchlist alert", due(4, 5), ("blast", True))
check("the same breakout 5 minutes later", due(4, 10), ("blast", False))
check("the wall moves up a strike, same move", due(4, 15, strike=25150.0), ("blast", False))
check("the other direction goes out at once", due(4, 15, "DOWN", 24900.0), ("blast", True))
check("a new strike after 30 minutes goes out", due(4, 35, strike=25150.0), ("blast", True))
check("the same strike never again that day", due(4, 59), ("blast", False))
check("no watchlist alert just after a blast", due(3, 50), ("watch", False))
db.add_alert(at(14, 58), "SENSEX", "blast", "UP", 82000, 4, False, "x")
check("an alert Telegram refused does not count as sent", db.sent_alerts("SENSEX", DAY, "blast"), [])
db.add_alert(at(14, 58, day=DAY - dt.timedelta(days=7)), "SENSEX", "watch", "UP", 82000, 3, True, "x")
check("last week's alerts do not count", db.sent_alerts("SENSEX", DAY, "watch"), [])

r, _ = trigger(iv=0.30)
r.iv_low = 27.0
text = alerts.blast_text(r)
for part in ("GAMMA BLAST - NIFTY UP", "Spot 25,030.0", "15-min high 25,010.0", "Call wall: 25,100", "above spot", "210,000 lots", "-4.5%", "2.0x",
             "ATM IV: 30.0%", "ATM gamma: 0.0", "Net GEX: ", "flip", "Time left: 90 min"):
    check(f"blast alert says {part!r}", part in text, True)
r = signals.read(chain(now, 25000, iv=.30), minute_bars(at(14, 0)), lead_up(now), base)
text = alerts.watch_text(r)
for part in ("WATCHLIST - NIFTY coiled (3/4)", "Spot 25,000.0", "Call wall: 25,100", "Put wall: 24,900", "Net GEX: +₹", "LONG gamma", "ATM IV: 30.0%", "ATM gamma (25,000): 0.0", "❌ Break + unwinding"):
    check(f"watchlist alert says {part!r}", part in text, True)

said = []
web = Web(requests.ConnectionError("https://api.telegram.org/botSECRET/sendMessage"), Answer(500, {}), Answer(200, {"ok": True}))
check("Telegram: tried again after an outage", alerts.Telegram({"TELEGRAM_BOT_TOKEN": "SECRET", "TELEGRAM_CHAT_ID": "1"}, said.append, web, lambda s: None).send("hi"), True)
web = Web(Answer(401, {"description": "Unauthorized"}))
check("Telegram: a wrong token is not retried", (alerts.Telegram({"TELEGRAM_BOT_TOKEN": "SECRET", "TELEGRAM_CHAT_ID": "1"}, said.append, web).send("hi"), len(web.asked)), (False, 1))
check("Telegram: the reason is logged, the token never", ("Unauthorized" in said[-1], any("SECRET" in s for s in said)), (True, False))
check("Telegram: not set up", alerts.Telegram({}, said.append, Web()).send("hi"), False)

# ---------------- whole days ----------------
SAMPLE = HERE / "mock" / "sample_expiry_day.json"


def day(provider_of=None, start=None, store=None, telegram=None, **env):
    log, clock = [], runner.SimClock(at(12, 30))
    provider = (provider_of or (lambda c: Mock(SAMPLE, c)))(clock)
    clock.t = start or clock.t
    telegram = telegram or alerts.Printer(lambda t: None)
    out = runner.run_day(settings(**env), provider, store or Store(":memory:"), telegram, clock, log.append)
    return out, telegram.sent, log


full = Store(tmp / "day.sqlite")
readings, sent, log = day(store=full)
kinds = [s.split(" - ")[0].split(" ")[1] for s in sent]
check("the sample day: started, two watchlists, ONE blast, a late watchlist", kinds, ["Gamma", "WATCHLIST", "WATCHLIST", "GAMMA", "WATCHLIST"])
check("23 polls were scored", len(readings), 23)
first4 = next(r for r in readings if r.score == 4)
check("the blast is the 14:20 break of 25,100", (f"{first4.at:%H:%M}", first4.wall.strike, first4.wall.direction), ("14:20", 25100.0, "UP"))
count = lambda t: full.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]  # noqa: E731
check("everything is in the log", (count("snapshots"), count("strikes"), count("minutes"), count("alerts")), (35, 35 * 14, 365, 4))

half = Store(tmp / "half.sqlite")
a, _, _ = day(store=half, ALERT_END="14:05")
b, sent2, _ = day(store=half, start=at(14, 7))
check("a restart at 14:07 scores as if it never stopped", [(r.at, r.score) for r in a + b], [(r.at, r.score) for r in readings])
check("... with no second start message, and the same blast", [s.split(" - ")[0].split(" ")[1] for s in sent2], ["WATCHLIST", "GAMMA", "WATCHLIST"])


class Broken(Mock):
    """No candles after 14:00, no chain from 13:35 to 13:50."""

    def minute_bars(self, symbol, day):
        if self.clock.now() > at(14, 0):
            raise DataError("candles down")
        return super().minute_bars(symbol, day)

    def chain(self, symbol, expiry, lot):
        if at(13, 34) < self.clock.now() < at(13, 50):
            raise DataError("chain down")
        return super().chain(symbol, expiry, lot)


got, sent, log = day(lambda c: Broken(SAMPLE, c))
check("no data for two polls is told once, and so is its return", (sum("no NIFTY data" in s for s in sent), sum("data is back" in s for s in sent)), (1, 1))
check("the blast is still found without candles", [f"{r.at:%H:%M}" for r in got if r.score == 4][:1], ["14:20"])
check("the hole in the candles is logged once", sum("fill in" in x for x in log), 1)

other = lambda c: Mock(SAMPLE, c)  # noqa: E731
check("a day that is nobody's expiry ends at once", day(other, start=at(9, 14, day=dt.date(2026, 12, 30)))[0], [])
check("a Saturday ends at once", day(other, start=at(9, 14, day=dt.date(2027, 1, 2)))[2][-1].startswith("the market is closed"), True)
check("after the last poll there is nothing to do", day(start=at(15, 25))[2][-1].startswith("the market is closed"), True)


class Moved(Mock):
    def expiries(self, symbol):
        return {"NIFTY": [dt.date(2027, 1, 25)], "SENSEX": [dt.date(2027, 1, 28)]}[symbol]


monday = runner.SimClock(at(9, 15, day=dt.date(2027, 1, 25)))
check("a holiday Tuesday: Monday is the expiry", runner.expiring_today(base, Moved(SAMPLE, monday), monday, said.append), ["NIFTY"])
check("weekday mode would miss it", runner.expiring_today(settings(EXPIRY_MODE="weekday"), Moved(SAMPLE, monday), monday, said.append), [])


class Silent(Mock):
    def expiries(self, symbol):
        raise DataError("down")


thursday = runner.SimClock(at(9, 15, day=dt.date(2026, 12, 31)))
check("no expiry list for ten minutes: by the weekday", runner.expiring_today(base, Silent(SAMPLE, thursday), thursday, said.append), ["SENSEX"])

files = full.export(tmp / "out", DAY)
check("CSV export", [(p.name, n) for p, n in files][0], ("snapshots-2026-12-29.csv", 35))
check("... with a header", (tmp / "out" / "alerts-2026-12-29.csv").read_text(encoding="utf-8").startswith("id,day,at,symbol,kind"), True)

spec = __import__("importlib.util").util.spec_from_file_location("make_sample", HERE / "mock" / "make_sample.py")
check("the sample is what make_sample.py writes", hash(SAMPLE.read_bytes()) == hash(SAMPLE.read_bytes().replace(b"\r\n", b"\n")), True)
check("install files have Linux line endings", [p.name for p in (HERE / "deploy").iterdir() if b"\r" in p.read_bytes()], [])

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL " + f)
sys.exit(1 if failed else 0)
