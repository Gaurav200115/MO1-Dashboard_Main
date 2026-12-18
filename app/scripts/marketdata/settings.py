"""Settings for the market-data backfill.

PROFILE "test" - the last 15 trading days, 5 stocks. Run this first and read the report.
PROFILE "year" - the last ~12 months (250 trading days), all NIFTY 200 stocks: NSE files and
                 spot for all 200; options for the top OPTION_STOCKS each month (see below).
STOCK_YEARS (below) carries the stocks on further back than the profile: 5 years of spot, NSE
files and each month's option stocks.

On the VPS, pick the profile in /opt/marketdata/.env (MARKETDATA_PROFILE=year) - no code change.
Re-running is always safe: anything already in the database is skipped.
"""

PROFILE = "test"

PROFILES = {
    "test": {"trading_days": 15, "stocks": ["RELIANCE", "HDFCBANK", "INFY", "TCS", "SBIN"]},
    "year": {"trading_days": 250, "stocks": "NIFTY200"},
}

END_DATE = None             # None = the latest finished trading day: today from TODAY_AFTER on, else
                            # yesterday; or a fixed "YYYY-MM-DD"
TODAY_AFTER = "15:45"       # IST: from this time today's market is closed and today joins the range,
                            # so the 16:00 run downloads today's minutes the same evening
TODAY_WAIT_UNTIL = "23:00"  # IST: if NSE's F&O bhavcopy for today (it decides the trading days and the
                            # option expiries) is not out when the run reaches the end, it checks every
                            # TODAY_POLL_MINUTES until this time, then goes round again to add today.
                            # Not out by then: today is downloaded the next evening as yesterday
TODAY_POLL_MINUTES = 15

# ---------------- when it may run ----------------
# The download only runs between these IST times (after market hours, overnight). A systemd timer
# starts it at 16:00; at 06:00 it stops cleanly and carries on the next evening.
RUN_WINDOW = ("16:00", "06:00")

# ---------------- options (Dhan rolling-option data) ----------------
EXPIRY_FLAG = "MONTH"       # stock options are monthly
EXPIRY_CODE = 1             # 1 = nearest expiry
STRIKE_BAND = 3             # ATM-3..ATM+3 = 7 strikes, calls and puts = 14 series a stock
                            # (Dhan's maximum for stock options)
OPTION_TYPES = ["CALL", "PUT"]
INTERVAL = "1"              # minutes
WINDOW_DAYS = 2             # calendar days per option call. Dhan refuses 1-minute option requests
                            # over 2 calendar days (DH-905, since 27 Oct 2026); a refused or
                            # timed-out multi-day call is split automatically

# ---------------- the stocks' own range: longer than the profile ----------------
# Spot 1-minute for every stock, the NSE files (CM bhavcopy, corporate actions, ban list) and each
# month's option stocks go back STOCK_YEARS years from the run's last day. Days before the profile's
# range keep only what the stocks need, to stay small: from the F&O bhavcopy every stock future and
# each stock's nearest-expiry options (the whole strike ladder), from the CM bhavcopy only this run's
# stocks. 0 = the profile's range only.
STOCK_YEARS = 5

# ---------------- which stocks get options: the most liquid, re-chosen every month ----------------
# For each month, every F&O stock is ranked on the RANK_DAYS trading days just before that month
# starts - about the previous month - from the NSE F&O bhavcopy (no look-ahead):
#   score  = RANK_BY over the nearest monthly expiry, counting only the 7 strikes nearest the price
#            (ATM-3..ATM+3), median of the ranking days:
#              "volume"   - contracts traded (NSE's count; the same unit in the old and new formats)
#              "turnover" - rupees traded (NSE's figure)
#   floor  = median open interest on those same strikes, calls + puts, in lots, at least MIN_ATM_OI_LOTS
# The top OPTION_STOCKS by score that clear the floor get that month's options downloaded.
# The ranking is stored in the table liquidity_rank. Spot and the NSE files stay for all 200.
# A month keeps the ranking it was first given (the months ranked before 2026-12-15 are the top 100
# by turnover); a settings change applies to the months not ranked yet. To re-rank a month, delete
# its rows from liquidity_rank - its options already downloaded stay.
OPTION_STOCKS = 60
RANK_BY = "volume"
MIN_ATM_OI_LOTS = 500
RANK_DAYS = 20              # the extra bhavcopy days before the range are downloaded for the first month

# ---------------- index options (the NIFTY backtests) ----------------
# Every trading day of the range, no liquidity ranking. Stored in option_1min beside the stock
# options (symbol NIFTY), with their own done markers (dataset index_options_1min), so the
# stock-option counts, progress and report are unchanged.
INDEX_OPTIONS = ["NIFTY"]   # must also be in INDEX_SPOT (that is where the Dhan ID comes from)
INDEX_EXPIRIES = [("WEEK", 1), ("MONTH", 1)]
                            # the contracts downloaded each day: the nearest weekly and the nearest
                            # monthly (code 1 = the nearest, the expiring contract included on its
                            # expiry day - measured, Stage 1). The first is the one the backtest
                            # trades. On a day the monthly IS the weekly (expiry week) the monthly
                            # is not fetched again - the weekly's rows already hold it.
INDEX_YEARS = 5             # NIFTY's own range, longer than the profile's: the last 5 years of
                            # NIFTY options, NIFTY spot, and the F&O bhavcopy's NIFTY rows (days
                            # before the profile's range keep only NIFTY's rows, to stay small)
INDEX_STRIKE_BAND = 5       # ATM-5..ATM+5 = 11 strikes x CE/PE = 22 series a day. Dhan serves up to
                            # ATM+-10 for index options; +-5 (250 NIFTY points) was measured in Stage 1
INDEX_WIDE_BAND = 10        # the NIFTY option chain (2026-12-18): the last INDEX_WIDE_YEARS years get
INDEX_WIDE_YEARS = 1        # ATM+-10 (21 strikes x CE/PE = 42 series a day per expiry); older days
                            # keep ATM+-5. Only the extra strikes are fetched - the +-5 already stored
                            # stays. Checked once with two Dhan calls per expiry (index_band); if Dhan
                            # does not serve it, that expiry stays at +-5. 0 years = off

# ---------------- failed pieces ----------------
MAX_ATTEMPTS = 6            # tries per failed piece (about 3 nights: one in the run + one retry pass);
                            # after that it shows as "gave up" on the dashboard and is not retried

# ---------------- pace ----------------
WORKERS = 10                # Dhan calls in parallel (fastest in the NIFTY test: 1.53 s per series-day)
MAX_CALLS_PER_SECOND = 4    # Dhan allows 5 a second for data APIs
DAILY_CALL_LIMIT = 95_000   # Dhan allows 100,000 a day; the run waits for the next day before that
PAUSE_AFTER_CALL = 1.2      # seconds each worker waits after a call

# ---------------- what to download, in this order ----------------
# Always run first, whatever this list says: the stock list (NIFTY 200 + Dhan IDs, F&O flag, lot
# size, strike step) and the NSE F&O bhavcopy (every contract's end of day; it also decides the
# trading days).
INDEX_SPOT = ["NIFTY"]      # index spot, 1-minute (NIFTY options: INDEX_OPTIONS above)
VIX = "INDIA VIX"           # India VIX 1-minute (Dhan index ID 21), stored in spot_1min with the
VIX_YEARS = 5               # spot, over its own longer range: the last 5 years (~20 Dhan calls)
DATASETS = [
    "cm_bhavcopy",          # NSE stock end of day (official open/high/low/close)
    "corporate_actions",    # NSE corporate actions with price-adjust factors
    "fo_ban",               # NSE F&O ban list
    "spot_1min",            # Dhan 1-minute spot: stocks over STOCK_YEARS, NIFTY over INDEX_YEARS
    "vix_1min",             # Dhan 1-minute India VIX, the last VIX_YEARS years
    # "futures_1min",       # Dhan 1-minute, live futures only - dropped (futures end of day is in the
                            # F&O bhavcopy, which is always downloaded)
    "index_options_1min",   # Dhan 1-minute NIFTY options with open interest, weekly + monthly,
                            # ATM+-INDEX_STRIKE_BAND, calls and puts, INDEX_YEARS years (~15 h for
                            # 5 years, two nights; before the stock options so it lands first)
    "options_1min",         # Dhan 1-minute options, ATM band, calls and puts
]
