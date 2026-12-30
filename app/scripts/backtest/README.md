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

## Backtest-only rule: stronger OI walls (`--setups A-WALL3 B-WALL3 C-WALL3` / `A-WALL5 B-WALL5 C-WALL5`)

As Gaurav specified it on 2026-12-24. The desk's A, B and C exactly as they run live (long v14 / short
v10); only what counts as an OI wall changes. The desk marks a strike at 1.8x, which the OTM side often
carries anyway. Here a wall needs both:

- **ratio** - call OI at least **3x** put OI for a resistance, put OI at least 3x call OI for a support
  (**5x** for -WALL5) - `params.wallRatio`;
- **size** - that side's OI among the **3 highest** of its side in the ATM±8 window -
  `params.wallTopOi`, `levels.top_oi_walls`. 600 calls against 100 puts is 6x but no wall.

It applies to every marked level: the majors and the levels B crosses. The desk's own bar for the major
(5x for R1, R3, S1, S3) stays, so in -WALL3 the 3x decides R2, S2, P and B's crosses. Books `wall-3x`
and `wall-5x`: each leg runs alone or with the others of its book; 3x and 5x are separate runs.
A stronger filter can also **add** a trade: with a weak strike gone, its pivot may pair with another
strike in the band, or another level becomes the major. `tests/test_oi_walls.py`.

## Backtest-only rule: the 1-hour swing (`--setups A-H1 B-H1 C-H1` / `--setups A-H1EQ B-H1EQ`)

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
- **Two books, never one run.** `-H1` buys the ATM option, 1 lot, the ATR straight in premium points
  (as ATR600U), with the option gate and the step-cost gate. The archive holds only the nearest
  monthly, so an option held into its expiry day is out at 15:15 that day (`expiry`) - no roll. One
  whose strike leaves ATM±3 closes `out-of-band` at its last price (overnight, that price is the
  previous evening's). `-H1EQ` buys the stock **for delivery**, no leverage, **Rs 35,000 a trade**
  (`cashPerTradeRupees`; x lots when lots grow), the ATR on the stock's price, delivery charges
  (STT 0.1% both sides, stamp 0.015%; no DP charge). A and B only - a cash short cannot be held
  overnight. With a capital, the 2x rule applies to the stock's value: 3 open trades need Rs 2.1 lakh.
- The EMA and ATR run across sessions and the whole run, seeded once per stock (4 x 55 candles);
  a stock back on the month's list after time off is seeded afresh. A corporate action rescales them
  and closes a position held through it (`corporate-action`). Positions open at the range's end run on
  to their own exit, without new entries. `run.py session` / `daycheck` refuse it (one session is not
  a swing). No what-if shadows.

```
python run.py now --from 2025-12-01 --to 2026-11-30 --setups A-H1 B-H1 C-H1 --capital 70000
python run.py now --from 2025-12-01 --to 2026-11-30 --setups A-H1EQ B-H1EQ --capital 210000
```

`tests/test_hour_swing.py`.

## The quant ideas (`--setups IDEA0`, `A1`, `A1-PB`, `B1`, `B2`, `B2-D1`, `B2-D3`, `B3`, `C1`, `C1-PUT`, `C1-WARN`; 2026-12-25)

Ideas 0, A1, B1, B2, B3 and C1 of `reports/Quant ideas for NIFTY 200 stocks.pdf`. Backtest only, one idea a
run, and the range may be longer than 400 days: they read stock prices, which go back 5 years. The desk's
A, B and C are not changed.

| Setup | What it does |
|---|---|
| `IDEA0` | A study, no trades (`edge_test.py`). How the stock moved after every A, B and C signal, less NIFTY's move, against a random day at the same time, a later minute, random levels and levels without an OI wall. Also written to `LOGS/edge-test-<from>_<to>.csv` |
| `A1` | Highest close of 250 sessions -> buy the next open. Trail 3 daily ATR under the highest close, out at the next open. Size Rs 600 / the stop (`daily_ideas.py`) |
| `A1-PB` | A1 after a pullback to the 21-day EMA and a fresh close over the level that was broken |
| `B1` | Over the 200-day average, 6-month return in the top half: the 3 weakest over 3 sessions, next open. Out after a close over the 5-day average or 5 sessions, emergency stop 3 daily ATR. Rs 35,000, 3 open |
| `B2` | Every B signal in the stock, delivery, Rs 35,000, stop 1 daily ATR, out 15:15 on day 2. `B2-D1` / `B2-D3`: day 1 / day 3 (`stock_ideas.py`) |
| `B3` | B2, only when a win-chance formula says 50% or more |
| `C1` | Every C signal sold short in the stock for the day, stop 1 daily ATR, out 15:15 |
| `C1-PUT` | The same with a bought ATM put, 1 lot, out when the stock reaches that stop |
| `C1-WARN` | B2 without the B signals in a stock whose C signal already fired that day |

**The marks** (`idea_check.py`; "Check" on the run's row, or printed by `run.py now`): above zero after costs,
ahead of the market over the same hours, t above 2 counted on days, good in the first 70% and the last 30% of
the days, above zero with double slippage. The marks count DP Rs 23.60 per delivery sale and slippage (0.05% a
side on a stock, 1% of the premium on an option) themselves; **the run's own P&L column does not**.

**Choices the report left open:**
- B2 day 2 is the main test, fixed before any run; D1 and D3 are records, not a menu to pick the best from.
- One daily ATR = the mean true range of the 14 sessions before. C1's stop is one of them (the report gave none).
- IDEA0 never compares with minutes *before* a signal on the same day: a breakout signal exists only because the
  price had just risen, so those entries would know the future.
- B3 is refitted monthly on trades already finished and takes nothing before it has seen 100.
- A1 has no cap on open trades. With a capital, the most traded stocks come first.
- Dividends, splits and bonuses while a stock is held are followed. Trades still open at the end are closed at
  the last price.

**Limits:**
- A1 and B1 use *today's* NIFTY 200 list for old years too - the archive has no dated lists - so their rupees read
  too well. Trust "against the list" more: it has the same fault on both sides.
- B1's "skip if results are due in 5 days" is not applied: there is no results calendar.
- B2, B3 and C1 trade the stocks whose options were downloaded that month (60 to 100).
- C1 cannot see a stock locked at its upper circuit.

`tests/test_ideas.py`.

## Gamma Blast on NIFTY (`--setups GB4`, `GB3`, `GB1400`; 2026-12-27)

The expiry-day alerts of `app/scripts/gamma_alert`, traded over the archive (`gamma_blast.py`). Backtest only,
one of them a run; NIFTY only, there is no SENSEX in the archive. The score is not a copy: the live script's own
`signals.read` and repeat rule run on the archive's minutes, and a test checks that the same day gets the same
score at every poll.

| Setup | What it buys |
|---|---|
| `GB4` | Every 4/4 alert: 1 lot of the ATM call (up) or put (down). The main test |
| `GB3` | Every 3/4 and 4/4 alert, towards the wall the score is about |
| `GB1400` | The ATM call and the ATM put at 14:00 on every expiry, no score: the yardstick |

- **Entry:** the poll at 14:20 sees the minutes up to 14:19; the trade is bought at the open of 14:21. No entry
  on a poll after 15:10. One trade open at a time, 2 a day.
- **Stop:** 50% of the premium. Once the premium has doubled, half of the highest premium since entry (so the
  entry price at first).
- **Exit:** 15:20 at the latest.
- **Expiry days** come from NSE's own file, so an expiry moved by a holiday is right by itself.

**"Check" on the run's row** gives the average trade after charges and 1% slippage a side, how often each score and
each point came, how far the options ran, and two comparisons: the same option bought at the same minute on the
other expiry days, and every poll sorted by its score. Six marks: above zero after costs, ahead of that same buy, t
above 2 on days, good in the first 70% and the last 30%, above zero with double slippage, above zero without its
best trade. Under 30 trades it says so and judges nothing.

**What the archive cannot give:**
- It holds ATM±10, the live chain every strike. A strike outside is known by its last open interest of today, else
  by yesterday's close, so a bigger wall far away counts as it does live.
- A held contract that leaves ATM±10 is about 500 points in or out of the money: it is priced at what it is worth
  against spot (spot less strike). The check says how many trades needed that.
- No bid/ask: the live script reads the middle of the quote, this the last trade of the minute.
- Days with ATM±5 only are used and counted. Days without minute open interest, or before NSE's file carries the
  lot size (July 2024), are skipped and counted.

The worker loads the scoring once, at its start. A deploy that changes this folder restarts it; after a change in
`app/scripts/gamma_alert` alone: `systemctl restart backtest-worker`.

`tests/test_gamma_blast.py`.

## Removed 2026-12-21

S1-0930 / S1-0945, the entry filters -P15 / -RV5 / -RV3, the sector filters (-SEC1 / -SEC2 / -SEC6 on
the desk, ATR600 and ATR600U, with the sector chain `sectors.py` / `run.py sectors` that fed them) and
NIFTY's -NATR2 - Gaurav, 2026-12-21. Their code, tests and this README's sections on them are on the
branch `archive/removed-strategies-2026-12-21`. The engine's NIFTY path (index options, re-arm, the
day cap across setups, no-expiry-day) stays, unused by any rule now; `tests/test_lot_growth.py` keeps
it exercised with a test-local NIFTY rule. Stored runs of the removed rules stay in Mongo but can no
longer be re-run or analysed.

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
the limit. Only for the rules `replay_session` replays (A/B/C, -ATR600, -ATR600U, -WALL): the others
hold for days or trade once. The run counts the days it was reached and the signals it refused. It
joins the run id only when set (`|daylimit=2500`). Backtest only: the paper and live desks have no
such limit. `tests/test_day_loss_limit.py`.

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
python tests/test_lot_growth.py  lots growing with the ledger: 1 per Rs 35,000, never down, risk scaled per lot
python tests/test_ledger.py      the capital ledger: balance, skips, the 2x account rule
python tests/test_costs.py       realistic costs: spread at close, step-cost gate, fixed capital, run id
python tests/test_day_loss_limit.py  no new trade once the day's closed trades have lost the limit
python tests/test_charges.py     charges per trade and run.py recharge
python tests/test_what_if.py     every trade under the live exit and the 1.5R break-even
python tests/test_atr600u.py     ATR600U: re-break / 1-min close at the EMA, 0.15% zone, SL capped Rs 1,000
python tests/test_desk_v13.py    the desk's v13 / v9: ATR600U on A and C (+ real pullback first), B unchanged
python tests/test_desk_v14.py    the desk's v14 / v10: the wick rule on A's and C's break and re-break
python tests/test_daycheck.py    run.py daycheck: the desk's day against the archive
python tests/test_candles.py     run.py candles: the traded stocks' 1-minute day + option minutes -> trade_candles
python tests/test_trend_study.py run.py trendstudy: stopped-out trades on days that kept going
python tests/test_hold_study.py  run.py holdstudy: each trade's stock 1-3 sessions on, from the 15:14 close
python tests/test_hour_swing.py  the 1-hour swing: candles, 55 EMA + ATR, ATR/2 SL and ladder, 3-session hold, both books
python tests/test_ideas.py       the quant ideas: signals, exits, the short, the score, the edge test, the marks
python tests/test_gamma_blast.py Gamma Blast on NIFTY: the live script's score on the archive, entry, stop, exit, the marks
python tests/test_mtf_swing.py   the MTF swing: sectors, range, cross, volume price, order, stop, trail, a slow second version
python tests/test_analysis.py    Trade analytics on the desk's A: the per-trade review and the what-if groups
python tests/test_market_hours.py the worker sits out Mon-Fri 09:15-15:15 IST
```

1,194 checks, plus, for the live desk, `node scripts/test-live-desk.mjs` (112), `node scripts/test-levels-ts.mjs` (23), `node scripts/test-feed.mjs` (44 - the Kite feed and the 09:00 reminder) and `node scripts/test-gate-ts.mjs` (6 - the Kite rate gates). `test_strategies.py` is the one that keeps the pair honest: each rule can be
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
