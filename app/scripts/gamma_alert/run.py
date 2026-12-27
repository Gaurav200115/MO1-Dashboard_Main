"""Expiry-day Gamma Blast alerts for NIFTY and SENSEX.

    python run.py                    today's watch: waits, polls, alerts, ends after the last poll
                                     (the systemd timer runs this every weekday at 09:14 IST)
    python run.py --test-alert       send one test message to Telegram
    python run.py --check            read the data once and show what came back; alerts nothing
    python run.py --replay FILE      run a recorded day at full speed and print its alerts
                                     (try mock/sample_expiry_day.json); add --send for real messages
    python run.py --export [DAY]     write the log as CSV files (DAY = 2026-12-29; without: everything)

Settings and secrets: .env in GAMMA_DATA_DIR (on the VPS /opt/gamma-alert). It never places an order.
"""
import argparse
import datetime as dt
import sys

from gamma_alert import alerts, config, providers, runner, signals
from gamma_alert.config import IST
from gamma_alert.providers.base import DataError
from gamma_alert.providers.mock import Mock
from gamma_alert.store import Store


def say(text):
    print(text, flush=True)


def db_path(settings):
    return settings.data_dir / "data" / "gamma_alert.sqlite"


def test_alert(settings):
    ok = alerts.Telegram(settings.env, say).send(
        f"✅ Gamma alerts test, {dt.datetime.now(IST):%d %b %H:%M} IST. Watching {', '.join(settings.symbols)}; "
        f"scoring {settings.alert_start:%H:%M} to {settings.alert_end:%H:%M} on expiry days.")
    say("sent - look at Telegram" if ok else "NOT sent")
    return 0 if ok else 1


def check(settings):
    clock = runner.Clock()
    provider = providers.make(settings, clock)
    today, bad = clock.now().date(), 0
    say(f"provider {settings.provider}, now {clock.now():%a %d %b %H:%M} IST")
    for symbol in settings.symbols:
        try:
            live = [d for d in provider.expiries(symbol) if d >= today]
            if not live:
                raise DataError(f"no live {symbol} expiry in the list")
            chain = provider.chain(symbol, live[0], settings.lot_size(symbol, live[0]))
            bars = provider.minute_bars(symbol, today)
            r = signals.read(chain, bars, [], settings)
        except DataError as e:
            say(f"{symbol}: FAILED - {e}")
            bad += 1
            continue
        say(f"{symbol}: next expiry {live[0]:%a %d %b}{' (today)' if live[0] == today else ''}, "
            f"{len(chain.strikes)} strikes, spot {r.spot:,.1f}, OI came in {provider.oi_units.get(symbol)}, "
            f"{len(bars)} one-minute candles today")
        for w in (r.call_wall, r.put_wall):
            if w:
                say(f"    {alerts.wall_line(r, w)}")
        say(f"    ATM {alerts.num(r.atm_strike)}: straddle {alerts.num(r.straddle, 1)}, IV {alerts.num(r.atm_iv, 1)} "
            f"(broker {alerts.num(r.atm_iv_api, 1)}), gamma {alerts.num(r.atm_gamma, 5)} "
            f"(broker {alerts.num(r.atm_gamma_api, 5)})")
        say(f"    net GEX {alerts.num(r.net_gex)} Cr ({r.regime}), flip {alerts.num(r.flip)}")
    ready = settings.env.get("TELEGRAM_BOT_TOKEN") and settings.env.get("TELEGRAM_CHAT_ID")
    say(f"Telegram: {'filled in - test it with --test-alert' if ready else 'NOT filled in'}")
    return 1 if bad else 0


def replay(settings, path, send):
    clock = runner.SimClock(None)
    provider = Mock(path, clock)
    clock.t = provider.first()                          # nothing to poll before the file's first snapshot
    telegram = alerts.Telegram(settings.env, say) if send else alerts.Printer(say)
    readings = runner.run_day(settings, provider, Store(":memory:"), telegram, clock, say)
    say(f"replayed {len(readings)} scored polls; highest score {max((r.score for r in readings), default=0)}/4")
    return 0


def main():
    for stream in (sys.stdout, sys.stderr):             # a Windows console cannot print every sign
        stream.reconfigure(errors="replace")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    one = p.add_mutually_exclusive_group()
    one.add_argument("--test-alert", action="store_true")
    one.add_argument("--check", action="store_true")
    one.add_argument("--replay", metavar="FILE")
    one.add_argument("--export", metavar="DAY", nargs="?", const="all")
    p.add_argument("--send", action="store_true", help="with --replay: send its alerts to Telegram")
    args = p.parse_args()
    try:
        settings = config.load()
        if args.test_alert:
            return test_alert(settings)
        if args.check:
            return check(settings)
        if args.replay:
            return replay(settings, args.replay, args.send)
        if args.export:
            day = None if args.export == "all" else dt.date.fromisoformat(args.export)
            for path, rows in Store(db_path(settings)).export(settings.data_dir / "export", day):
                say(f"{path}  {rows:,} rows")
            return 0
        clock = runner.Clock()
        runner.run_day(settings, providers.make(settings, clock), Store(db_path(settings)),
                       alerts.Telegram(settings.env, say), clock, say)
        return 0
    except config.ConfigError as e:
        say(f"cannot start: {e}")
        return 2                                        # systemd does not retry 2: a retry cannot fix a setting
    except DataError as e:
        say(f"cannot start: {e}")
        if not (args.check or args.replay):
            alerts.Telegram(settings.env, say).send(f"⚠️ Gamma alerts cannot start: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
