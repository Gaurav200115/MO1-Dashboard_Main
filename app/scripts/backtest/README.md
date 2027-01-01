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
python run.py now   --from A --to B         replay a range here and now
python run.py queue --from A --to B         hand it to the worker instead
python run.py recharge                      re-price every stored run's charges at today's rates
python run.py afternoon --from A            NIFTY's afternoon window: the baseline study + the 116-setting grid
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

## Backtest-only rule: B on the ATR stop (`--setups A-BATR B-BATR C-BATR`)

As Gaurav asked for it on 2026-12-30 ("test B also on the ATR basis"). The desk exactly as it runs live
(long v14 / short v10) - entries, levels, caps, A's and C's exits - with one change: **B trades A's and
C's exit instead of the Rs 550**: SL = the stock's 5-min ATR(14) in premium points, capped at Rs 1,000 a
lot (points floored to the tick), then the Rs 600 ladder - cost at +900, +600 locked at +1,200, every
+600 (`U_STOP_RISK`, as the desk's `legRisk` for A and C). A-BATR and C-BATR are the desk's A and C
unchanged, and A and B still share the long rule's one trade a stock a day, so the three together are
the desk with only B's exit changed; B-BATR alone is B on the ATR stop. Book `desk-b-atr`. Compare
with `A B C` on the same dates. `tests/test_b_atr.py`.

## Backtest-only rule: B on the ATR stop, on NIFTY (`--setups A-NBATR B-NBATR C-NBATR`)

As Gaurav asked for it on 2026-12-31 ("let's try this BATR in the Nifty as well"). A-BATR / B-BATR /
C-BATR exactly, on NIFTY's own weekly options, through the engine's NIFTY path (`_index_plans`, the one
A/B/C-NIFTY and -NATR2 used): levels from NIFTY's previous session (Fibonacci pivots confirmed by the
weekly chain's OI, the desk's per-pivot skew bar), NIFTY's own 21 EMA, ADR and 5-min ATR; the nearest
weekly ATM option, 1 lot at NSE's lot of the day (65 in 2026). B on A's and C's exit - NIFTY's 5-min
ATR(14) in premium points, capped at Rs 1,000 a lot, then the Rs 600 ladder; A and C as the desk. Each
setup at most once a day, no cap across them (A/B/C-NIFTY v2's rule), 3 open; the gate's stock-liquidity
checks are skipped. Expiry day is traded, on the contract expiring that day - the stock rule does the
same with its month's contract. The dashboard's NIFTY switch lists them; the dates are bounded by
NIFTY's archived weekly options. Book `nifty-b-atr`. `tests/test_nifty_batr.py`.

## Backtest-only rule: the 1-hour swing (`--setups A-H1 B-H1 C-H1`)

As Gaurav specified it on 2026-12-24. `hour_swing.py` replays it; the rule is `H1_*` in `strategies.py`.

- **Entry:** the desk's A, B and C exactly as they run live (long v14 / short v10 params, the same
  state machine), but on the **1-hour chart**: the **55 EMA** on 1-hour candles instead of the 21 on
  5-minute ones, and every check the desk makes on a 1-minute close - the break, way 1's re-break, way
  2's close at the EMA, the wick rule, B's cross - made on a **1-hour close**. Candles from 09:15
  (09:15-10:14, 10:15-11:14, ... 14:15-15:14, then 15:15 to the close); a candle closes with its last
  minute and the entry is at that close. The EMA and ATR handed to the rule include the candle just
  closed. Levels as the desk's (previous session's pivots + OI). Entries on any 1-hour close up
  to 15:14 (v2, 2026-12-24; v1 had the desk's 13:00 and was never run) - the 10:14, 11:14, 12:14,
  13:14, 14:14 and 15:14 closes; the short 15:15 candle never enters - one a stock a day, 3 open, never a second position in a stock held.
- **Hold:** up to **3 sessions**, the entry day the first: out at 15:15 on the third (`time-exit`).
- **Stop:** the stock's **1-hour ATR(14) / 2** under the entry (the ATR at the entry candle).
  **Ladder:** at +1 ATR the stop goes to cost (`breakeven`); at +2 ATR to +1 ATR, at +3 to +2, and
  on (`trail-stop`). Stop tested on each minute's low before the ladder on its high. A session that
  opens through the stop fills at its **open** - overnight gaps are real losses here.
- **The ATM option**, 1 lot, the ATR straight in premium points (as ATR600U), with the option gate
  and the step-cost gate. The archive holds only the nearest
  monthly, so an option held into its expiry day is out at 15:15 that day (`expiry`) - no roll. One
  whose strike leaves ATM±3 closes `out-of-band` at its last price (overnight, that price is the
  previous evening's). (The stock version, `-H1EQ`, was removed 2026-12-30.)
- The EMA and ATR run across sessions and the whole run, seeded once per stock (4 x 55 candles);
  a stock back on the month's list after time off is seeded afresh. A corporate action rescales them
  and closes a position held through it (`corporate-action`). Positions open at the range's end run on
  to their own exit, without new entries. `run.py session` / `daycheck` refuse it (one session is not
  a swing). No what-if shadows.

```
python run.py now --from 2025-12-01 --to 2026-11-30 --setups A-H1 B-H1 C-H1 --capital 70000
```

`tests/test_hour_swing.py`.

## Removed 2026-12-21

S1-0930 / S1-0945, the entry filters -P15 / -RV5 / -RV3, the sector filters (-SEC1 / -SEC2 / -SEC6 on
the desk, ATR600 and ATR600U, with the sector chain `sectors.py` / `run.py sectors` that fed them) and
NIFTY's -NATR2 - Gaurav, 2026-12-21. Their code, tests and this README's sections on them are on the
branch `archive/removed-strategies-2026-12-21`. The engine's NIFTY path (index options, re-arm, the
day cap across setups, no-expiry-day) stays, unused by any rule now; `tests/test_lot_growth.py` keeps
it exercised with a test-local NIFTY rule. Stored runs of the removed rules stay in Mongo but can no
longer be re-run or analysed.

## Removed 2026-12-30

A-H1EQ / B-H1EQ (the 1-hour swing in the stock), the OI-wall variants -WALL3 / -WALL5, the quant ideas
(IDEA0, A1, A1-PB, B1, B2, B2-D1, B2-D3, B3, C1, C1-PUT, C1-WARN - `edge_test.py`, `daily_ideas.py`,
`stock_ideas.py`) and NIFTY's Gamma Blast (GB4, GB3, GB1400 - `gamma_blast.py`) - Gaurav, 2026-12-30.
Their code, tests and README sections are on the branch `archive/removed-strategies-2026-12-30`. Kept
because the MTF swing uses them: `idea_check.py` (the marks), the trade's `idea` / `cash` records and the
equity delivery charges. The live Gamma Blast alerts (`app/scripts/gamma_alert`) are untouched. Stored
runs of the removed rules stay in Mongo until deleted on the Backtest page.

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

## Daily loss limit (dashboard "Daily loss limit"; `--day-loss-limit 2500`)

Added 2026-12-30 with the Value at Risk box. Once the day's **closed** trades have lost the limit,
**after charges**, no new trade that day; wins offset losses, and the day stays stopped even if an
open trade then wins it back. Open trades run on to their own exits, so a day can still end lower than
the limit. Only for the rules `replay_session` replays (A/B/C, -ATR600, -ATR600U, -BATR, NIFTY's -NBATR): the others
hold for days or trade once. The run counts the days it was reached and the signals it refused. It
joins the run id only when set (`|daylimit=2500`). Backtest only: the paper and live desks have no
such limit. `tests/test_day_loss_limit.py`.

## Top stocks (dashboard "Top stocks"; `--top 15`)

Added 2026-12-30, to test the desk's rules on a small, focused list. Each day replays only the first N
stocks of its month's liquid list - `liquidity_rank` where `selected`, in its `rank` order (1 = most
liquid: ATM+-3 option volume from 2026-12-15, turnover before) - so the list is re-picked every month
with the ranking. Empty = every stock in the month's list, as before. Only for the desk's day replay
(A/B/C, -ATR600, -ATR600U, -BATR); the 1-hour swing and the rules with their own replay refuse it. The
run stores each month's stocks (`topStocksByMonth`, shown on the "top N" tag in the runs list) and joins
the run id only when set (`|top=15`). Backtest only: the live desk's list is untouched.
`tests/test_top_stocks.py`. NIFTY's -NBATR refuses it too: it trades the one index.

## Entries until: 15:00 in every backtest (dashboard "Entries until"; `--entry-until`)

Added 2026-12-31 (Gaurav: "open the gates of backtesting for A, B and C for all the time ... previously
we have a time constraint of 1 PM, now it should be till 3:15 PM"), and made the default of **every**
backtest on 2027-01-01 (Gaurav: "now in every run, in every back test, we would be running till 15 means
3 p.m. ... do it for every backtest thing"). New entries until this IST time instead of the rule's own
13:00 - strictly before it, as the 13:00 always was - so at 15:00 the last entry is the 14:59 close. Every
trade is still flat at 15:15, so 15:15 is the latest allowed time (its last entry, the 15:14 close, is
closed by the flatten on that same close).

**15:00 wherever no time is named**: the dashboard starts on it, the API fills it in for a request without
one (so a page opened before a deploy still runs till 15:00), and so does the command line
(`--entry-until`, any time from 09:16 to 15:15; `13:00` runs as live). For the desk's day replay (A/B/C,
-ATR600, -ATR600U, -BATR, NIFTY's -NBATR); the 1-hour swing and the MTF swing keep their own entry times
and refuse a time.

Ids: 13:00 adds nothing to the id, so a 13:00 run keeps the id runs had before the setting; any other time
joins it (`|until=15:00`), is stored on the run (`entryUntilIst`, a "till 15:00" tag in the runs list) and
is what the Trade analytics rule check reads. A run stored **without** a time (queued before 2026-12-31)
still means 13:00 to the worker. The VaR yardstick (`deskRunDays`) reads 13:00 runs only (stored as 13:00
or with no time). `replay_session` without a time, as the day check uses it, keeps the rule's 13:00.
Backtest only: the paper and live desks, and the registry mirror, keep 13:00. `tests/test_entry_until.py`.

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

## Every trade replayed under two exits (`what_if.py`)

From 2026-11-25 each backtest trade is also replayed - same contract, fill, stop and ladder
unit, same option minutes - under the **live exit** (`liveRule`: -1R until 1:2, then +1R and one
step behind) and the **1.5R break-even** (`breakevenAt15`: the same plus the stop to cost once up
1.5R), and both results are stored on the trade as `whatIf`. The shadows hold no slot, budget or
day count. The analysis page's trailing what-if shows, for a backtest run: **Current live** and
**SL to 0 at 1.5R** from this replay (exact), then the exit study and the previous rule (modelled
off the ladder). Runs made before this have no replay: re-run them to fill those two rows.

## Trade analytics: exit shapes and A/C filters (`analysis.py`, 2026-12-30)

Two sections of the dashboard's Trade analytics tab, both scored per leg on the whole run and on the
W4 grid's split (first 2/3 of trading days pick, last 1/3 check; a pick needs 30+ pick trades).
**Exit shapes** replay every replayable trade, through the same exit code, fills, spread and charges,
in its own R (entry - its stop: the ATR stop for A / C, the Rs 550 for B): `now` (its rule), `T2` /
`T3` (a fixed target at +2R / +3R; no break-even, no ladder), `W2` / `W3` (no break-even; the stop
stays put until the high reaches +2R / +3R, then sits 1R behind and moves up 1R per further 1R). A
minute that touches stop and target is the stop. **A/C filters** take the A and C trades' stored
results (B untouched) and every combination of: F1 `niftyAgrees` - at the entry minute the last
closed 5-min NIFTY candle closed above (A) / below (C) NIFTY's 21 EMA, the clock kept and seeded as
the runner keeps a stock's (a candle closes when the next one's first minute arrives); F2
`roomToRun` - 2+ five-minute ATRs (`trigger.atrStop.atr`) from the entry price (`trigger.spot`) to
the nearest of the day's seven Fibonacci pivots beyond it (none beyond = kept), with the trades by
room bucket; F3 `way1Only` - `trigger.retracement.path` is "re-break". A filter that cannot be read
(no NIFTY minutes that day, no ATR or path on the trade) is counted as unknown and dropped wherever
that filter is on.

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

## The MTF swing (`--setups MTF-1M`, `MTF-3M`; 2026-12-29)

Stocks that went sideways for a week or two in one of the strongest sectors, bought on Kotak Neo's Margin Trading
Facility (`mtf_swing.py`, `sector_returns.py`). Gaurav's rules; backtest only, long only, one a run, and the range
may be years long. Run it with **Rs 1,20,000** in the account (`--capital 120000`, filled in by the page): half
of it is the Rs 60,000 the rule may use.

| Step | Rule |
|---|---|
| Sectors | The 3 with the best return over 21 sessions (`MTF-1M`, the main one) or 63 (`MTF-3M`), at the close before |
| Point 1 | Every 15-minute close of the last 5 to 10 sessions between S1 and R2 of its own week's Fibonacci pivots. Wicks do not count. The signal day is one of the sessions |
| Point 2 | The 55 EMA crosses over the 144 EMA; the close of that candle is the signal |
| Order | Limit buy at the middle of the heaviest of 24 price rows, from the candle the range began with to the signal. No order if the price is already under it. The signal day is day 1, gone at the close of day 2, or once a candle closes with the 55 under the 144 |
| Size | Rs 10,000 of own money at a flat 4x (Rs 40,000 of stock), 5 positions, one a stock |
| Stop | The second pivot under the entry (at P: S2; between P and R1: S1), of the week it is bought in, fixed |
| Trail | At 2R to 1.5R, at 3R to 2.5R, and on. Nothing before 2R |
| Time | Out at 15:15 on the 10th trading day, the entry day being the 1st |
| Charges | Delivery's, plus 0.041% a day on the borrowed 75% for every calendar day, pledge and unpledge Rs 20 each, DP 0.05% (at least Rs 30), GST (`charges.py` `MTF_RATES`) |

"Check" on the run shows how many signals each rule let through, the trades by exit, year and sector, and the marks.

**What the minutes leave open:** an order fills when the low touches it, so a touch that would not have filled in
the market counts as a trade. The minute it fills in can stop it out but not trail it. The stop is tested before
the trail. A session that opens under the stop sells at the open.

**Limits:**
- The NIFTY 200 list, the sector labels and the free float are today's, for every old year: the older years read
  too well. The 27 stocks in sectors with under 8 members are never traded.
- Kotak's margin differs by stock and has no history, so 4x is assumed throughout. Which Kotak plan he is on is not
  known, so the dearer interest is used; "Trade Free Pro" (9.99% a year) costs about a third less.
- A stock renamed since then has no NSE rows under its old name, so it is missing for those months.
- A position whose stock splits or pays a dividend is followed on the scale of its entry.

`tests/test_mtf_swing.py`.

## NIFTY's afternoon window (`--setups PM-EMA PM-FIB PM-ST`; `run.py afternoon`; 2027-01-01)

Gaurav: "from 1:45 p.m. to 3 p.m. there is a move in Nifty most of the times ... the entry can be from 1:45 to
2:20 and exit till 3 p.m. or 3:15", three strategies on his indicators, each optimised and backtested. He said
yes to all six of: the three rules below; the day's direction as a filter, tested with and without; stop = the
rule's own line, premium capped at Rs 1,000 a lot, the Rs 600 ladder, out at 15:00 or 15:15 (both tested), no
fixed targets; a small grid chosen on Jan-Aug 2026 and checked on Sep-Dec 2026 and on older years; expiry day
traded but reported apart; the baseline study first, the grid as one command on the VPS, and each strategy's
winner becoming its Backtest page setup. `backtest/afternoon.py` has all of it in one place.

Common to the three: NIFTY spot on 5-minute candles from 09:15, the indicators running on across sessions as on
the chart. Entries on the close of a candle that starts at or after 13:45 and closes by 14:20 (13:45 ... 14:15,
so 13:49 ... 14:19), on NIFTY's weekly ATM option - call for a long, put for a short - 1 lot; on expiry day the
contract expiring that day. One trade a rule a day. `dayFilter`: longs only if NIFTY at 13:45 is over the
previous session's close, shorts only under it. The line: a 1-minute NIFTY close beyond it exits at that
minute's option close; the premium may not lose more than Rs 1,000 a lot (floored to the tick, as B-BATR),
tested on each option minute's low; ATR600's ladder - cost at +Rs 900, +Rs 600 locked at +Rs 1,200, every
+Rs 600. Out at `exitIst` on the last option price before it.

| Rule | Entry | Line | Grid |
|---|---|---|---|
| PM-EMA | 21 EMA over the 55; the N candles before all CLOSE within x% of the 21 EMA and over the 55; the candle closes over their highest high and over the 21 (short: mirror) | the 55 EMA, as it moves | N 2/3/4, x 0.05/0.10/0.15% |
| PM-FIB | the day's move = high/low of the candles closed by 13:45 (low first = up), at least m% of NIFTY; after its end a candle reaches the r retracement, none closes past 78.6%, a window candle closes past the previous candle's high, still inside the move (short: mirror); pivot bonus = a desk pivot inside 38.2-61.8% | the 78.6% level | r 38.2/50%, bonus on/off, m 0.3/0.5% |
| PM-ST | 5-min Supertrend (TradingView's) turns in the window (flip), or holds while a candle tests within 0.5 ATR of it and closes its colour beyond it (pullback) | the Supertrend line | period 7/10/14 x 2/3, flip/pullback |

Each also x day filter on/off x out 15:00/15:15: 36 + 32 + 48 = 116 settings. The Backtest page setups are
v1 with the grid's middle values (EMA 3 / 0.10%, FIB 38.2% / no bonus / 0.3%, ST 10x3 flip; filter on, out
15:15); after the grid each takes its winner's and a new version. They run together or apart (book
`pm-afternoon`, one ledger), never with another set; no entries-until, daily limit or top stocks (their own
window, one index).

**`run.py afternoon --from 2022-01-01`** (on the VPS, after 15:15 - it waits out market hours, and ends its
read transaction every day): reads NIFTY's minutes from `--from` (5 years where the archive has them) and
writes LOGS/afternoon-study-<from>_<to>/ (report.txt, grid.csv, baseline.csv) and Mongo `afternoon_study`:

- **the baseline**: the 13:45 -> 15:00 / 15:15 move (median, share over 0.25% / 0.5%), how often it went the
  day's way, against the same 90 minutes at 09:15 / 10:45 / 12:15; expiry days apart, by year; and the yardstick
  - the ATM option the day's way at 13:45, no stop, out 15:00 / 15:15.
- **the grid**: every setting after charges and a 1-tick spread (`--spread-ticks`), split into the older years
  (before `--choose-from`, default 2026-01-01), the months chosen on and the check months (from `--check-from`,
  default 2026-09-01), each with long / short and expiry day / other days. A setting **passes** with 20+ trades
  and a profit in the months chosen on, 8+ trades and a profit in the check months, and no loss in the older
  years when they hold 20+ trades. The winner = the passing setting with the most profit in the months chosen
  on; its trades (and the top 3's) are kept. Also every signal in NIFTY points (spot only: the line and the exit
  time, no option) over every day with minutes, as a check reaching back further than the option minutes.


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
python tests/test_lot_growth.py  lots growing with the ledger: 1 per Rs 35,000, never down, risk scaled per lot
python tests/test_ledger.py      the capital ledger: balance, skips, the 2x account rule
python tests/test_costs.py       realistic costs: spread at close, step-cost gate, fixed capital, run id
python tests/test_day_loss_limit.py  no new trade once the day's closed trades have lost the limit
python tests/test_top_stocks.py  top stocks: the month's first N by rank only, re-picked each month
python tests/test_entry_until.py entries until: 15:00 by default, 13:00 as live, run id, the rule check
python tests/test_charges.py     charges per trade and run.py recharge
python tests/test_what_if.py     every trade under the live exit and the 1.5R break-even
python tests/test_atr600u.py     ATR600U: re-break / 1-min close at the EMA, 0.15% zone, SL capped Rs 1,000
python tests/test_desk_v13.py    the desk's v13 / v9: ATR600U on A and C (+ real pullback first), B unchanged
python tests/test_desk_v14.py    the desk's v14 / v10: the wick rule on A's and C's break and re-break
python tests/test_daycheck.py    run.py daycheck: the desk's day against the archive
python tests/test_candles.py     run.py candles: the traded stocks' 1-minute day + option minutes -> trade_candles
python tests/test_trend_study.py run.py trendstudy: stopped-out trades on days that kept going
python tests/test_hold_study.py  run.py holdstudy: each trade's stock 1-3 sessions on, from the 15:14 close
python tests/test_hour_swing.py  the 1-hour swing: candles, 55 EMA + ATR, ATR/2 SL and ladder, 3-session hold
python tests/test_b_atr.py       B on the ATR stop: B's risk, A and C as the desk, runs with them, setups.ts
python tests/test_nifty_batr.py  -BATR on NIFTY's weekly options: the switches, 1 lot of 65, capped ATR stop, once a day
python tests/test_mtf_swing.py   the MTF swing: sectors, range, cross, volume price, order, stop, trail, a slow second version
python tests/test_afternoon.py   NIFTY's afternoon window: the three rules, the line stop, the grid, the study
python tests/test_analysis.py    Trade analytics: the per-trade review, the what-if groups, the exit shapes and the A/C filters
python tests/test_market_hours.py the worker sits out Mon-Fri 09:15-15:15 IST
```

1,133 checks (1,134 where pymongo is installed), plus, for the live desk, `node scripts/test-live-desk.mjs` (115), `node scripts/test-levels-ts.mjs` (23), `node scripts/test-feed.mjs` (44 - the Kite feed and the 09:00 reminder) and `node scripts/test-gate-ts.mjs` (6 - the Kite rate gates). `test_strategies.py` is the one that keeps the pair honest: each rule can be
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
