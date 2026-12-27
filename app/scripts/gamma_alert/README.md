# Gamma Blast alerts

On a NIFTY or SENSEX expiry day this script reads the option chain every 5 minutes, scores the setup
from 0 to 4, and sends a Telegram message at 3 and at 4. It only sends messages: it has no order code
and does not touch the live desk.

- **Runs:** systemd timer, weekdays 09:14 IST. If nothing expires that day it stops within seconds.
- **Stores only:** 09:20 to 13:25 (morning range, day's lowest IV). No alerts.
- **Scores and alerts:** 13:30 to 15:20, every 5 minutes.
- **Lives in:** code in `/home/deploy/mo1/app/scripts/gamma_alert`, everything else in `/opt/gamma-alert`.

The score levels are starting values. They have not been tested on real expiry days yet.

## Set up on the AlmaLinux VPS

The code must be on `main` first (the VPS pulls `main` every 2 minutes). Log in as root.

1. Install. This makes the folder, the virtual environment, the `.env` and the systemd timer. It copies
   the Dhan login from the downloader and the Telegram bot from the dashboard, and shows neither.

   ```
   RUN_USER=deploy bash /home/deploy/mo1/app/scripts/gamma_alert/deploy/install.sh
   ```

2. Only if it said something was NOT found, or you want another setting:

   ```
   nano /opt/gamma-alert/.env
   ```

3. Send a test message to Telegram:

   ```
   gamma-alert --test-alert
   ```

4. Read the live data once. It should show spot, both walls, IV and gamma for NIFTY and SENSEX:

   ```
   gamma-alert --check
   ```

5. See the next start time:

   ```
   systemctl list-timers gamma-alert.timer
   ```

Dhan needs its **Data API** plan to be active. "Data APIs not Subscribed" in step 4 means it is not.

## Everyday commands

Follow the log live (Ctrl+C to leave):

```
journalctl -u gamma-alert -f
```

Today's log:

```
journalctl -u gamma-alert --since today --no-pager
```

Is it running?

```
systemctl status gamma-alert --no-pager
```

Restart after changing `.env` during an expiry day (it carries on from its log):

```
systemctl restart gamma-alert
```

Stop for today:

```
systemctl stop gamma-alert
```

Switch off for good:

```
systemctl disable --now gamma-alert.timer
```

Switch on again:

```
systemctl enable --now gamma-alert.timer
```

Watch the made-up sample day run at full speed. It sends nothing; add `--send` to get its messages:

```
gamma-alert --replay mock/sample_expiry_day.json
```

## The score

Call side and put side are scored separately; the better one is the score. A call wall can only break
upwards, a put wall only downwards.

| Point | Given when | Setting |
|---|---|---|
| 1. OI wall nearby | The strike with the most call (or put) OI is within 1.0% of spot | `WALL_MAX_PCT` |
| 2. Compression | The last 30 minutes' range is smaller than the morning's average 30-minute range | `COMPRESSION_MINUTES`, `COMPRESSION_RATIO` |
| 3. IV coil | ATM IV is at least 8% above its lowest value of the day (10.0 to 10.8) | `IV_BOUNCE_PCT` |
| 4. Trigger | Spot leaves the last 15 minutes' range towards the wall, **and** the wall's OI fell 2% or more since the last poll, **and** its volume runs at 1.5x its usual speed | `BREAK_MINUTES`, `UNWIND_MIN_PCT`, `VOLUME_MULTIPLE` |

Net GEX and the flip level are logged and shown in every alert, but give no point.

How the rules were read:

- **"Within 0.5% to 1.0%" is "at most 1.0%".** If a wall closer than 0.5% did not count, the point would
  disappear just as spot reaches the wall, and 4 out of 4 could almost never happen.
- **Points 2 and 4 look at the minutes before the current 5.** Otherwise the breakout itself would widen
  the range and take point 2 away.
- **"Change in OI" is the change since the last poll,** not since yesterday. Yesterday's OI is stored too.
- **Gamma is our own Black-Scholes value** from live prices. The broker's gamma is stored next to it;
  `GAMMA_SOURCE=api` uses the broker's.
- **IV reads higher than India VIX** on expiry day because it uses a 365-day clock, the same as the
  dashboard's option chain.

## Which messages come, and how often

| Message | When | Repeats |
|---|---|---|
| Start | An expiry day begins | Once (`START_MESSAGE=no` stops it) |
| Watchlist | Score 3 | Once per symbol in 30 minutes; none for 30 minutes after a blast |
| Gamma Blast | Score 4 | The same breakout (symbol, direction, strike) once a day. A new strike in the same direction waits 30 minutes. The other direction is sent at once |
| No data / data is back | Two polls in a row failed / it works again | Once per outage |

If Telegram refuses a message, the alert is tried again at the next poll if the score still holds.

## The stored data

Every poll goes into one SQLite file, `/opt/gamma-alert/data/gamma_alert.sqlite`:

| Table | One row for |
|---|---|
| `snapshots` | Each poll: spot, both walls, ranges, IV, gamma, net GEX, flip, the four points, score |
| `strikes` | Each strike within 4% of spot at each poll: OI, yesterday's OI, volume, LTP, bid, ask, IV, gamma |
| `minutes` | Each 1-minute candle of the index |
| `alerts` | Each alert, and whether Telegram took it |

Write one day as CSV files into `/opt/gamma-alert/export` (leave the date out for everything):

```
gamma-alert --export 2026-12-29
```

## Where the data comes from

`PROVIDER` in `.env`:

- **`dhan`** (default). Uses the downloader's saved token while it is valid, otherwise makes its own
  from PIN + TOTP.
- **`kite`**. Shares Zerodha's request limit with the live desk, and stops being useful once the desk
  has moved to Kotak.
- **`mock`**. Reads a JSON file like `mock/sample_expiry_day.json`.

To add another broker, copy `gamma_alert/providers/kite.py`, fill in its three functions (`expiries`,
`chain`, `minute_bars`) and add its name in `gamma_alert/providers/__init__.py` and `config.py`.

## Limits to know

- Brokers update OI more slowly than price. The trigger can come 5 to 10 minutes late, or not at all in
  a very fast move.
- `COMPRESSION_RATIO=1.0` is easy to pass, because afternoons are usually quieter than mornings. Check
  the stored days before relying on it.
- Index options now settle on the 3:00 to 3:30 average price, so gamma shown after about 3:10 is too high.
- Net GEX assumes dealers are long calls and short puts. That is a US habit and may not hold in India.

## Tests

No network needed:

```
python tests/test_gamma_alert.py
```
