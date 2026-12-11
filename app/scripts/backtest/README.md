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

## Backtest-only rule: the NIFTY opening range (`--setups ORB`)

`backtest/orb.py`, defined as `NIFTY_ORB_15M` in `strategies.py`. **Not live**: it has no
counterpart in registry.ts, the drift check never looks at it, and the desk never trades it.

- The range is NIFTY's 09:15–09:29 high and low. From 09:30 the first 1-minute **close** above
  the high buys the ATM call, below the low the ATM put. **One trade a day** — the first break.
- Stop 15 **premium** points under the fill. At +15 it moves to +5, and each further +5 lifts it
  another 5 (+20 → +10, +25 → +15 …). Anything open at 13:00 is closed at 13:00.
- Priced on NIFTY weekly options (nearest expiry, ATM±5), which the downloader stores as its own
  dataset `index_options_1min`. Lot size per contract from the F&O bhavcopy (NIFTY's changed).
- Always a run of its own. It is a different instrument on its own book, so mixing it with the
  stock legs would let their shared three-position cap decide between them.

```
python run.py session --day 2026-10-15 --setups ORB
python run.py now --from 2026-01-01 --to 2026-10-31 --setups ORB
```

## Backtest-only rule: ADR-scaled retrace (`--setups A-ADR B-ADR C-ADR`)

`backtest/adr.py`, defined as `BREAKOUT_RETRACE_21EMA_ADR` / `BREAKDOWN_RETRACE_21EMA_ADR` in
`strategies.py`, tagged **ADR, SL 1:2→1**. **Went live unchanged on 2026-11-15 as long v9 /
short v5**, so `A B C` now replay this same rule; the ADR legs stay as the frozen record of what
was backtested, and `tests/test_adr.py` fails if the two ever differ. One consequence: the mirror
can no longer replay the v8 / v4 percent rule — a comparison against it needs a run made before
the change (every run records the versions it replayed).

- The live rules arm when price comes within **0.4%** of the 21 EMA and enter on a **0.2%** turn
  off the pullback's extreme. Here both are measured in the stock's own **14-session average
  daily range** instead: zone **0.15 ADR**, turn **0.075 ADR**. The minimum pullback and the
  closed-bar kill line ride on the same two numbers, exactly as they do live.
- ADR% = mean of (high − low) / close over the 14 sessions ending the day before, from
  `cm_bhavcopy`; in rupees it is that percent of the previous close. Fixed before 09:15, so no
  look-ahead. A stock with under 14 sessions has no ADR: its A and C legs cannot arm, counted
  under `skipped`.
- Calibrated so the median stock behaves as live: the median 14-session ADR across the desk's 186
  stocks (Mongo `daily_levels`, 7 Sep – 13 Nov 2026) is **2.716%**, so 0.4% = 0.147 ADR and 0.2%
  = 0.074 ADR, rounded to 0.15 / 0.075.
- Everything else is the live long v8 / short v4 as of 2026-11-13 — levels, skews, 13:00
  cutoff, book gate, ₹550 risk, and the SL trail (at 1:2 the SL moves to +1R, then one step
  behind). **B-ADR is setup B unchanged** — it has no retracement % — and is in the run so the
  three legs share the three-position cap as they do live.
- An alternative to A, B and C, not an addition: a run holds one or the other, never both.

```
python run.py session --day 2026-10-15 --setups A-ADR B-ADR C-ADR
python run.py now --from 2026-01-01 --to 2026-10-31 --setups A B C
python run.py now --from 2026-01-01 --to 2026-10-31 --setups A-ADR B-ADR C-ADR
```

Compare the last two: same dates, same cap, only the entry ruler differs. Each ADR trade stores
the band it used under `trigger.adr` (`pct`, `rupees`, `zone`, `turn`).

## Backtest-only rule: stop at the pullback (`--setups A-PB B-PB C-PB`)

`backtest/pullback_stop.py`, defined as `BREAKOUT_RETRACE_21EMA_PB` / `BREAKDOWN_RETRACE_21EMA_PB`
in `strategies.py`, tagged **ADR, SL pullback 550-800**. As Gaurav specified it on 2026-11-15; it
goes live only if it shows a lower drawdown than A/B/C on the same dates.

- **Entry: the live ADR rule (long v9 / short v5), unchanged.** Only where A and C stop moves.
- **Why:** the desk's fixed ₹550 premium stop measured as a 0.19% move in the stock at the
  median — about the size of the 0.075 ADR turn the entry waits for — and sat *above* the
  pullback's own low in 80 of 108 live A/C trades. It stopped trades inside the wiggle they had
  just come out of.
- **Stop:** the stock back at the pullback's low (A) or the rally's high (C) — the lowest 1-minute
  *low* / highest *high* from the minute the pullback reached the EMA zone to the entry minute.
  A 1-minute stock bar touching it ends the trade, **filled at the option's low for that minute**
  (the moment inside the minute is unknown, so the worst price is taken). A crossing on a minute
  the option did not print exits on its next print.
- **R** = distance from entry spot to that extreme × an assumed ATM delta of **0.5** × lot qty.
  Under **₹550** it is raised to ₹550 and the stop moved out to match; over **₹800** the trade is
  not taken and the setup is spent for the day (counted as `stop risk over Rs 800`).
- **Ladder:** the desk's 1:2 → +1R, one step behind, in **that trade's own R**. The stock stop
  guards only the opening rung; after the first move the trade is managed on premium.
- **Backstop:** a premium stop at **1.5R** under the fill, standing in for the exchange SL live
  would rest. Its exits are named `backstop`, not `stop`.
- **B-PB is setup B unchanged** on the fixed ₹550 — it fires on a level cross and has no pullback
  low — and is in the run so the three legs share the cap as they do live.
- Its own book: never in a run with A/B/C or the ADR legs.

```
python run.py now --from 2025-11-10 --to 2026-10-30 --setups A B C
python run.py now --from 2025-11-10 --to 2026-10-30 --setups A-PB B-PB C-PB
```

Same dates, same entry, same cap: only the stop differs. Each A/C trade stores its stop under
`trigger.pullbackStop` (`rupees`, `rawRupees`, `floored`, `extreme`, `level`, `backstop`).

## Backtest-only rule: ADR with a daily loss limit (`--setups A-DL B-DL C-DL`)

Defined as `BREAKOUT_RETRACE_21EMA_DL` / `BREAKDOWN_RETRACE_21EMA_DL` in `strategies.py`, tagged
**ADR, SL 550, day stop 1700**. As Gaurav specified it on 2026-11-15, after the pullback stop
backtested badly: keep the ₹550 stop, add a day stop.

- **The live ADR rule (long v9 / short v5) exactly** — ADR retrace for A and C, B unchanged,
  ₹550 stop, 1:2 → +1R ladder, one step behind.
- **One addition:** once the day's **net P&L on closed trades** is down **₹1,700**, no new trade
  that day. Wins offset losses; open trades do not count, and are left to run on under their own
  stop and ladder. The limit covers all three legs together, like the three-position cap.
- A stop fills at its own price in this replay, so a loss is normally exactly ₹550: three full
  losses are ₹1,650 and ₹1,700 usually trips on the fourth (or the third, when gaps through the
  stop added ₹50+). He chose ₹1,700 over ₹1,650 knowing that.
- Refused signals are counted as `daily loss limit Rs 1700`; the days it was reached as
  `days the Rs 1700 daily loss limit was reached` (both in the run's `refused` / `skipped`).

```
python run.py now --from 2025-11-10 --to 2026-10-30 --setups A B C
python run.py now --from 2025-11-10 --to 2026-10-30 --setups A-DL B-DL C-DL
```

Same dates, same rule: only the day stop differs.

## Backtest-only rule: ADR with a skew threshold per pivot (`--setups A-SK B-SK C-SK`)

Defined as `BREAKOUT_RETRACE_21EMA_SK` / `BREAKDOWN_RETRACE_21EMA_SK` in `strategies.py`, tagged
**ADR, skew 5x R1/R3/S1/S3**, with `levels.pick_major_per_pivot`. As Gaurav specified it on
2026-11-15. **Went live unchanged the same day as long v10 / short v6**; v11 / v7 (19 Nov) added only
the step-cost gate - skip a contract where one price step across the lot costs over 20% of
the risk, the step read from the contract's own prices (`gate.contract_tick`). The -SK legs
stay as the record; `tests/test_pivot_skew.py` fails if live differs from them by anything
else.

- **The live ADR rule (long v9 / short v5)** except how each stock's major level is picked.
  Live: closest-gap confirmed level with skew ≥ 4x (resistance) / ≥ 5x (support).
- Here each pivot has its own bar: **R1, R3, S1, S3 need 5x or more; R2, S2, P qualify at any
  skew** (a confirmed level is already ≥ 1.8x by construction). Closest gap still wins among
  those that qualify — so an R1 at 4.5x is out and the next qualifying level takes its place,
  and an R2 or P at 2x can now be the major. Exactly 5.00x passes, as "above 4x" does live.
- **Setup B's cross candidates are unchanged** — any confirmed level at any skew. The support B
  holds above is the major support, so that follows the new pick.
- The params carry `pivotMinSkew` and drop `resistanceSkew` / `supportSkew`, so the stored record
  never shows a bar this rule does not apply.

```
python run.py now --from 2025-11-10 --to 2026-10-30 --setups A-SK B-SK C-SK
```

Compare with the ADR run on the same dates: only the major-level pick differs. Each trade stores
the level it traded under `trigger.level` (`pivot`, `skew`), so the result can be split by pivot.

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

## Backtest-only rules: ATR600 with the full ATR as the stop (`--setups A-ATRF B-ATRF C-ATRF`)

As Gaurav asked on 2026-12-07: -ATR600 exactly - same entries, cost at +900, the Rs 600 ladder, entries
till 13:00, 3 open - but the stop is the stock's **whole** 5-minute ATR(14), straight off the premium,
for A, B and C (`atrStopDivisor` 1 instead of 3). Three times ATR600's stop distance and rupee risk.
(-ATR1 changed only A, plus A's cost move and cutoff.) `tests/test_atr_full.py`.

**Monthly top-up (ATRF only, 2026-12-07):** on a run with a capital ledger (`--capital 35000`), the
run starts with Rs 35,000 and Rs 35,000 more is paid in on the first trading day of each later month
(`risk.monthlyTopUpRupees`, `ledger.py`). Growing lots count it (70,000 = 2 lots); fixed capital lets
trades use everything paid in so far. A top-up is not profit: the ledger reports `paidIn` and
`profit` = final - paid in, and the deepest fall / days below a high measure trading only.

## Backtest-only rule: setup A, the re-break version (`--setups A-RB`)

As Gaurav specified it on 2026-12-07, on the -ATR600 exit; A only (B and C get their own rules
later). `signals._a_rebreak`, switched on by `params.aRebreak`. After the break of the major
resistance L (P, R1, R2 or R3, picked as live):

- **pullback back under L:** the retrace must reach the EMA zone (the usual 0.15 ADR buffer), then the
  entry is the **first 1-minute close above L** - no entry on the bounce below L, where A enters;
- **pullback stayed above L:** no buffer - price must **touch the 21 EMA** - then the entry is the
  **first 5-minute candle to close above the 21 EMA** (taken at the next minute);
- touching the EMA above L and then going under L switches to the first path;
- **no kill**: a close through the EMA does not end the setup; only an entry or the 13:00 cutoff does.

Each trade's `trigger.retracement.path` says which entry it took (`re-break` / `ema-close`).
`tests/test_a_rebreak.py`.

**C-RB (2026-12-07):** the mirror for C, in the same book (`--setups A-RB C-RB`, or either alone).
After the break of the major support (P, S1, S2 or S3): a rally back **above** it needs the rally to
reach the EMA zone, then the first **1-minute close below** the level; a rally that stayed below needs
price to **touch the 21 EMA**, then the first **5-minute close below** the EMA. No kill; till 13:00;
ATR600 exit. `signals._c_rebreak`, `params.cRebreak`.

**A-RBF / C-RBF (2026-12-07):** the same two entries with A/B/C-ATRF's risk - SL = the full 5-min ATR,
cost at +900, Rs 600 ladder - and its monthly top-up (Rs 35,000 more each month on a capital run).
Book `atr600-rebreak-full`. `tests/test_c_rebreak.py`.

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

## Backtest-only rules: ATR600 + a Bollinger middle-band check (`--setups A-BB5 B-BB5 C-BB5`, `A-BB15 B-BB15 C-BB15`)

As Gaurav specified it on 2026-12-06: the -ATR600 legs exactly (entries, ATR/3 stop, Rs 600 ladder),
with a third check at the signal - a long only while the stock is above the Bollinger middle band, a
short only below it. On the wrong side the signal waits (`runner` `pending`) up to **60 minutes**, never
past the 13:00 entry cutoff, for a **1-minute bar to trade through** the band (high above it for a long,
low below it for a short), and is taken at that minute through the usual checks (book, caps, option,
capital, one trade a stock); otherwise it is dropped (`no middle-band cross within 60 min`).

- Middle band = a **21 EMA** (his choice, not the usual SMA), on **5-minute** (-BB5) or **15-minute**
  (-BB15) bars of the stock, from closed bars, seeded like the EMA. Only the middle band is used.
- -BB5's band is the same line the A/C retrace already uses, so -BB5 differs from -ATR600 little;
  -BB15 is the one that filters.
- Each trade stores `trigger.bollinger` (band at entry, signal time, minutes waited, at the signal / on
  the cross). `tests/test_bollinger.py`.

## Backtest-only rules: NIFTY opening range breakout at 40% (`--setups ORB15-40` / `ORB30` / `ORB45-40`, each alone)

As Gaurav specified it on 2026-12-05, in three range lengths from 09:15 - 15 minutes (ORB15-40,
entries from 09:30), 30 minutes (ORB30, from 09:45) and 45 minutes (ORB45-40, from 10:00); every
other rule identical, the stop included. Its own replay, `backtest/orb30.py`:

- Range = the high and low of NIFTY's 1-minute bars over the window (a missing minute skips the day).
- Buy line = range high + 40% of the range; sell line = range low - 40% of the range.
- From the range's end the first 1-minute **close** beyond a line buys the ATM weekly call (above) or put
  (below), 1 lot, at that minute's close. One trade a day - the first break only.
- Stop = the other side of the range, on NIFTY's price (range low for a call, range high for a put).
- Not in his rules, so defaults: no target (stop or the 15:15 square-off), no entry cutoff before 15:15.

Each trade stores `trigger.openingRange` (high, low, width, both lines, the NIFTY stop, the points at
risk, and since 2026-12-05 `bestPoints` / `worstPoints` - how far NIFTY went for and against the trade
before its exit - and `spotStopAtExit`). `tests/test_orb30.py`.

**Six variants (2026-12-05)**, from the analysis of the ORB15-40 / ORB30 runs (shorts made all the
money, longs lost in all three): ORB15-40 and ORB30 each as
- `...S` shorts only - the day's first break still decides; an upward first break means no trade;
- `...BE` shorts only + the stop to the entry level once NIFTY is 1R in favour (R = entry to stop);
- `...TR` shorts only + that + the stop 1R behind NIFTY's best from then on.
(`ORB15-40S/BE/TR`, `ORB30S/BE/TR`; `params.sides`, `risk.breakevenAtR`, `risk.trailBehindR`.)

## Backtest-only rule: ATR600 on the stock itself (`--setups A-EQ B-EQ C-EQ`)

As Gaurav specified it on 2026-12-04: -ATR600's entries exactly, but the trade buys the stock (long)
or sells it short (short), intraday on 5x margin - no option. `backtest/cash.py`:

- **Stop:** the stock's 5-min ATR(14) per share, never under 0.3% of price.
- **Shares:** min(650 / stop, 2.5 lakh / price, free margin x 5 / price); free margin = the capital
  (the run's ledger balance, else Rs 20,000) less open trades' value / 5; under 1 share -> skipped
  (`not enough margin for 1 share`). With the 0.3% floor the 2.5 lakh cap never binds (650 / 0.3% =
  2.17 lakh).
- **Ladder:** ATR600's Rs 600 steps on the whole position (cost at +900, +600 at +1,200, every +600).
- Flat 15:15, 3 open, no option book gate, no what-if shadows. Equity intraday charges
  (`charges.EQUITY_INTRADAY_RATES`, = charges.ts `BACKTEST_EQUITY_INTRADAY_RATES`).
- A short runs on the price mirrored around 2 x entry; the trade document turns it back.
  `trigger.cash` holds side, stop per share, what bound the size, margin, rupees at risk.

Run it with **Capital = 20000** on the dashboard (the box defaults to 35,000, and a run's ledger
balance is the capital the sizing uses). At Rs 20,000 x 5 = Rs 1 lakh of stock, the margin - not
the Rs 650 - sets the size on most trades. `tests/test_cash.py`.

## Backtest-only rule: NIFTY pivot continuation with OI (`--setups PVC-A1` / `PVC-A2`, each alone)

As Gaurav specified it on 2026-12-04 - continuation trades off the daily Fibonacci pivots, with the
call OI change around them. Its own replay, `backtest/pivot_continuation.py` (docstring = full rule);
needs `option_1min.oi`.

- **Bias:** NIFTY above P -> longs only; below P -> shorts only.
- **Break:** a 5-minute close through a level from at or behind it - longs P/R1/R2/R3, shorts P/S1/S2/S3
  (P counts when coming from the other side).
- **OI:** call OI change since the start of the day (the previous session's bhavcopy OI -> the latest
  minute OI), totalled over the 4 strikes at or beyond the level: long < 0 on the 4 above, short > 0 on
  the 4 below. Checked at the break and again at the entry.
- **Entry:** a later 5-minute candle touches the 21 EMA (low <= EMA long, high >= EMA short), then a
  candle closes beyond the EMA and beyond the touching close: entry at that close, ATM weekly option,
  1 lot. A close back through the level or across P cancels; a newer break that passes OI takes over.
- **Exit:** stop on NIFTY's price at R = 5-min ATR(14) / 1 (PVC-A1) or / 2 (PVC-A2); at +15 NIFTY
  points the stop moves to +10, then +5 per further 5; flat 15:15. 2 a day, one per level, one open.

Each trade stores `trigger.pivotCont` (OI strikes, call OI change at break and entry, P, ATR, R, the
NIFTY stop). `tests/test_pivot_continuation.py`.

## Backtest-only rule: NIFTY OI reversal at pivot + OI levels (`--setups OIS5-A1` ... `OIB10-A3`, each alone)

Built from scratch on 2026-11-30 as Gaurav specified it - not a variant of A/B/C. Its own replay,
`backtest/oi_levels.py` (the docstring has the full rule); needs `option_1min.oi`, so a day without
minute OI is skipped (`no minute open interest for the day`).

- **Levels, each morning:** daily Fibonacci pivots; the previous day's OI of the weekly contract
  over +-10 strikes around the **09:15 open** (so a gap re-sides them); the top-2 call strikes above
  the open and top-2 put strikes below by share of OI, each kept only with a pivot within 50 points.
- **Re-pick:** a same-side strike whose live share is >= 1.2x the weakest level's for 15 minutes
  replaces it (pivot within 50 too).
- **Signal, OI only:** NIFTY within 25 points of a level; zone = strike +-2; change = zone OI now vs
  15 minutes ago. Resistance + call OI up >= threshold -> buy a put; support + put OI up -> buy a
  call. "Both sides" (B) also needs the other side's zone OI down. First signal 09:30.
- **Trade:** 1-ITM weekly option, 1 lot; stop on NIFTY's price at R = 5-min ATR(14) / divisor; at
  +3R the stop moves to +2R, then +5 per 5 NIFTY points; flat 15:15; 2 trades a day (1 on expiry
  day), one per level, one open at a time.

Twelve versions: `OI<S|B><5|10>-A<1|2|3>` = single/both sides x 5%/10% x ATR/1, /2, /3. Each trade
stores `trigger.oiSignal` (zone changes, level source and share, gap at the open, ATR, R, the NIFTY
stop). `riskPerUnit` is R x 0.6 (assumed delta), for the R figures only. `tests/test_oi_levels.py`.

## Lots that grow with the balance (`--capital 35000 --grow-lots`; the dashboard's "Lots grow with balance" box)

As Gaurav asked on 2026-11-29, to see what bigger size does to a year: on a run with a capital
ledger, the balance buys **1 lot per Rs 35,000** (`ledger.LOT_STEP_RUPEES`) - Rs 35,000 is 1 lot,
Rs 70,000 two, Rs 1,05,000 three - read at each entry off the balance of closed trades. The count
**never comes down**: a loss after reaching 2 lots keeps 2 lots.

Each trade's risk is scaled by its lots (`ledger.scale_risk`: `lots`, `rupeesPerTrade`, and the
pullback stop's `minRiskRupees` / `maxRiskRupees`), so stop, target and ladder sit at the same
premium points as at 1 lot - the Rs 600 ladder is Rs 600 a lot, R 650 is Rs 650 a lot. Profit and
charges grow with the quantity. A trade whose premium at that size does not fit in what is free is
skipped (`not enough capital (ledger)`), never taken at fewer lots. Book-wide rupee limits (the -DL
daily loss limit, the -CAP/-35K budget) are not scaled. The NIFTY opening-range rule (ORB) has its
own replay and stays at 1 lot.

Trades record `context.lots`; the ledger's day rows carry `lots`, its report `lotStepRupees` and
`lots`. The lot step joins the run id only when set (`|lotstep=35000`, mirrored in `key.ts`).
`tests/test_lot_growth.py`, `scripts/test-ledger-ts.mjs`.

## Backtest-only rules: NIFTY on the ATR600 exit (`--setups A-NATR2 B-NATR2 C-NATR2`, `A-NATR1 B-NATR1 C-NATR1`, `B-NLVL2`, `B-NLVL1`)

As Gaurav chose them on 2026-11-29, after the A/B/C-NIFTY v1 run (28 Oct 2025 - 13 Nov 2026: 934
trades, 69% at the first stop, 27% stopped inside 5 minutes - the Rs 650 stop is ~10 premium
points). Four books, each its own run:

| Book | Setups | Stop |
|---|---|---|
| `nifty-atr2` | A, B, C on every pivot | NIFTY 5-min ATR(14) / 2 |
| `nifty-atr1` | A, B, C on every pivot | NIFTY 5-min ATR(14) / 1 |
| `nifty-b-levels-atr2` | B only, crossing R1, S1 or S2 | ATR / 2 |
| `nifty-b-levels-atr1` | B only, crossing R1, S1 or S2 | ATR / 1 |

All four: the stop in premium points straight off NIFTY's ATR, the -ATR600 ladder (cost at
+900, +600 locked at +1,200, then every +600); re-arm after every signal (as v1) with at most 2
entries a day across the run's setups (`maxTradesPerDayBook`); **no entries on the weekly expiry
day** (`skipExpiryDay`, counted as `weekly expiry day - no entries`); the day before trades the
current weekly. Next week's contract on those days was asked for, but the archive holds only the
nearest weekly (downloader `INDEX_EXPIRY_FLAG = "WEEK"`, expiry code 1) - revisit when Dhan is
renewed. The pivot filter (`legPivots`, per leg) turns a B signal away when the level it crossed
is not listed (`level R2 not in R1/S1/S2`); it does not count toward the 2. `tests/test_nifty_atr.py`.

## Backtest-only rules: ATR600-F and ATR600-FA, fewer entries (`--setups A-F B-F C-F`, `A-FA B-FA C-FA`)

As Gaurav chose them on 2026-11-28, from the per-setup numbers of A-ATR600 / A-2X: on the -ATR600
rule, two versions run side by side.

- **-F** (book `atr600-f`), each change only where it helped: **A** no move to cost and no new A
  from 12:00; **B** unchanged; **C** skipped when the stock's 5-min ATR is under 0.2% of price.
- **-FA** (book `atr600-fa`), every change everywhere: no move to cost and the 0.2% ATR floor on
  A, B and C; no new A from 12:00.

The floor (`minAtrPct`, per leg) reads the same 5-min ATR the stop is sized from, against the
stock price at the signal; a skipped trade is counted as `stock 5-min ATR under 0.2%`.
`tests/test_atr600_f.py`.

## Backtest-only rules: A with a wider ATR stop (`--setups A-ATR2 B-ATR2 C-ATR2`, `A-ATR1 B-ATR1 C-ATR1`)

After the A analysis of 2026-11-26 (half of A-ATR600's trades stopped, median 9 minutes, the SL
inside the pullback's own wiggle in 75% of them), as Gaurav specified it. On the -ATR600 rule; for
**A only** (`legRisk`, `legCutoffIst`; `strategies.risk_of`, `signals._a_open`):

- SL = the stock's 5-min ATR **/ 2** (-ATR2, book `atr600-a-atr2`) or **/ 1** (-ATR1, book
  `atr600-a-atr1`), in premium points
- **no move to cost** - the ₹600 ladder from +₹1,200 is kept
- **no new A entry from 12:00**

B and C are -ATR600's exactly (ATR/3, cost at +₹900, entries till 13:00). Compare with the
A-ATR600 B-ATR600 C-ATR600 run on the same dates. `tests/test_a_wide.py`.

## Backtest-only rules: A twice a stock, and A behind the option's EMA (`--setups A-2X B-2X C-2X`, `A-OEMA B-OEMA C-OEMA`)

Both on the -ATR600 rule (ATR/3 SL, ₹600 ladder, cost at +₹900), as Gaurav specified them on
2026-11-26; B and C are -ATR600's unchanged, in each run so the legs share the three slots.

- **-2X** (book `atr600-a2x`): A may trade a stock **twice a day**. After the first A trade on a
  stock closes, A re-arms on it (`signals.rearm`) and needs a fresh setup - price back under the
  level, a new break, a new retrace. B and C keep one trade a stock, and a stock B or C traded
  stays closed to A (`signals._can_trade_a`, `maxATradesPerSymbolPerDay`).
- **-OEMA** (book `atr600-aoema`): at the moment A would enter, the ATM option it would buy must
  be **above its own 21 EMA on 1-minute bars** (its closes before the entry minute today, SMA of
  the first 21 then EMA) - checked once; otherwise the setup is lost, counted as
  `option under its 1-min 21 EMA`. Under 21 printed option minutes before the signal (any A before
  about 09:36) there is no EMA and no trade (`option 1-min EMA not ready`). B and C unchecked.

```
python run.py now --from 2025-11-10 --to 2026-11-12 --setups A-2X B-2X C-2X
python run.py now --from 2025-11-10 --to 2026-11-12 --setups A-OEMA B-OEMA C-OEMA
```

Compare both with the A-ATR600 B-ATR600 C-ATR600 run on the same dates. `tests/test_a_variants.py`.

## Every trade replayed under two exits (`what_if.py`)

From 2026-11-25 each backtest trade is also replayed - same contract, fill, stop and ladder
unit, same option minutes - under the **live exit** (`liveRule`: -1R until 1:2, then +1R and one
step behind) and the **1.5R break-even** (`breakevenAt15`: the same plus the stop to cost once up
1.5R), and both results are stored on the trade as `whatIf`. The shadows hold no slot, budget or
day count. The analysis page's trailing what-if shows, for a backtest run: **Current live** and
**SL to 0 at 1.5R** from this replay (exact), then the exit study and the previous rule (modelled
off the ladder). Runs made before this have no replay: re-run them to fill those two rows.

## Backtest-only rule: the -SK legs with an ATR stop (`--setups A-ATR B-ATR C-ATR`, `A-ATR600 B-ATR600 C-ATR600`)

Defined as `BREAKOUT_RETRACE_21EMA_ATR` / `BREAKDOWN_RETRACE_21EMA_ATR` (book `atr-stop`) and
`..._ATR600` (book `atr-stop-600`) in `strategies.py`; the arithmetic is in `atr_stop.py`. As
Gaurav specified it on 2026-11-25.

- **Entries are A-SK / B-SK / C-SK v2 exactly.** Only the stop and the ladder change.
- **SL = the stock's ATR(14) on 5-minute bars / 3, applied straight to the option premium in
  points** - premium 133, ATR 14.40 → SL 128.20. Not converted through a delta. R = that × the
  lot; no ₹550, no floor, no ceiling. A trade's `riskPerUnit` is this stop.
- The ATR is the chart's: true range with the previous bar's close, Wilder-smoothed, seeded with
  the mean of the first 14. Bars run on across sessions - the same three earlier sessions seed it
  as seed the 21 EMA, so the first bar of the day carries the overnight gap. Only closed bars
  count (an entry at 10:02 reads the ATR as of the 09:55 bar). A stock with no ATR yet is turned
  away, counted as `no 5-min ATR yet`.
- **-ATR**: ladder in the trade's own R - cost at +1.5R, +1R locked at +2R, then one rung behind.
- **-ATR600**: the same ladder in fixed ₹600 steps whatever the stop - cost at +₹900, +₹600
  locked at +₹1,200, then every +₹600 (`Position.ladder_unit`). The dashboard's "peak R" counts
  these ₹600 rungs; its actual R (profit / riskPerUnit × qty) is in the ATR stop.
- Each trade stores `trigger.atrStop`: the ATR, the stop in points and rupees, and the ladder unit.
- The spread-of-risk check does not exist in the backtest (no quotes in the archive), and the -SK
  params carry no step-cost gate, so nothing else reads R before entry.

```
python run.py now --from 2025-11-10 --to 2026-10-30 --setups A-ATR B-ATR C-ATR
python run.py now --from 2025-11-10 --to 2026-10-30 --setups A-ATR600 B-ATR600 C-ATR600
```

Compare both with an A-SK B-SK C-SK run on the same dates: the trades taken are the same, only
the exits differ. `tests/test_atr_stop.py`.

## Backtest-only rule: A, B and C on NIFTY (`--setups A-NIFTY B-NIFTY C-NIFTY`)

Defined as `NIFTY_BREAKOUT_RETRACE_21EMA` / `NIFTY_BREAKDOWN_RETRACE_21EMA` in `strategies.py`,
tagged **NIFTY weekly, R 650, 1 per setup/day**, book `nifty-abc`. As Gaurav specified it on
2026-11-21; v2 on 2026-11-23.
On the dashboard: Backtest → Instrument **NIFTY**.

- **The live long v11 / short v7, on one instrument:** NIFTY's weekly options (the nearest
  expiry archived for the day - so the expiring contract on expiry day, 0 DTE).
- **The overnight scan on the index.** Pivots from NIFTY's previous session: high and low from
  its 1-minute bars (`db.index_daily`), close = NSE's official close (`underlying_paise` on the
  OPTIDX rows of the F&O bhavcopy; the last 1-minute close before 2024-07-08). Confirmed by
  the OPTIDX weekly chain's open interest, nearest expiry strictly after the session - the same
  1.8x / ATM±8 / 0.8% band / per-pivot 5x as the stocks. ADR from NIFTY's own 14 sessions.
  Lot size from the bhavcopy (`index_lot_size`). 21 EMA on 5-minute bars, seeded the same way.
- **R = ₹650** a trade at 1 lot (10 points on a 65 lot): 1:2 target ₹1,300, ladder in ₹650 steps.
- **One trade of each setup a day (v2).** A, B and C each trade at most once a day, and only
  when their own setup forms. A leg that fires is spent for the day whether the signal was
  taken or refused (book full, gate), as live. There is no cap across legs, so A firing does
  not use up B - up to three trades a day, **max 3 open**. Entries until 13:00, flat 15:15.
  (v1 re-armed a leg straight after each signal - `rearmAfterSignal` - for any number a day;
  the switch is still in the engine, unused.)
- **The gate** runs its exact checks on the index options (OPTIDX: entry-minute volume, strike
  OI ≥ 3% of the chain's heaviest) and its per-contract proxies; the two monthly stock-liquidity
  proxies do not exist for an index and are skipped (`skipStockLiquidity`).

```
python run.py now --from 2025-11-10 --to 2026-10-30 --setups A-NIFTY B-NIFTY C-NIFTY
```

Trade analysis can split the result by setup, by trade number of the day (1st, 2nd … uncapped)
and by days to expiry (expiry day, 1 … 6, 7+).

## Backtest-only rules: fewer trades on a ₹35k budget (`-CAP`, `-35K`)

As Gaurav specified it on 2026-11-23, to cut the trade count and the drawdown. Both are the
live long v11 / short v7 rule unchanged, plus:

- **`A-CAP B-CAP C-CAP`** (`BREAKOUT_RETRACE_21EMA_CAP` / `BREAKDOWN_RETRACE_21EMA_CAP`, book
  `cap-35k`): at most **3 entries a day across A, B and C together** (first come, first taken;
  `maxTradesPerDayBook`), and **no new entry from 10:30** (`entryCutoffIst`). Trades already
  open run on to their own exit.
- **`B-35K`** (`BREAKOUT_RETRACE_21EMA_B35K`, book `b-35k`): setup B alone, the normal day
  (entries till 13:00, 15 a day).
- **Break-even at 1.5R (v2, 2026-11-23)** - on `-CAP`, `-35K` and `-SK` (v2, changed in place):
  once the premium touches entry + 1.5R, the stop moves to the entry price, cost to cost
  (`breakevenAtR`, `position.move_to_cost`); exit reason `breakeven`. Then 1:2 -> +1R as before.
  Backtest only - the live desk does not do it.
- **Both: a ₹35,000 budget** (`capitalRupees`). A signal whose premium (price × qty) plus the
  premium already in open trades would go over ₹35,000 is skipped - open trades are never closed
  to make room - and does not count toward the day's 3. Max 3 open as always.

```
python run.py now --from 2025-10-23 --to 2026-11-12 --setups A-CAP B-CAP C-CAP
python run.py now --from 2025-10-23 --to 2026-11-12 --setups B-35K
```

## Tests

No database and no network — the pure parts of the engine, plus one whole session replayed against
a stand-in archive:

```
python tests/test_core.py        the rule: ladder, EMA, levels, all three setups
python tests/test_fills.py       stops, the flatten, and the edge of the archive
python tests/test_session.py     one session end to end, the gate, run identity
python tests/test_strategies.py  every leg: A, B and C apart and together, and the shared cap
python tests/test_orb.py         the NIFTY opening range: the break, the points trail, 13:00
python tests/test_adr.py         the ADR variant: the band, live vs ADR on one path, A/B/C-ADR
python tests/test_pullback.py    the pullback stop: R, floor, cap, stock stop, backstop, A/B/C-PB
python tests/test_daily_loss.py  the ₹1,700 day stop: net of closed trades, open trades run on
python tests/test_pivot_skew.py  5x for R1/R3/S1/S3, any for R2/S2/P: the pick, plans, sessions
python tests/test_step_cost.py   v11 / v7: skip when one price step across the lot is over 0.2R
python tests/test_nifty_abc.py   A/B/C-NIFTY: the scan on the index, 1 per setup/day, R 650, 0 DTE, OPTIDX gate
python tests/test_nifty_atr.py   -NATR2/-NATR1/-NLVL: NIFTY ATR stop, re-arm, 2 a day, no expiry day, B pivots
python tests/test_lot_growth.py  lots growing with the ledger: 1 per Rs 35,000, never down, risk scaled per lot
python tests/test_oi_levels.py   NIFTY OI reversal: levels, zone OI, NIFTY-price stop, re-pick, caps
python tests/test_pivot_continuation.py  NIFTY pivot continuation: break, OI, EMA pullback, trail, caps
python tests/test_cash.py         A/B/C-EQ: stock sizing on margin, 0.3% floor, mirrored shorts, equity charges
python tests/test_orb30.py        ORB15-40/ORB30/ORB45-40: range, lines +-40%, close beyond, stop other side
python tests/test_bollinger.py    A/B/C-BB5/-BB15: middle band check, 60-min wait, 1-min cross
python tests/test_costs.py        realistic costs: spread at close, step-cost gate, fixed capital, run id
python tests/test_a_rebreak.py    A-RB: re-break after the retrace / 5-min close over the EMA, no kill
python tests/test_c_rebreak.py    C-RB mirror + A-RBF / C-RBF (full-ATR stop, monthly top-up)
python tests/test_atr600u.py      ATR600U: re-break / 1-min close at the EMA, 0.15% zone, SL capped Rs 1,000
python tests/test_desk_v13.py     the desk's v13 / v9: ATR600U on A and C (+ real pullback first), B unchanged
python tests/test_desk_v14.py     the desk's v14 / v10: the wick rule on A's and C's break and re-break
python tests/test_candles.py      run.py candles: the traded stocks' 1-minute day + option minutes -> trade_candles
python tests/test_atr_full.py     A/B/C-ATRF: ATR600 with SL = the full 5-min ATR
python tests/test_budget_cap.py  -CAP / -35K: 3 a day across setups, 10:30 cut-off, the Rs 35k budget
```

500 checks, plus, for the live desk, `node scripts/test-live-desk.mjs` (76), `node scripts/test-levels-ts.mjs` (20) and `node scripts/test-feed.mjs` (26 - the Kite feed and the 09:00 reminder). `test_strategies.py` is the one that keeps the pair honest: each rule can be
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

```
sudo journalctl -u backtest-worker -f
```
