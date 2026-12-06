# Market-data downloader

Downloads NIFTY 200 market data into PostgreSQL (TimescaleDB) on the VPS, every night from
**16:00 to 06:00 IST**, and reports progress to the desk's **Data → Data download** panel.

| Data | Source | Scope |
|---|---|---|
| Stock list + Dhan IDs | NSE NIFTY 200 file, Dhan instrument file | all 200 |
| F&O bhavcopy (end of day, every contract, incl. futures EOD) | NSE | every day |
| Cash-market bhavcopy (official daily OHLC) | NSE | every day |
| Corporate actions, F&O ban list | NSE | every day |
| Spot, 1-minute | Dhan | all 200 + NIFTY |
| Options, 1-minute, monthly expiry, ATM±3, calls + puts | Dhan | the 100 most liquid F&O stocks, re-chosen every month |
| NIFTY options, 1-minute, weekly expiry, ATM±5, calls + puts | Dhan | NIFTY, every day (for the opening-range backtest) |

- **Code** lives here and is deployed with the dashboard. **Secrets and runtime files** live in
  `/opt/marketdata` on the VPS (`.env`, Dhan token, logs, `progress/progress.json`) - never in git.
- Settings: `settings.py`. Test or full year: `MARKETDATA_PROFILE` in `/opt/marketdata/.env`.
- Setup: `sudo bash deploy/install.sh` (once), after PostgreSQL is installed.
- Full build and deploy steps: `DATA/VPS-SETUP-GUIDE.pdf`.

Run by hand (any hour): `MARKETDATA_DATA_DIR=/opt/marketdata MARKETDATA_IGNORE_WINDOW=1 /opt/marketdata/venv/bin/python -m marketdata.backfill`

## Today's data the same evening (2026-12-06)

The 16:00 run now includes **today** (before, it ended at yesterday, so a day arrived one evening late):

- the run's last day is today from `TODAY_AFTER` (15:45 IST), else yesterday (`config.end_date`)
- NSE's F&O bhavcopy decides the trading days and the option expiries, and NSE often publishes it
  after 16:00. When everything else is done and today is still missing, the run checks for it every
  `TODAY_POLL_MINUTES` (15) until `TODAY_WAIT_UNTIL` (23:00), then goes round again: today's stock
  options, NIFTY options, spot and VIX. Not out by 23:00: today comes the next evening, as before
- an empty Dhan answer for today is a **gap** ("Dhan had no bars for today yet"), never "done with
  0 bars", so it is fetched again in the retry pass and the next evening
- tests: `py -3.12 tests/test_today.py`

## NIFTY options with open interest, weekly + monthly, 5 years (2026-11-30)

`index_options_1min` now keeps Dhan's **open interest** on every minute (`option_1min.oi`, shares;
null on rows stored before) and downloads **every expiry in `INDEX_EXPIRIES`** - the nearest weekly
(`WEEK1:...` series, the one the backtest trades) and the nearest monthly (`MONTH1:...`) - over
**NIFTY's own range, `INDEX_YEARS` = 5 years**, longer than the profile's 250 days:

- the F&O bhavcopy walk carries on back 5 years (`nse_daily.index_walk`); days before the profile's
  range keep **only NIFTY's rows** (done markers `fo_bhavcopy_index`), ~3,000 rows a day
- NIFTY spot 1-minute covers the same 5 years (~22 calls)
- a day on which the monthly is the weekly (expiry week) is marked done for the monthly series
  without a call - the weekly's rows are that contract
- **once**, on the first run with this code, the NIFTY done markers are cleared (meta
  `index_options_oi_reset`) so the year already stored is fetched again: those rows get `oi` filled
  in through `ON CONFLICT ... DO UPDATE SET oi` (TimescaleDB 2.11+ updates compressed chunks), nothing
  else about them changes. Stock option rows fill `oi` the same way when they are fetched.

Estimate for 5 years, ATM+-5, weekly + monthly: ~48,000 series-days, ~29,000 Dhan calls (~32-35k
with splits and retries); NIFTY calls take 15-19 s each, so at 10 in parallel ~1,650-3,300 calls an
hour -> **9-21 h, about two nights**. ~18 million rows, **0.5-0.7 GB compressed** (plus ~0.1 GB of
NIFTY bhavcopy and spot); keep ~3 GB free for the night's uncompressed chunks.

Both are switchable in `/opt/marketdata/.env` without a code change:
`MARKETDATA_INDEX_EXPIRIES=WEEK1` (weekly only; default `WEEK1,MONTH1`, must start with WEEK1) and
`MARKETDATA_INDEX_YEARS=1` (default 5). Plan as of 2026-11-30: 1 year weekly first (~3,300 calls,
~1-2 h), then remove both lines for the 5 years weekly + monthly - days already done are skipped.

A trial first: `MARKETDATA_INDEX_YEARS=0.02 MARKETDATA_IGNORE_WINDOW=1` (about a week of NIFTY),
then read the report's "open interest ... rows carry it" line. `tests/test_index_oi.py`.

Not yet in the backtest: NIFTY's lot size before 2024-07-08 (the old bhavcopy has no lot column), so
NIFTY trades before then cannot be sized until it is derived from the downloaded data.
