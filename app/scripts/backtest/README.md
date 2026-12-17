# Strategy backtest

Replays the desk's rules over the market-data archive on the VPS, and writes the trades to
MongoDB in the same shape as live trades — so the existing Trade Analysis page reads a backtest
with no new screens.

Built to `DATA/BACKTEST-PLAN.md`. Where this code departs from that document, the reason is in
the module that departs; the two known ones are listed under **Departures from the plan** below.

## Running it

From this folder - on the VPS that is the repo's `app/scripts/backtest` (the worker's
`WorkingDirectory`), with `/opt/backtest/venv/bin/python` as the interpreter; `/opt/backtest` holds
only the venv, `.env` and logs, not the code:

```
python run.py check                         the strategy mirror, and both databases
python run.py coverage                      what the archive actually holds
python run.py levels  --day 2026-10-15      the overnight levels for one session
python run.py session --day 2026-10-15      replay one session and print the trades
python run.py daycheck --day 2026-12-09     the desk's stocks that day: its numbers vs the archive + ATR600U on them
python run.py sectors                       rebuild the sector indices from cm_bhavcopy into Mongo (see below)
python run.py now   --from A --to B         replay a range here and now
python run.py queue --from A --to B         hand it to the worker instead
python run.py recharge                      re-price every stored run's charges at today's rates
```

`check`, `coverage`, `levels` and `session` write nothing. `now`, `queue` and `recharge` write to Mongo.

**Charges.** Backtest results are estimated at **Kotak Neo**'s charges since 2026-11-25: no
brokerage and no GST, only STT, exchange charges, SEBI fee and stamp duty (`charges.py`, the same
numbers as `BACKTEST_CHARGE_RATES` in `app/src/lib/strategy/charges.ts`). The live desk stays on
Zerodha's. A run stores its charges when it finishes, so runs made before a rate change keep the
old figures in the runs list until `run.py recharge` re-prices them from their stored trades; the
Trade Analysis page always prices a run at today's rates.

Start with `coverage`. The option minute data is the binding constraint — spot and the NSE files
cover all ~200 stocks, options only the ~100 most liquid, chosen per month — and it decides which
date ranges are worth asking for at all.

## How a session is replayed

The shape mirrors the live desk's day.

1. **Levels.** Fibonacci pivots from the previous session's high, low and official close
   (`cm_bhavcopy`), confirmed by that session's per-strike call/put open interest
   (`fo_bhavcopy`, nearest expiry, ATM±8, 1.8× skew, within 0.8%). The major resistance and
   support are the least-gap levels clearing 4× and 5×.
2. **The EMA.** Seeded each morning from the last 84 settled 5-minute bars of previous sessions,
   then advanced by the day's own bars — `bars.ts` does exactly this.
3. **The session.** One minute at a time. Open positions are managed *before* new signals are
   considered, because the three-position cap is shared across every running strategy and a
   signal at 11:04 can only be taken if something has closed by 11:04.
4. **The fill.** `strike_offset = 0` at the entry minute gives the at-the-money strike. From then
   on the position is followed by `strike_paise` and the offset is never read again.
5. **The exit.** The stop on the minute's low, the ladder on its high, the stop first. Plus
   `out-of-band` — see below.

## The two things most likely to produce a wrong answer

**`strike_offset` is a label, not a contract.** Dhan recomputes what "ATM" means every minute, so
the strike behind the `ATM` series changes as the stock moves. Reading a held position with
`WHERE strike_offset = 0` returns a series that jumps between contracts every time spot crosses a
strike boundary. Nothing about the result looks broken — every number is plausible and all of them
are wrong. `fills.py` locks onto the strike at entry for this reason.

**A contract that leaves the band closes the trade.** Only ATM±3 was downloaded each minute, so a
position that runs far enough simply stops being in the data. That silence is told apart from "did
not trade this minute" by reading the band out of the data itself — the lowest and highest strike
actually present for that symbol, expiry and minute. Inside it, carry the last price and hold.
Outside it, close at the last known price with the exit reason `out-of-band`. Those are real closed
trades, but they are closed by the edge of the archive rather than by the rule, so a run with many
of them needs reading with that in mind.

## The book gate, and what it can and cannot reproduce

The live gate exists because of a measured failure: 9 of the first 36 trades died inside ten
seconds and between them accounted for the entire net loss, every one filled far above where the
contract was trading. A backtest without it reproduces the desk *before* the gate existed.

Of its six checks, two reproduce exactly — the contract traded at all (`option_1min.volume`) and
the strike carries at least 3% of its chain's heaviest open interest (`fo_bhavcopy.open_interest`).
The other four are spread tests, and the archive stores no quotes at all. They are stood in for by
liquidity, and every trade is marked:

| Mark | Meaning |
|---|---|
| `clear` | comfortably above the liquidity floors |
| `approx` | passes, but near them — the live gate might have refused it |
| `rejected` | below them, or failing one of the two exact checks — not traded |

Each run reports its headline **with** and **without** the `approx` trades. If those two numbers
are far apart, the result rests on the approximation rather than on the rule.

**The floors in `settings.py` are provisional** (`GATE_CALIBRATED = False`). Step 0 of the build
order calibrates them against the 155 trades the live desk actually took — those all passed the
real gate, so a floor rejecting many of them is too strict. Until that has happened, any number
this produces should be read as provisional too.

## Departures from the plan

Both are to avoid look-ahead, and both make results *worse*, not better:

- **The gate reads the previous session's F&O bhavcopy**, not the session being traded. The live
  gate takes open interest from the overnight scan, which is the previous session — and a day's own
  end-of-day figures are not knowable at 10am. Reading them would let the replay dodge contracts
  that turned out to be thin that day, which the live desk could not do.
- **A run names a set of strategies, not one.** The three-position cap is desk-wide. Replaying the
  long rule alone and giving it all three slots reports a rule that had more room than it had.
  Both rules together is the default, and is what the desk ran.

One correction to the plan's §6.6: the levels scan takes the nearest expiry **strictly after** the
session (`lib/eod/chain.ts` — a scan running the evening of expiry day would otherwise read a chain
that has already settled). The contract a trade *buys* is the nearest expiry **on or after** the
trading day, so the one expiring that day still counts. Those are two different questions, and
`db.levels_expiry` and `db.entry_expiry` answer them separately.

## The strategy mirror

`backtest/strategies.py` mirrors `app/src/lib/strategy/registry.ts`. It is a mirror, not a second
source of truth: `check_against_registry()` re-parses the TypeScript and reports any drift, the
worker refuses to start on drift, and `run.py check` prints it. A backtest of a rule the desk is
not running is worse than no backtest, because it looks like evidence.

## Capital ledger (`--capital 35000`; the dashboard's "Capital ₹" box, ₹35,000 by default)

As Gaurav asked on 2026-11-28 (`ledger.py`). A run asked with a capital keeps a balance: the
capital plus every closed trade's profit less its charges, carried day after day. A trade is taken
only if its premium (price × qty) fits in the balance left after the premium already in open trades;
otherwise it is skipped (`not enough capital (ledger)`), never made room for. Always 1 lot. Money
moves at a trade's exit minute, before that minute's signals. The run stores `ledger` (start, end,
high, low, deepest fall ₹ / %, longest stretch below a high, skipped count, one row a day) and each
trade its `balanceAfter`; Trade Analysis shows it as **Capital ledger** when the run is opened.

The capital is part of the run id (`run_key` / `key.ts`, only when set - older runs keep their ids),
so the same legs at ₹35,000 and ₹50,000 are two runs. Leave the box empty to run without a ledger.
`run.py recharge` re-prices a run's summaries, not its ledger: re-run a ledger run after a rate
change. `tests/test_ledger.py`, `scripts/test-ledger-ts.mjs`.

## Backtest-only rule: ATR600U (`--setups A-ATR600U C-ATR600U`)

As Gaurav specified and named it on 2026-12-09. Levels exactly as -ATR600. On 1-minute closes after
the break of the major level L (`signals._a_u` / `_c_u`, `params.uEntry`):

- **way 1 - price closed back past L** (under it for A, over it for C): the pullback must also reach
  within **0.15% of the 21 EMA** (EMA 1,000 -> a close at 1,001.50 or lower for A; through the EMA
  counts), then the first **1-minute close back past L** is the entry, ATM option at that close;
- **way 2 - price never closed back past L**: the first **1-minute close at or past the 21 EMA**
  (at or below for A, at or above for C);
- no kill, no ADR, no pullback-size check; entries till 13:00; one trade a stock a day; 3 open.

**SL:** the stock's 5-min ATR(14) at the entry, straight in premium points - but never more than
**Rs 1,000 a lot**: over it, points = 1,000 / qty rounded down to the contract's price step (lot 300:
3.30), the quantity unchanged (`risk.atrMaxRiskRupees`, `atr_stop.plan`). Then ATR600's exit. Book
`atr600-u`. `tests/test_atr600u.py`.

**With B-ATR600 in one run** (2026-12-13): `--setups A-ATR600U C-ATR600U B-ATR600`. ATR600U has no
B, so its A and C may share a run with ATR600's B - one book (one 3-open cap, one capital ledger),
as long as no leg is picked twice (`strategies.BOOK_FAMILY`). Each rule keeps its own state per
stock, so one stock can take an A-ATR600U and a B-ATR600 trade on the same day.

**Day check:** `python run.py daycheck --day 2026-12-09` replays ATR600U on just the stocks the desk
traded that day, checks the desk's recorded prices and ATR against the archive, and saves it all in
Mongo `day_checks` (`daycheck.py`).

## The desk's A and C are ATR600U from long v13 / short v9 (2026-12-10)

ATR600U went live for **A and C**; **B is unchanged** (its v12 entry, Rs 550 and its ladder). So
`--setups A B C` is now the backtest of what goes live: A and C enter as A-ATR600U / C-ATR600U with
one addition, and stop on the capped ATR with ATR600's ladder; B as before.

- **The addition - a real pullback first** (`params.uPullbackFirst`): way 2 counts only once a
  1-minute close since the break (the break minute's included) has been on the far side of the EMA -
  above it for A, below it for C. A stock that opens over the level but under yesterday's EMA is no
  longer bought on its next close (BEL 1 Dec 09:16, ONGC 2 Dec 09:17 in A-ATR600U v1). A-ATR600U /
  C-ATR600U stay v1, without it.
- **Per-setup risk:** `strategies.U_ENTRY_PARAMS` (params) and `U_STOP_RISK` (A's / C's `legRisk`),
  mirrored from registry.ts and compared key by key by `check_against_registry`. `atr_stop.applies`
  takes the setup, and the ledger scales a `legRisk`'s per-lot rupees (600 ladder, 1,000 cap).
- **The old desk rule** is frozen as `strategies.DESK_V12_LONG` / `DESK_V12_SHORT` (not selectable)
  for the tests built on the v12 entry. `tests/test_desk_v13.py`; the live side's
  `node scripts/test-atr600u-live.mjs` also runs 300 random sessions through both signal machines.

### Long v14 / short v10 (2026-12-10): the wick rule

A candle closing past the level while its wick still touches it is **not a break** (POWERINDIA and
SBIN on 10 Dec closed 0.01% over R2 with their lows through it). With `params.uWickClear` the
**break of the level and way 1's re-break** need the whole 1-minute candle past it: for A the bar's
**low** above L as well as its close, for C the **high** below L. A low exactly on L touches it.
Way 2 (the close at the EMA) and B do not read it; A-ATR600U / C-ATR600U do not have it.

- `evaluate_symbol(..., low=, high=)`: the runner and the day check pass each 1-minute bar's low and
  high. Left out, the bar is its close alone, so every rule without `uWickClear` reads as before.
- The desk builds the low / high from its ticks (`minuteClose.ts`); the archive's bars are the
  exchange's, so a print between two ticks can make the desk's low a little higher than the archive's.
- v13 / v9 frozen as `strategies.DESK_V13_LONG` / `DESK_V13_SHORT` (not selectable) as the control.
  `tests/test_desk_v14.py`; the live script's parity run now gives every candle a wick.

## Backtest-only entry filters: -P15, -RV5, -RV3 (2026-12-15)

The desk's A / B / C as they trade today (long v14 / short v10), frozen at v1, each with ONE entry
filter added (`FILTERS` in strategies.py). Exits, levels, skews, 3 open, 1 a stock a day, 13:00 and
15:15 are the desk's. A refused signal spends its setup, like any gate refusal. One book each, never
mixed with the desk's legs: `--setups A-P15 B-P15 C-P15`, `A-RV5 B-RV5 C-RV5`, `A-RV3 B-RV3 C-RV3`.

- **-P15** - the option's premium at entry (the fill price) must be Rs 15 or more (`runner._fill`,
  "premium under Rs 15").
- **-RV5 / -RV3** - the stock must rank in the top 5 / top 3 of the day's watched stocks by relative
  volume at the signal minute, at 1.5x or more (`relrank.py`): volume 09:15..signal minute today over
  the median of the same window in the last 20 sessions. No history for the stock -> refused. Each
  trade stores `trigger.relVolRank` {ratio, rank, of, top, min}. Earlier sessions are read once per
  stock and day and cached for the run's connection.

`tests/test_entry_filters.py`.

## Sector data from the archive, and the sector filters -SEC1 / -SEC2 / -SEC6 (2026-12-16)

**The data** (`sectors.py`, `python run.py sectors`). The desk's sector indices rebuilt
from the archive: the same 200 stocks and sectors (Banks split out of Financial Services; under 8
members -> no index), free-float market-cap weights from the same screener files, the same chain and
the same rotation (RS-Ratio / RS-Momentum, 50-session z-scores, 10-session momentum, quadrant at
100/100) as `lib/sector/series.ts` and `lib/sector/rotation.ts`. A day's return is NSE's close over
NSE's previous close (`cm_bhavcopy`; NSE adjusts the previous close on an ex-date, so a split is not
a crash). Exactly the last year (`settings.SECTOR_WINDOW_DAYS` = 365), rolling: it ends on the
archive's latest day and every rebuild drops the days that fall out. The quadrant needs 108 sessions
of history, so only about the last 7 months carry one. A -SEC run covers only those sessions (2026-12-17):
the runner replays just the days whose previous close has a quadrant (`sector_days` in runner.py, the
report's `sectorData.replayedFrom/To`), the API moves an earlier start up to the first of them, and
the Backtest page fills in those dates when a -SEC leg is picked. Stored in Mongo `sector_index_vps` (one document per date and index, with its quadrant)
and `backtest_meta` "sector-vps" (the summary, and how closely it agrees with the live chain
`sector_index_daily` on the days both hold). The live chain is read for that check only and never
written. The Backtest page shows it all in the "Sector data (VPS)" card.

A -SEC run rebuilds it first whenever the archive has a newer day than the stored chain (a full
rebuild, a few seconds), so after the first `run.py sectors` nothing needs running by hand.

**The filters** (`SECTOR_FILTERS` in strategies.py): the sector's quadrant at the close of the
trading day BEFORE the trade. A stock whose sector has no index is skipped on both sides.

| Filter | Long only when the sector is | Short only when the sector is |
|---|---|---|
| -SEC1 | Leading | Lagging |
| -SEC2 | Leading | Weakening |
| -SEC6 | Leading, Improving or Weakening (not Lagging) | any |

On the desk's A/B/C (`A-SEC1 B-SEC1 C-SEC1`), ATR600's (`A-ATR600-SEC1 ...`) and ATR600U's A/C
(`A-ATR600U-SEC1 C-ATR600U-SEC1`, which may run with `B-ATR600-SEC1` as the unfiltered ones do), the
same for SEC2 and SEC6 - 24 setups, each rule frozen at v1 with the filter its only change. Each is a
book of its own: compare a -SEC run with the same legs unfiltered over the same dates. A refused
signal spends its setup ("long in a lagging sector", "sector has no index", "no sector quadrant for
the day before"). Each trade stores `trigger.sector` {sector, quadrant, asOf, rsRatio, rsMomentum,
sessionsInQuadrant}; the run's report stores which chain it read (`sectorData`).

`tests/test_sector_filter.py`.

## Hold study: what if we had held? (`run.py holdstudy --run R [R ...]`, 2026-12-15)

Should some trades be kept 2-3 days beside the intraday desk? Before building a swing leg,
`hold_study.py` measures what each trade's stock did after the signal day, read-only on both
databases, for one or more finished runs. Everything is measured from the signal day's 15:14 close
(C0, the swing decision point), in daily ATRs (14-session mean true range as % of the close, applied
to the entry spot), signed + = our way: next-morning gaps, day 1-3 closes, best / worst to day 3,
held to day 3 with a 0.5 / 1 ATR stop (a morning that opens past the stop fills at that open), and
the trade's own option at 15:14 on each later day where the archive still holds that strike.
Grouped by leg, side, trade result, exit reason, relative volume at entry, close strength, close vs
entry, Friday, days to expiry, and close strength x relative volume; each with the first 2/3 of days
(pick) against the last 1/3 (check). Skipped and counted: no daily history (an index), no minute
bars, a split / bonus in the hold window or in the ATR / volume history, a signal day cut short in
the archive (a later session cut short ends the horizon), and the same trade in a second run
(counted once). A stop is "gap" only when a session's first bar opens past it. Writes `LOGS/hold-study-<runs>/trades.csv` + `report.txt` and,
unless `--no-mongo`, Mongo `hold_study`. `tests/test_hold_study.py`.

## Realistic costs and fixed capital (dashboard "Spread" + "Fixed capital"; `--spread-ticks N --fixed-capital`)

Added 2026-12-06 after the backtest-vs-live audit: the archive holds trades, not quotes, so every
fill here was at the last traded price - one tick each way of the spread the desk really pays took
Rs 4.46 lakh of BB5's Rs 6.0 lakh year. `backtest/costs.py`:

- **Spread N ticks** (0 / 1 / 2): every position pays N ticks over the last price on entry and gets
  N under it on exit, once, at close (`position.close_position`), in the contract's own price step
  (`gate.contract_tick`: 0.01 for one-paisa contracts, else 0.05). Recorded as `context.spread`.
- With N > 0 the desk's **step-cost gate** (one tick across the lot <= 20% of the risk) applies to
  every option rule, on the trade's own risk (the ATR stop's rupees for the ATR rules).
- **Fixed capital** (with a capital): trades may use the starting capital at most - profits are not
  traded with (`Ledger.trading_capital`), so a run that has made money cannot take more trades than
  the account it started with.
- Both join the run id only when set (`|spread=N`, `|fixed`; key.ts the same). Off = the backtest as
  it was. The dashboard defaults to 1 tick and fixed capital. `tests/test_costs.py`.

The live desk (long v12 / short v8, same day) now decides on closed 1-minute candles and trades only
the monthly liquid top-100 - what this backtest already does - which the worker publishes as
`coverage.liquidUniverse` (db.archive_coverage).

## Lots that grow with the balance (`--capital 35000 --grow-lots`; the dashboard's "Lots grow with balance" box)

As Gaurav asked on 2026-11-29, to see what bigger size does to a year: on a run with a capital
ledger, the balance buys **1 lot per Rs 35,000** (`ledger.LOT_STEP_RUPEES`) - Rs 35,000 is 1 lot,
Rs 70,000 two, Rs 1,05,000 three - read at each entry off the balance of closed trades. The count
**never comes down**: a loss after reaching 2 lots keeps 2 lots.

Each trade's risk is scaled by its lots (`ledger.scale_risk`: `lots`, `rupeesPerTrade`, and the
ATR600U stop's `atrMaxRiskRupees`), so stop, target and ladder sit at the same premium points as at
1 lot - the Rs 600 ladder is Rs 600 a lot. Profit and charges grow with the quantity. A trade whose
premium at that size does not fit in what is free is skipped (`not enough capital (ledger)`), never
taken at fewer lots.

Trades record `context.lots`; the ledger's day rows carry `lots`, its report `lotStepRupees` and
`lots`. The lot step joins the run id only when set (`|lotstep=35000`, mirrored in `key.ts`).
`tests/test_lot_growth.py`, `scripts/test-ledger-ts.mjs`.

## Backtest-only rules: NIFTY on the ATR600 exit (`--setups A-NATR2 B-NATR2 C-NATR2`)

As Gaurav chose it on 2026-11-29. The desk's A, B and C (v12 entry) on NIFTY's weekly options, book
`nifty-atr2`: the stop in premium points straight off NIFTY's 5-min ATR(14) / 2, the -ATR600 ladder
(cost at +900, +600 locked at +1,200, then every +600); re-arm after every signal with at most 2
entries a day across the run's setups (`maxTradesPerDayBook`); **no entries on the weekly expiry
day** (`skipExpiryDay`, counted as `weekly expiry day - no entries`); the day before trades the
current weekly. Next week's contract on those days was asked for, but the archive holds only the
nearest weekly (downloader `INDEX_EXPIRY_FLAG = "WEEK"`, expiry code 1) - revisit when Dhan is
renewed. `tests/test_nifty_atr.py`.

## Every trade replayed under two exits (`what_if.py`)

From 2026-11-25 each backtest trade is also replayed - same contract, fill, stop and ladder
unit, same option minutes - under the **live exit** (`liveRule`: -1R until 1:2, then +1R and one
step behind) and the **1.5R break-even** (`breakevenAt15`: the same plus the stop to cost once up
1.5R), and both results are stored on the trade as `whatIf`. The shadows hold no slot, budget or
day count. The analysis page's trailing what-if shows, for a backtest run: **Current live** and
**SL to 0 at 1.5R** from this replay (exact), then the exit study and the previous rule (modelled
off the ladder). Runs made before this have no replay: re-run them to fill those two rows.

## Backtest-only rule: the ATR600 exit (`--setups A-ATR600 B-ATR600 C-ATR600`)

Defined as `BREAKOUT_RETRACE_21EMA_ATR600` / `BREAKDOWN_RETRACE_21EMA_ATR600` (book `atr-stop-600`)
in `strategies.py`; the arithmetic is in `atr_stop.py`. As
Gaurav specified it on 2026-11-25.

- **Entries are the desk's ADR retrace with the per-pivot skew, frozen at v1** (`PIVOT_SKEW_PARAMS`).
  Only the stop and the ladder differ from the desk's v12.
- **SL = the stock's ATR(14) on 5-minute bars / 3, applied straight to the option premium in
  points** - premium 133, ATR 14.40 → SL 128.20. Not converted through a delta. R = that × the
  lot; no ₹550, no floor, no ceiling. A trade's `riskPerUnit` is this stop.
- The ATR is the chart's: true range with the previous bar's close, Wilder-smoothed, seeded with
  the mean of the first 14. Bars run on across sessions - the same three earlier sessions seed it
  as seed the 21 EMA, so the first bar of the day carries the overnight gap. Only closed bars
  count (an entry at 10:02 reads the ATR as of the 09:55 bar). A stock with no ATR yet is turned
  away, counted as `no 5-min ATR yet`.
- The ladder in fixed ₹600 steps whatever the stop - cost at +₹900, +₹600
  locked at +₹1,200, then every +₹600 (`Position.ladder_unit`). The dashboard's "peak R" counts
  these ₹600 rungs; its actual R (profit / riskPerUnit × qty) is in the ATR stop.
- Each trade stores `trigger.atrStop`: the ATR, the stop in points and rupees, and the ladder unit.
- The spread-of-risk check does not exist in the backtest (no quotes in the archive), and these
  params carry no step-cost gate, so nothing else reads R before entry.

```
python run.py now --from 2025-11-10 --to 2026-10-30 --setups A-ATR600 B-ATR600 C-ATR600
```

`tests/test_atr_stop.py`.

## Tests

No database and no network — the pure parts of the engine, plus one whole session replayed against
a stand-in archive:

```
python tests/test_core.py        the rule: ladder, EMA, levels, all three setups
python tests/test_fills.py       stops, the flatten, and the edge of the archive
python tests/test_session.py     one session end to end, the gate, run identity
python tests/test_strategies.py  every leg: A, B and C apart and together, and the shared cap
python tests/test_adr.py         the ADR ruler: the band, the calibration, percent vs ADR on one path
python tests/test_pivot_skew.py  5x for R1/R3/S1/S3, any for R2/S2/P: the pick and the plans
python tests/test_step_cost.py   v11 / v7: skip when one price step across the lot is over 0.2R
python tests/test_atr_stop.py    A/B/C-ATR600: the 5-min ATR, ATR/3 stop, the Rs 600 ladder
python tests/test_nifty_atr.py   A/B/C-NATR2: NIFTY ATR stop, re-arm, 2 a day, no expiry day
python tests/test_lot_growth.py  lots growing with the ledger: 1 per Rs 35,000, never down, risk scaled per lot
python tests/test_ledger.py      the capital ledger: balance, skips, the 2x account rule
python tests/test_costs.py       realistic costs: spread at close, step-cost gate, fixed capital, run id
python tests/test_charges.py     charges per trade and run.py recharge
python tests/test_what_if.py     every trade under the live exit and the 1.5R break-even
python tests/test_atr600u.py     ATR600U: re-break / 1-min close at the EMA, 0.15% zone, SL capped Rs 1,000
python tests/test_sector_filter.py  the sector chain from cm_bhavcopy, the quadrants, -SEC1 / -SEC2 / -SEC6
python tests/test_desk_v13.py    the desk's v13 / v9: ATR600U on A and C (+ real pullback first), B unchanged
python tests/test_desk_v14.py    the desk's v14 / v10: the wick rule on A's and C's break and re-break
python tests/test_open_s1.py     S1-0930 / S1-0945: open below P, 1-min close below S1, 1:1 trail
python tests/test_daycheck.py    run.py daycheck: the desk's day against the archive
python tests/test_candles.py     run.py candles: the traded stocks' 1-minute day + option minutes -> trade_candles
python tests/test_trend_study.py run.py trendstudy: stopped-out trades on days that kept going
python tests/test_hold_study.py  run.py holdstudy: each trade's stock 1-3 sessions on, from the 15:14 close
python tests/test_analysis.py    Trade analytics on the desk's A: the per-trade review and the what-if groups
python tests/test_market_hours.py the worker sits out Mon-Fri 09:15-15:15 IST
```

729 checks, plus, for the live desk, `node scripts/test-live-desk.mjs` (112), `node scripts/test-levels-ts.mjs` (23), `node scripts/test-feed.mjs` (44 - the Kite feed and the 09:00 reminder) and `node scripts/test-gate-ts.mjs` (6 - the Kite rate gates). `test_strategies.py` is the one that keeps the pair honest: each rule can be
correct on its own and the two still wrong together. Give the long rule three slots and the
short rule three more and the replay runs six positions where the desk runs three, on twice
the risk, with every figure downstream of it inflated.

A silent error here does not crash — it produces a plausible P&L that is wrong, which is the worst
failure a backtest has. That is what these are for.

## Install on the VPS

```
cd <the MO1 repo on the VPS>
sudo bash app/scripts/backtest/deploy/install.sh
```

Creates `/opt/backtest` with a venv and logs, copies `DATABASE_URL` across from the downloader's
own `.env` where it can, and installs `backtest-worker.service`. The worker is a separate service
from the downloader on purpose: a three-month backtest must not delay the nightly download, and a
download failure must not stop a backtest.

Market hours are the desk's (2026-12-12): Monday to Friday, 09:15-15:15 IST, the worker claims
no new run or analysis, and one already going pauses between two days (an analysis between two
batches) and carries on at 15:15 - the log says `paused till 15:15` and `carrying on`. Queue runs
whenever you like; they start after the close. `python -m backtest.worker --once` is a manual
command and is not held back.

```
sudo journalctl -u backtest-worker -f
```
