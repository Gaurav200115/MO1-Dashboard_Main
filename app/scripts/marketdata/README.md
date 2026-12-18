# Market-data downloader

Downloads NIFTY 200 market data into PostgreSQL (TimescaleDB) on the VPS, every night from
**16:00 to 06:00 IST**, and reports progress to the desk's **Data → Data download** panel.

| Data | Source | Scope |
|---|---|---|
| Stock list + Dhan IDs | NSE NIFTY 200 file, Dhan instrument file | all 200 |
| F&O bhavcopy (end of day, every contract, incl. futures EOD) | NSE | every day |
| Cash-market bhavcopy (official daily OHLC) | NSE | every day |
| Corporate actions, F&O ban list | NSE | every day |
| Spot, 1-minute | Dhan | all 200 (last 5 years) + NIFTY |
| Options, 1-minute, monthly expiry, ATM±3, calls + puts | Dhan | the 60 most traded F&O stocks (contracts), re-chosen every month, last 5 years |
| NIFTY options, 1-minute, weekly + monthly expiry, ATM±5 (ATM±10 over the last year), calls + puts, OI + IV | Dhan | NIFTY, every day (backtests, option chain) |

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

## The stocks over 5 years, options for the top 60 by volume (2026-12-15)

**The stocks' own range, `STOCK_YEARS` = 5 years** (env `MARKETDATA_STOCK_YEARS`, 0 = the profile's):

- the F&O bhavcopy walk (`nse_daily.long_walk`, which also does NIFTY's range) carries on back 5
  years; days before the profile's range keep **every stock future and each stock's nearest-expiry
  options** (the whole ladder - what Dhan's expiry code 1 serves, the ranking scores and the History
  pages show), ~13-23k rows a day instead of 34-68k, done markers `fo_bhavcopy_stocks`. A day kept
  for NIFTY alone is fetched once more for the stock rows. Plus 20 trading days before the range's
  first month, for its ranking
- CM bhavcopy, corporate actions and the ban list cover the 5 years; older CM days keep only the
  run's stocks
- stock spot 1-minute covers the 5 years (~3,600 Dhan calls, 85 days a call), oldest window first,
  compressed as it goes (5 years of 200 stocks is ~90 million rows, ~8 GB until compressed)
- **ranking: `RANK_BY = "volume"`** - median contracts traded on the nearest monthly expiry's
  ATM-3..ATM+3 (NSE counts contracts in both the old and the new file format - checked on
  2021-11-15, 2024-07-05 and 2024-07-08), **top `OPTION_STOCKS` = 60**. Before 2024-07-08 NSE's file
  has no underlying price or lot size: ATM comes from the CM close (else the nearest future's close),
  the lot size from turnover / (contracts x (strike + premium)). Turnover is still stored
- **a month keeps the ranking it was first given** - nothing is deleted when the settings change; the
  months ranked before this (the year already downloaded) stay the top 100 by turnover, with their
  options. `liquidity_rank.rule` says which settings ranked a month (NULL = the old rule)
- stock options: the profile's range first (each night's new day never waits), then the older
  years oldest week first

Estimate, 4 older years: options ~312 million rows, **~17 GB** (59 bytes a row measured on the VPS,
2026-12-15), ~833,000 series-days, **~25 nights**; spot ~3-4 GB; F&O + CM files ~0.5 GB.
Survivorship: Dhan serves only instruments still trading, so older months are ranked among today's
NIFTY 200 F&O stocks. `tests/test_stock_years.py`.

## NIFTY option chain: ATM±10 over the last year, with Dhan's IV (2026-12-18)

`index_options_1min` now fetches NIFTY's strikes out to **ATM±10** (`INDEX_WIDE_BAND`) over the last
**1 year** (`INDEX_WIDE_YEARS`, or `MARKETDATA_INDEX_WIDE_YEARS` in `.env`; 0 = off). Days before that
keep ATM±5. Only the extra strikes (ATM±6..±10) are downloaded; the ±5 already stored stays. Before
the first wide download, two Dhan calls per expiry check that Dhan really serves ATM+10 (`index_band`,
remembered in `meta` as `index_band:NIFTY:<expiry>:10`); an expiry it does not serve stays at ±5.

Every option row now also keeps **Dhan's IV** (`option_1min.iv`, as Dhan sends it; null on rows
stored before 18 Dec 2026). The dashboard's **History analysis -> NIFTY option chain** replays a day
minute by minute; its IV and Greeks are calculated there from the prices (synthetic future, Black-76),
so every stored day has them; Dhan's IV is only used to check how close they are.

To fetch NIFTY first, put `MARKETDATA_DATASETS=index_options_1min` in `/opt/marketdata/.env` (the NSE
files still run first); delete the line afterwards to go back to everything.

## NIFTY options with open interest, weekly + monthly, 5 years (2026-11-30)

`index_options_1min` now keeps Dhan's **open interest** on every minute (`option_1min.oi`, shares;
null on rows stored before) and downloads **every expiry in `INDEX_EXPIRIES`** - the nearest weekly
(`WEEK1:...` series, the one the backtest trades) and the nearest monthly (`MONTH1:...`) - over
**NIFTY's own range, `INDEX_YEARS` = 5 years**, longer than the profile's 250 days:

- the F&O bhavcopy walk carries on back 5 years (`nse_daily.long_walk`); days before the profile's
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
