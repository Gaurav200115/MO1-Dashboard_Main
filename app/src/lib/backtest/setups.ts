import { activeStrategies } from "@/lib/strategy/registry";
import type { SetupId, Side } from "@/lib/strategy/types";

/**
 * The legs a backtest run can replay, derived from the registry rather than
 * listed again here.
 *
 * A run names setups, not strategies. The long rule is two legs joined by an
 * "OR" in its own spec — break a resistance and retrace (A), or hold a support
 * and cross a level (B) — and they are different trades with different reasons
 * for working. Bundled, there is no way to find out which of the two is
 * carrying the result. The short rule (C) was already a strategy of its own.
 *
 * This is a reporting split, not a rule change. Each leg still runs under its
 * own strategy's parameters and version; nothing in registry.ts moves. The
 * Python side mirrors this in `backtest/strategies.py:SETUPS`.
 */
export interface SetupOption {
  setup: SetupId;
  strategy: string;
  strategyName: string;
  version: number;
  label: string;
  /** BOTH: one leg that buys the call or the put, whichever way the range breaks. */
  side: Side | "BOTH";
  /** A long is a bought call and a short a bought put — never a written option. */
  option: "CE" | "PE" | "CE/PE";
  description: string;
  /** Never live — exists only to be backtested. */
  backtestOnly?: boolean;
  /** Replayed in a run of its own, never mixed with the desk's legs. */
  standalone?: boolean;
  /**
   * Which book the leg trades on. A run holds exactly one: the desk's own legs
   * ("desk"), the ADR variant of them ("adr"), the pullback-stop variant
   * ("pullback-stop"), the daily-loss-limit variant ("adr-daily-loss"), the
   * per-pivot skew variant ("adr-pivot-skew"), the 3-a-day / ₹35k variant
   * ("cap-35k"), B alone on ₹35k ("b-35k"), the ATR-stop variants ("atr-stop",
   * "atr-stop-600"), or NIFTY's opening range ("nifty"). Mirrors `book_of` in backtest/strategies.py.
   */
  book: string;
  /** A short label shown beside the leg, e.g. what a variant changes. */
  tag?: string;
  /**
   * What the leg trades: the NIFTY 200 stock options (the default) or NIFTY's
   * own weekly options. The backtest page picks the instrument first and lists
   * only that instrument's legs.
   */
  instrument?: Instrument;
}

export type Instrument = "STOCKS" | "NIFTY";

export function instrumentOf(s: SetupOption): Instrument {
  return s.instrument ?? "STOCKS";
}

/**
 * Rules that are backtested and never traded. They are deliberately not in
 * registry.ts — that file is what the live engine runs — so they are listed
 * here instead. The Python side defines the same rule in
 * `backtest/strategies.py:NIFTY_ORB_15M`; the id, setup and version must match.
 */
const BACKTEST_ONLY: SetupOption[] = [
  {
    setup: "ORB",
    strategy: "nifty-orb-15m",
    strategyName: "NIFTY 15-min Opening Range Breakout",
    version: 1,
    label: "NIFTY opening range break",
    side: "BOTH",
    option: "CE/PE",
    description:
      "NIFTY 09:15–09:29 high/low. First 1-min close above the high buys the ATM call, below " +
      "the low the ATM put; one trade a day. Stop 15 premium points; at +15 it moves to +5, " +
      "then +5 for every further +5. Flat at 13:00.",
    backtestOnly: true,
    standalone: true,
    book: "nifty",
    instrument: "NIFTY",
  },

  /*
   * The ADR variant of the desk's three legs (2026-11-13). The live rules
   * measure the retrace in a fixed percent of price — within 0.4% of the 21 EMA
   * to arm, a 0.2% turn to enter. These measure both in the stock's own
   * 14-session average daily range: zone 0.15 ADR, turn 0.075 ADR, calibrated
   * so the median stock (ADR 2.72%) behaves as the live rule does. Everything
   * else is the live long v8 / short v4, including the SL trail — at 1:2 the SL
   * moves to +1R, then one step behind.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_ADR` / `BREAKDOWN_RETRACE_21EMA_ADR` in
   * backtest/strategies.py; tests/test_adr.py checks these three entries match.
   *
   * Went live unchanged on 2026-11-15 as long v9 / short v5, so A, B and C now
   * replay this same rule. These stay as the record of what was backtested.
   */
  {
    setup: "A-ADR",
    strategy: "breakout-retrace-21ema-adr",
    strategyName: "Level Break → 21 EMA Retrace [ADR, SL 1:2→1]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A with the retrace measured in the stock's 14-session ADR: arms within 0.15 ADR " +
      "of the 21 EMA, enters on a 0.075 ADR turn off the low. SL trails from 1:2 to +1R, then " +
      "one step behind. Same rule as live setup A since long v9.",
    backtestOnly: true,
    book: "adr",
    tag: "ADR · SL 1:2→1",
  },
  {
    setup: "B-ADR",
    strategy: "breakout-retrace-21ema-adr",
    strategyName: "Level Break → 21 EMA Retrace [ADR, SL 1:2→1]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B unchanged — it has no retracement % to scale. In the ADR run so the three legs " +
      "share the three-position cap as they do live. SL trails from 1:2 to +1R, then one step " +
      "behind. Same rule as live setup B since long v9.",
    backtestOnly: true,
    book: "adr",
    tag: "ADR · SL 1:2→1",
  },
  {
    setup: "C-ADR",
    strategy: "breakdown-retrace-21ema-adr",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ADR, SL 1:2→1]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C with the retrace measured in the stock's 14-session ADR: arms within 0.15 ADR " +
      "of the 21 EMA, enters on a 0.075 ADR turn off the rally high. SL trails from 1:2 to " +
      "+1R, then one step behind. Same rule as live setup C since short v5.",
    backtestOnly: true,
    book: "adr",
    tag: "ADR · SL 1:2→1",
  },

  /*
   * The pullback stop (2026-11-15). The live ADR entry unchanged; setups A and C
   * stop where the setup is proven wrong instead of a fixed ₹550 of premium —
   * the stock back at the pullback's low (A) or the rally's high (C). R is what
   * that costs at 1 lot (distance × 0.5 delta × lot), raised to ₹550 when
   * smaller; over ₹800 the trade is skipped. The 1:2 ladder steps in that R, and
   * a 1.5R premium backstop stands in for the exchange SL. B has no pullback, so
   * B-PB is B on the fixed ₹550.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_PB` / `BREAKDOWN_RETRACE_21EMA_PB` in
   * backtest/strategies.py; tests/test_pullback.py checks these three entries match.
   */
  {
    setup: "A-PB",
    strategy: "breakout-retrace-21ema-pbsl",
    strategyName: "Level Break → 21 EMA Retrace [ADR, SL pullback ₹550–800]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Live setup A's ADR entry. Stop: the stock back at the pullback low, sized at 1 lot " +
      "(distance × 0.5 × lot), raised to ₹550, skipped over ₹800. SL trails from 1:2 to +1R " +
      "in that R; 1.5R premium backstop.",
    backtestOnly: true,
    book: "pullback-stop",
    tag: "SL pullback ₹550–800",
  },
  {
    setup: "B-PB",
    strategy: "breakout-retrace-21ema-pbsl",
    strategyName: "Level Break → 21 EMA Retrace [ADR, SL pullback ₹550–800]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B unchanged on the fixed ₹550 stop — it fires on a level cross and has no " +
      "pullback low. In the run so the three legs share the three-position cap as they do live.",
    backtestOnly: true,
    book: "pullback-stop",
    tag: "SL pullback ₹550–800",
  },
  {
    setup: "C-PB",
    strategy: "breakdown-retrace-21ema-pbsl",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ADR, SL pullback ₹550–800]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Live setup C's ADR entry. Stop: the stock back at the rally high, sized at 1 lot " +
      "(distance × 0.5 × lot), raised to ₹550, skipped over ₹800. SL trails from 1:2 to +1R " +
      "in that R; 1.5R premium backstop.",
    backtestOnly: true,
    book: "pullback-stop",
    tag: "SL pullback ₹550–800",
  },

  /*
   * ADR with a daily loss limit (2026-11-15). The live ADR rule (long v9 /
   * short v5) exactly — ₹550 stop, 1:2 → +1R ladder — plus one addition: once
   * the day's net P&L on closed trades is down ₹1,700, no new trade that day.
   * Wins offset losses; trades already open run on under their own stops.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_DL` / `BREAKDOWN_RETRACE_21EMA_DL` in
   * backtest/strategies.py; tests/test_daily_loss.py checks these three entries match.
   */
  {
    setup: "A-DL",
    strategy: "breakout-retrace-21ema-adr-dll",
    strategyName: "Level Break → 21 EMA Retrace [ADR, SL 550, day stop 1700]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Live setup A (ADR retrace, ₹550 SL, 1:2 → +1R ladder). No new trades once the day's net " +
      "P&L on closed trades is down ₹1,700; open trades run on.",
    backtestOnly: true,
    book: "adr-daily-loss",
    tag: "ADR · day stop ₹1,700",
  },
  {
    setup: "B-DL",
    strategy: "breakout-retrace-21ema-adr-dll",
    strategyName: "Level Break → 21 EMA Retrace [ADR, SL 550, day stop 1700]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Live setup B (₹550 SL, 1:2 → +1R ladder), under the same ₹1,700 daily loss limit as A " +
      "and C — the limit is on the whole day, all three legs together.",
    backtestOnly: true,
    book: "adr-daily-loss",
    tag: "ADR · day stop ₹1,700",
  },
  {
    setup: "C-DL",
    strategy: "breakdown-retrace-21ema-adr-dll",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ADR, SL 550, day stop 1700]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Live setup C (ADR retrace, ₹550 SL, 1:2 → +1R ladder). No new trades once the day's net " +
      "P&L on closed trades is down ₹1,700; open trades run on.",
    backtestOnly: true,
    book: "adr-daily-loss",
    tag: "ADR · day stop ₹1,700",
  },

  /*
   * ADR with a skew threshold per pivot (2026-11-15). The ADR rule, except how
   * each stock's major level is picked: R1, R3, S1 and S3 need a skew of 5x or
   * more, R2, S2 and P qualify at any skew, and the closest-gap qualifying level
   * wins (v9 / v5: 4x for any resistance, 5x for any support). Setup B's crossed
   * levels are unchanged.
   *
   * Went live unchanged on 2026-11-15 as long v10 / short v6; v11 / v7 then added
   * only the step-cost gate. v2 (2026-11-23, backtest only): the stop moves to the
   * entry price once the trade is up 1.5R - cost to cost. -CAP / -35K v2 too.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_SK` / `BREAKDOWN_RETRACE_21EMA_SK` in
   * backtest/strategies.py; tests/test_pivot_skew.py checks these three entries match.
   */
  {
    setup: "A-SK",
    strategy: "breakout-retrace-21ema-adr-pskew",
    strategyName: "Level Break → 21 EMA Retrace [ADR, skew 5x R1/R3/S1/S3]",
    version: 2,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Live setup A, but the major resistance needs 5x skew if it is R1 or R3, and any skew if " +
      "it is R2 or P; closest gap wins. ADR retrace, ₹550 SL, 1:2 → +1R ladder. v2: SL to cost once up 1.5R.",
    backtestOnly: true,
    book: "adr-pivot-skew",
    tag: "ADR · skew 5x R1/R3/S1/S3 · BE 1.5R",
  },
  {
    setup: "B-SK",
    strategy: "breakout-retrace-21ema-adr-pskew",
    strategyName: "Level Break → 21 EMA Retrace [ADR, skew 5x R1/R3/S1/S3]",
    version: 2,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Live setup B: still crosses any confirmed level at any skew. The support it holds above " +
      "is the major support under the per-pivot rule (5x for S1/S3, any skew for S2/P). v2: SL to cost once up 1.5R.",
    backtestOnly: true,
    book: "adr-pivot-skew",
    tag: "ADR · skew 5x R1/R3/S1/S3 · BE 1.5R",
  },
  {
    setup: "C-SK",
    strategy: "breakdown-retrace-21ema-adr-pskew",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ADR, skew 5x R1/R3/S1/S3]",
    version: 2,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Live setup C, but the major support needs 5x skew if it is S1 or S3, and any skew if " +
      "it is S2 or P; closest gap wins. ADR retrace, ₹550 SL, 1:2 → +1R ladder. v2: SL to cost once up 1.5R.",
    backtestOnly: true,
    book: "adr-pivot-skew",
    tag: "ADR · skew 5x R1/R3/S1/S3 · BE 1.5R",
  },

  /*
   * The live A, B and C on NIFTY (2026-11-21). Long v11 / short v7 run on NIFTY's
   * weekly options instead of the stocks: pivots from NIFTY's previous session,
   * confirmed by the NIFTY weekly chain's OI; ADR from NIFTY's own range; 21 EMA
   * on 5-minute bars. R is ₹650 (1:2 target ₹1,300, ladder in ₹650 steps). v2
   * (2026-11-23): A, B and C each trade at most once a day, only when the setup
   * forms; max 3 open. (v1 re-armed after every signal.) Expiry day trades the
   * expiring weekly.
   *
   * Python: `NIFTY_BREAKOUT_RETRACE_21EMA` / `NIFTY_BREAKDOWN_RETRACE_21EMA` in
   * backtest/strategies.py; tests/test_nifty_abc.py checks these three entries match.
   */
  {
    setup: "A-NIFTY",
    strategy: "nifty-breakout-retrace-21ema",
    strategyName: "NIFTY Level Break → 21 EMA Retrace [NIFTY weekly, R 650, 1 per setup/day]",
    version: 2,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Live setup A on NIFTY: breaks NIFTY's major resistance (pivots + weekly-chain OI), " +
      "retraces to the 5-min 21 EMA, enters on the ADR turn. ATM weekly call, ₹650 SL, " +
      "1:2 → +1R ladder. At most one A trade a day, only when the setup forms.",
    backtestOnly: true,
    book: "nifty-abc",
    tag: "NIFTY · R ₹650 · 1 per setup/day",
    instrument: "NIFTY",
  },
  {
    setup: "B-NIFTY",
    strategy: "nifty-breakout-retrace-21ema",
    strategyName: "NIFTY Level Break → 21 EMA Retrace [NIFTY weekly, R 650, 1 per setup/day]",
    version: 2,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Live setup B on NIFTY: holding above the major support, crosses another confirmed level " +
      "above the 21 EMA. ATM weekly call, ₹650 SL. At most one B trade a day.",
    backtestOnly: true,
    book: "nifty-abc",
    tag: "NIFTY · R ₹650 · 1 per setup/day",
    instrument: "NIFTY",
  },
  {
    setup: "C-NIFTY",
    strategy: "nifty-breakdown-retrace-21ema",
    strategyName: "NIFTY Support Break → 21 EMA Retrace (Short) [NIFTY weekly, R 650, 1 per setup/day]",
    version: 2,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Live setup C on NIFTY: breaks the major support, rallies to the 5-min 21 EMA, enters on " +
      "the ADR roll-over. ATM weekly put, ₹650 SL, 1:2 → +1R ladder. At most one C trade a day.",
    backtestOnly: true,
    book: "nifty-abc",
    tag: "NIFTY · R ₹650 · 1 per setup/day",
    instrument: "NIFTY",
  },

  /*
   * Fewer trades, less drawdown (2026-11-23). Both on the live long v11 / short v7
   * rule unchanged, both under a ₹35,000 budget: a signal whose premium plus the
   * premium already in open trades would go over ₹35k is skipped (open trades are
   * never closed to make room) and does not count toward the day. Max 3 open.
   *   -CAP  A, B, C: at most 3 entries a day across all three, none from 10:30.
   *   -35K  B only, the normal day (till 13:00, the usual 15 a day).
   *
   * Python: `BREAKOUT_RETRACE_21EMA_CAP` / `BREAKDOWN_RETRACE_21EMA_CAP` /
   * `BREAKOUT_RETRACE_21EMA_B35K` in backtest/strategies.py;
   * tests/test_budget_cap.py checks these four entries match.
   */
  {
    setup: "A-CAP",
    strategy: "breakout-retrace-21ema-cap",
    strategyName: "Level Break → 21 EMA Retrace [3 a day till 10:30, ₹35k]",
    version: 2,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Live setup A. At most 3 entries a day across A, B and C (first come), none from 10:30. " +
      "₹35k budget: a trade that would put more than ₹35k of premium in open trades is skipped. v2: SL to cost once up 1.5R.",
    backtestOnly: true,
    book: "cap-35k",
    tag: "3 a day till 10:30 · ₹35k · BE 1.5R",
  },
  {
    setup: "B-CAP",
    strategy: "breakout-retrace-21ema-cap",
    strategyName: "Level Break → 21 EMA Retrace [3 a day till 10:30, ₹35k]",
    version: 2,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Live setup B. At most 3 entries a day across A, B and C (first come), none from 10:30. " +
      "₹35k budget: a trade that would put more than ₹35k of premium in open trades is skipped. v2: SL to cost once up 1.5R.",
    backtestOnly: true,
    book: "cap-35k",
    tag: "3 a day till 10:30 · ₹35k · BE 1.5R",
  },
  {
    setup: "C-CAP",
    strategy: "breakdown-retrace-21ema-cap",
    strategyName: "Support Break → 21 EMA Retrace (Short) [3 a day till 10:30, ₹35k]",
    version: 2,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Live setup C. At most 3 entries a day across A, B and C (first come), none from 10:30. " +
      "₹35k budget: a trade that would put more than ₹35k of premium in open trades is skipped. v2: SL to cost once up 1.5R.",
    backtestOnly: true,
    book: "cap-35k",
    tag: "3 a day till 10:30 · ₹35k · BE 1.5R",
  },
  {
    setup: "B-35K",
    strategy: "breakout-retrace-21ema-b35k",
    strategyName: "Support Hold → Level Cross [B only, ₹35k]",
    version: 2,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Live setup B alone, the normal day (entries till 13:00). ₹35k budget: a trade that would " +
      "put more than ₹35k of premium in open trades is skipped. Max 3 open. v2: SL to cost once up 1.5R.",
    backtestOnly: true,
    book: "b-35k",
    tag: "B only · ₹35k · BE 1.5R",
  },

  /*
   * The -SK legs with an ATR stop (2026-11-25). Entries are A/B/C-SK v2 exactly;
   * the SL is the stock's ATR(14) on 5-minute bars / 3, applied straight to the
   * option premium in points, so R = ATR/3 × lot - no ₹550, no floor, no ceiling.
   *   -ATR     ladder in the trade's own R: cost at +1.5R, +1R at +2R, then one behind
   *   -ATR600  the same ladder in fixed ₹600 steps: cost at +900, +600 at +1,200 ...
   *
   * Python: `BREAKOUT_RETRACE_21EMA_ATR` / `_ATR600` and the BREAKDOWN pair in
   * backtest/strategies.py; tests/test_atr_stop.py checks these six entries match.
   */
  {
    setup: "A-ATR",
    strategy: "breakout-retrace-21ema-atr",
    strategyName: "Level Break → 21 EMA Retrace [ATR/3 SL, ladder in own R]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A-SK (per-pivot skew, ADR retrace). " +
      "SL = the stock's 5-min ATR(14) / 3, in option premium points (ATR 14.40 → SL 4.80 under the fill); R = that × lot. No ₹550. " +
      "Ladder in the trade's own R: SL to cost at +1.5R, +1R locked at +2R, then one rung behind.",
    backtestOnly: true,
    book: "atr-stop",
    tag: "ATR/3 SL · ladder in own R · BE 1.5R",
  },
  {
    setup: "B-ATR",
    strategy: "breakout-retrace-21ema-atr",
    strategyName: "Level Break → 21 EMA Retrace [ATR/3 SL, ladder in own R]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B-SK. " +
      "SL = the stock's 5-min ATR(14) / 3, in option premium points (ATR 14.40 → SL 4.80 under the fill); R = that × lot. No ₹550. " +
      "Ladder in the trade's own R: SL to cost at +1.5R, +1R locked at +2R, then one rung behind.",
    backtestOnly: true,
    book: "atr-stop",
    tag: "ATR/3 SL · ladder in own R · BE 1.5R",
  },
  {
    setup: "C-ATR",
    strategy: "breakdown-retrace-21ema-atr",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR/3 SL, ladder in own R]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C-SK (per-pivot skew, ADR retrace). " +
      "SL = the stock's 5-min ATR(14) / 3, in option premium points (ATR 14.40 → SL 4.80 under the fill); R = that × lot. No ₹550. " +
      "Ladder in the trade's own R: SL to cost at +1.5R, +1R locked at +2R, then one rung behind.",
    backtestOnly: true,
    book: "atr-stop",
    tag: "ATR/3 SL · ladder in own R · BE 1.5R",
  },
  {
    setup: "A-ATR600",
    strategy: "breakout-retrace-21ema-atr600",
    strategyName: "Level Break → 21 EMA Retrace [ATR/3 SL, ladder Rs 600]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A-SK (per-pivot skew, ADR retrace). " +
      "SL = the stock's 5-min ATR(14) / 3, in option premium points (ATR 14.40 → SL 4.80 under the fill); R = that × lot. No ₹550. " +
      "Ladder in fixed ₹600 steps: SL to cost at +₹900, +₹600 locked at +₹1,200, then every +₹600.",
    backtestOnly: true,
    book: "atr-stop-600",
    tag: "ATR/3 SL · ladder ₹600 · BE ₹900",
  },
  {
    setup: "B-ATR600",
    strategy: "breakout-retrace-21ema-atr600",
    strategyName: "Level Break → 21 EMA Retrace [ATR/3 SL, ladder Rs 600]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B-SK. " +
      "SL = the stock's 5-min ATR(14) / 3, in option premium points (ATR 14.40 → SL 4.80 under the fill); R = that × lot. No ₹550. " +
      "Ladder in fixed ₹600 steps: SL to cost at +₹900, +₹600 locked at +₹1,200, then every +₹600.",
    backtestOnly: true,
    book: "atr-stop-600",
    tag: "ATR/3 SL · ladder ₹600 · BE ₹900",
  },
  {
    setup: "C-ATR600",
    strategy: "breakdown-retrace-21ema-atr600",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR/3 SL, ladder Rs 600]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C-SK (per-pivot skew, ADR retrace). " +
      "SL = the stock's 5-min ATR(14) / 3, in option premium points (ATR 14.40 → SL 4.80 under the fill); R = that × lot. No ₹550. " +
      "Ladder in fixed ₹600 steps: SL to cost at +₹900, +₹600 locked at +₹1,200, then every +₹600.",
    backtestOnly: true,
    book: "atr-stop-600",
    tag: "ATR/3 SL · ladder ₹600 · BE ₹900",
  },

  /*
   * Two changes to setup A on the -ATR600 rule (2026-11-26). B and C are
   * -ATR600's unchanged, in the run so the legs share the three slots.
   *   -2X    A may trade a stock twice a day: after the first A trade closes, A
   *          needs a fresh break + retrace. B and C keep one a stock.
   *   -OEMA  A enters only if the ATM option is above its own 1-min 21 EMA at
   *          the moment A fires; otherwise the setup is lost for the day.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_A2X` / `_AOEMA` and the BREAKDOWN pair in
   * backtest/strategies.py; tests/test_a_variants.py checks these six entries match.
   */
  {
    setup: "A-2X",
    strategy: "breakout-retrace-21ema-atr600-a2x",
    strategyName: "Level Break → 21 EMA Retrace [ATR600, A twice a stock]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A on ATR600, up to 2 trades a stock a day: once the first A trade closes, A re-arms and needs a " +
      "fresh break + retrace. ATR/3 SL, ₹600 ladder, cost at +₹900.",
    backtestOnly: true,
    book: "atr600-a2x",
    tag: "ATR600 · A ×2 a stock",
  },
  {
    setup: "B-2X",
    strategy: "breakout-retrace-21ema-atr600-a2x",
    strategyName: "Level Break → 21 EMA Retrace [ATR600, A twice a stock]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B-ATR600 unchanged (one a stock), run beside A-2X so the legs share the three slots.",
    backtestOnly: true,
    book: "atr600-a2x",
    tag: "ATR600 · A ×2 a stock",
  },
  {
    setup: "C-2X",
    strategy: "breakdown-retrace-21ema-atr600-a2x",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR600, A twice a stock]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C-ATR600 unchanged (one a stock), run beside A-2X so the legs share the three slots.",
    backtestOnly: true,
    book: "atr600-a2x",
    tag: "ATR600 · A ×2 a stock",
  },
  {
    setup: "A-OEMA",
    strategy: "breakout-retrace-21ema-atr600-aoema",
    strategyName: "Level Break → 21 EMA Retrace [ATR600, A needs option > 1-min 21 EMA]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A on ATR600, but at the moment A would enter the ATM option must be above its own 1-min 21 EMA; " +
      "if not, the setup is lost for the day. ATR/3 SL, ₹600 ladder, cost at +₹900.",
    backtestOnly: true,
    book: "atr600-aoema",
    tag: "ATR600 · A option > 1m EMA",
  },
  {
    setup: "B-OEMA",
    strategy: "breakout-retrace-21ema-atr600-aoema",
    strategyName: "Level Break → 21 EMA Retrace [ATR600, A needs option > 1-min 21 EMA]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B-ATR600 unchanged (no option EMA check), run beside A-OEMA so the legs share the three slots.",
    backtestOnly: true,
    book: "atr600-aoema",
    tag: "ATR600 · A option > 1m EMA",
  },
  {
    setup: "C-OEMA",
    strategy: "breakdown-retrace-21ema-atr600-aoema",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR600, A needs option > 1-min 21 EMA]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C-ATR600 unchanged (no option EMA check), run beside A-OEMA so the legs share the three slots.",
    backtestOnly: true,
    book: "atr600-aoema",
    tag: "ATR600 · A option > 1m EMA",
  },

  /*
   * Setup A with a wider ATR stop (2026-11-26). For A only: SL = the stock's
   * 5-min ATR / 2 (-ATR2) or / 1 (-ATR1) in premium points, no move to cost,
   * no new entry from 12:00. B and C are -ATR600's exactly.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_ATR2` / `_ATR1` and the BREAKDOWN pair in
   * backtest/strategies.py; tests/test_a_wide.py checks these six entries match.
   */
  {
    setup: "A-ATR2",
    strategy: "breakout-retrace-21ema-atr600-a2",
    strategyName: "Level Break → 21 EMA Retrace [ATR600, A: SL ATR/2, no cost move, none after 12:00]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A on ATR600 with a wider SL: the stock's 5-min ATR / 2 in option premium points. No move to " +
      "cost (₹600 ladder from +₹1,200 kept), and no new A entry from 12:00.",
    backtestOnly: true,
    book: "atr600-a-atr2",
    tag: "ATR600 · A SL ATR/2 · no cost · A till 12:00",
  },
  {
    setup: "B-ATR2",
    strategy: "breakout-retrace-21ema-atr600-a2",
    strategyName: "Level Break → 21 EMA Retrace [ATR600, A: SL ATR/2, no cost move, none after 12:00]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B-ATR600 unchanged (ATR/3 SL, cost at +₹900, till 13:00), run beside A-ATR2 so the legs share the three slots.",
    backtestOnly: true,
    book: "atr600-a-atr2",
    tag: "ATR600 · A SL ATR/2 · no cost · A till 12:00",
  },
  {
    setup: "C-ATR2",
    strategy: "breakdown-retrace-21ema-atr600-a2",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR600, A: SL ATR/2, no cost move, none after 12:00]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C-ATR600 unchanged (ATR/3 SL, cost at +₹900, till 13:00), run beside A-ATR2 so the legs share the three slots.",
    backtestOnly: true,
    book: "atr600-a-atr2",
    tag: "ATR600 · A SL ATR/2 · no cost · A till 12:00",
  },
  {
    setup: "A-ATR1",
    strategy: "breakout-retrace-21ema-atr600-a1",
    strategyName: "Level Break → 21 EMA Retrace [ATR600, A: SL ATR/1, no cost move, none after 12:00]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A on ATR600 with a wider SL: the stock's 5-min ATR / 1 in option premium points. No move to " +
      "cost (₹600 ladder from +₹1,200 kept), and no new A entry from 12:00.",
    backtestOnly: true,
    book: "atr600-a-atr1",
    tag: "ATR600 · A SL ATR/1 · no cost · A till 12:00",
  },
  {
    setup: "B-ATR1",
    strategy: "breakout-retrace-21ema-atr600-a1",
    strategyName: "Level Break → 21 EMA Retrace [ATR600, A: SL ATR/1, no cost move, none after 12:00]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B-ATR600 unchanged (ATR/3 SL, cost at +₹900, till 13:00), run beside A-ATR1 so the legs share the three slots.",
    backtestOnly: true,
    book: "atr600-a-atr1",
    tag: "ATR600 · A SL ATR/1 · no cost · A till 12:00",
  },
  {
    setup: "C-ATR1",
    strategy: "breakdown-retrace-21ema-atr600-a1",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR600, A: SL ATR/1, no cost move, none after 12:00]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C-ATR600 unchanged (ATR/3 SL, cost at +₹900, till 13:00), run beside A-ATR1 so the legs share the three slots.",
    backtestOnly: true,
    book: "atr600-a-atr1",
    tag: "ATR600 · A SL ATR/1 · no cost · A till 12:00",
  },

  /*
   * Fewer, better entries on ATR600 (2026-11-28), two versions side by side:
   *   -F   A: no move to cost, no A from 12:00. B: unchanged. C: skip a stock whose
   *        5-min ATR is under 0.2% of price.
   *   -FA  A, B, C: no move to cost and the 0.2% ATR floor. A: none from 12:00.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_F` / `_FA` and the BREAKDOWN pair in
   * backtest/strategies.py; tests/test_atr600_f.py checks these six entries match.
   */
  {
    setup: "A-F",
    strategy: "breakout-retrace-21ema-atr600-f",
    strategyName: "Level Break → 21 EMA Retrace [ATR600-F: A no cost move + till 12:00, C ATR >= 0.2%]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A on ATR600 (ATR/3 SL, ₹600 ladder) with no move to cost and no new A entry from 12:00.",
    backtestOnly: true,
    book: "atr600-f",
    tag: "ATR600-F · A no cost, till 12:00",
  },
  {
    setup: "B-F",
    strategy: "breakout-retrace-21ema-atr600-f",
    strategyName: "Level Break → 21 EMA Retrace [ATR600-F: A no cost move + till 12:00, C ATR >= 0.2%]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B-ATR600 unchanged (cost at +₹900 kept, no ATR floor).",
    backtestOnly: true,
    book: "atr600-f",
    tag: "ATR600-F · B unchanged",
  },
  {
    setup: "C-F",
    strategy: "breakdown-retrace-21ema-atr600-f",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR600-F: A no cost move + till 12:00, C ATR >= 0.2%]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C-ATR600, but a trade is skipped when the stock's 5-min ATR is under 0.2% of its price. Cost at +₹900 kept.",
    backtestOnly: true,
    book: "atr600-f",
    tag: "ATR600-F · C ATR ≥ 0.2%",
  },
  {
    setup: "A-FA",
    strategy: "breakout-retrace-21ema-atr600-fa",
    strategyName: "Level Break → 21 EMA Retrace [ATR600-FA: all no cost move + ATR >= 0.2%, A till 12:00]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A on ATR600: no move to cost, no new A from 12:00, and skipped when the stock's 5-min ATR is under 0.2%.",
    backtestOnly: true,
    book: "atr600-fa",
    tag: "ATR600-FA · all filters",
  },
  {
    setup: "B-FA",
    strategy: "breakout-retrace-21ema-atr600-fa",
    strategyName: "Level Break → 21 EMA Retrace [ATR600-FA: all no cost move + ATR >= 0.2%, A till 12:00]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B on ATR600: no move to cost, skipped when the stock's 5-min ATR is under 0.2%.",
    backtestOnly: true,
    book: "atr600-fa",
    tag: "ATR600-FA · all filters",
  },
  {
    setup: "C-FA",
    strategy: "breakdown-retrace-21ema-atr600-fa",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR600-FA: all no cost move + ATR >= 0.2%, A till 12:00]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C on ATR600: no move to cost, skipped when the stock's 5-min ATR is under 0.2%.",
    backtestOnly: true,
    book: "atr600-fa",
    tag: "ATR600-FA · all filters",
  },

  /*
   * NIFTY on the ATR600 exit (2026-11-29), after the A/B/C-NIFTY v1 analysis (69% of
   * trades at the first stop). Four books: A/B/C on every pivot, or B alone at R1/S1/S2,
   * each with the stop at NIFTY's 5-min ATR / 2 or / 1 in premium points; ₹600 ladder,
   * re-arm, 2 entries a day, no entries on the weekly expiry day.
   *
   * Python: `NIFTY_*_NATR2` / `_NATR1` / `NIFTY_B_LEVELS_NLVL2` / `_NLVL1` in
   * backtest/strategies.py; tests/test_nifty_atr.py checks these eight entries match.
   */
  {
    setup: "A-NATR2",
    strategy: "nifty-breakout-retrace-21ema-atr2",
    strategyName: "NIFTY Level Break → 21 EMA Retrace [NIFTY, ATR/2 SL, ladder Rs 600, 2 a day, no expiry day]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A on NIFTY weekly calls, SL = NIFTY 5-min ATR/2 in premium points, ₹600 ladder (cost at +₹900, +₹600 at +₹1,200). Re-arms after each signal; max 2 entries a day across the run; no entries on expiry day.",
    backtestOnly: true,
    book: "nifty-atr2",
    tag: "NIFTY · SL ATR/2 · ₹600 ladder · 2 a day · no expiry day",
    instrument: "NIFTY",
  },
  {
    setup: "B-NATR2",
    strategy: "nifty-breakout-retrace-21ema-atr2",
    strategyName: "NIFTY Level Break → 21 EMA Retrace [NIFTY, ATR/2 SL, ladder Rs 600, 2 a day, no expiry day]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B on NIFTY weekly calls, every pivot, SL = NIFTY 5-min ATR/2 in premium points, ₹600 ladder (cost at +₹900, +₹600 at +₹1,200). Re-arms after each signal; max 2 entries a day across the run; no entries on expiry day.",
    backtestOnly: true,
    book: "nifty-atr2",
    tag: "NIFTY · SL ATR/2 · ₹600 ladder · 2 a day · no expiry day",
    instrument: "NIFTY",
  },
  {
    setup: "C-NATR2",
    strategy: "nifty-breakdown-retrace-21ema-atr2",
    strategyName: "NIFTY Support Break → 21 EMA Retrace (Short) [NIFTY, ATR/2 SL, ladder Rs 600, 2 a day, no expiry day]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C on NIFTY weekly puts, SL = NIFTY 5-min ATR/2 in premium points, ₹600 ladder (cost at +₹900, +₹600 at +₹1,200). Re-arms after each signal; max 2 entries a day across the run; no entries on expiry day.",
    backtestOnly: true,
    book: "nifty-atr2",
    tag: "NIFTY · SL ATR/2 · ₹600 ladder · 2 a day · no expiry day",
    instrument: "NIFTY",
  },
  {
    setup: "A-NATR1",
    strategy: "nifty-breakout-retrace-21ema-atr1",
    strategyName: "NIFTY Level Break → 21 EMA Retrace [NIFTY, ATR/1 SL, ladder Rs 600, 2 a day, no expiry day]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A on NIFTY weekly calls, SL = NIFTY 5-min ATR/1 in premium points, ₹600 ladder (cost at +₹900, +₹600 at +₹1,200). Re-arms after each signal; max 2 entries a day across the run; no entries on expiry day.",
    backtestOnly: true,
    book: "nifty-atr1",
    tag: "NIFTY · SL ATR/1 · ₹600 ladder · 2 a day · no expiry day",
    instrument: "NIFTY",
  },
  {
    setup: "B-NATR1",
    strategy: "nifty-breakout-retrace-21ema-atr1",
    strategyName: "NIFTY Level Break → 21 EMA Retrace [NIFTY, ATR/1 SL, ladder Rs 600, 2 a day, no expiry day]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B on NIFTY weekly calls, every pivot, SL = NIFTY 5-min ATR/1 in premium points, ₹600 ladder (cost at +₹900, +₹600 at +₹1,200). Re-arms after each signal; max 2 entries a day across the run; no entries on expiry day.",
    backtestOnly: true,
    book: "nifty-atr1",
    tag: "NIFTY · SL ATR/1 · ₹600 ladder · 2 a day · no expiry day",
    instrument: "NIFTY",
  },
  {
    setup: "C-NATR1",
    strategy: "nifty-breakdown-retrace-21ema-atr1",
    strategyName: "NIFTY Support Break → 21 EMA Retrace (Short) [NIFTY, ATR/1 SL, ladder Rs 600, 2 a day, no expiry day]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C on NIFTY weekly puts, SL = NIFTY 5-min ATR/1 in premium points, ₹600 ladder (cost at +₹900, +₹600 at +₹1,200). Re-arms after each signal; max 2 entries a day across the run; no entries on expiry day.",
    backtestOnly: true,
    book: "nifty-atr1",
    tag: "NIFTY · SL ATR/1 · ₹600 ladder · 2 a day · no expiry day",
    instrument: "NIFTY",
  },
  {
    setup: "B-NLVL2",
    strategy: "nifty-b-levels-atr2",
    strategyName: "NIFTY Level Break → 21 EMA Retrace [NIFTY, B at R1/S1/S2, ATR/2 SL, ladder Rs 600, 2 a day, no expiry day]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B only, and only when the level it crosses is R1, S1 or S2. SL = NIFTY 5-min ATR/2 in premium points, ₹600 ladder (cost at +₹900, +₹600 at +₹1,200). Re-arms after each signal; max 2 entries a day across the run; no entries on expiry day.",
    backtestOnly: true,
    book: "nifty-b-levels-atr2",
    tag: "NIFTY · B at R1/S1/S2 · SL ATR/2 · 2 a day",
    instrument: "NIFTY",
  },
  {
    setup: "B-NLVL1",
    strategy: "nifty-b-levels-atr1",
    strategyName: "NIFTY Level Break → 21 EMA Retrace [NIFTY, B at R1/S1/S2, ATR/1 SL, ladder Rs 600, 2 a day, no expiry day]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B only, and only when the level it crosses is R1, S1 or S2. SL = NIFTY 5-min ATR/1 in premium points, ₹600 ladder (cost at +₹900, +₹600 at +₹1,200). Re-arms after each signal; max 2 entries a day across the run; no entries on expiry day.",
    backtestOnly: true,
    book: "nifty-b-levels-atr1",
    tag: "NIFTY · B at R1/S1/S2 · SL ATR/1 · 2 a day",
    instrument: "NIFTY",
  },

  /*
   * NIFTY OI reversal at pivot + OI levels (2026-11-30) - built from scratch, not a variant of
   * A/B/C. Levels each morning: the top-2 call-OI strikes above the 09:15 open and top-2 put-OI
   * strikes below it (previous day's OI, share of a +-10-strike band), kept only with a daily
   * Fibonacci pivot within 50 points; re-picked if a strike's live share is 20% bigger for 15 min.
   * Within 25 points of a level: resistance + call OI up >= 5/10% in 15 min (zone = strike +-2)
   * buys a 1-ITM put; support + put OI up buys a 1-ITM call; "both sides" also needs the other
   * side's OI down. Stop: NIFTY 5-min ATR / 1, 2 or 3 on NIFTY's price; at +3R stop to +2R, then
   * +5 per 5 NIFTY points. 2 trades a day (1 on expiry day), flat 15:15. Each version runs alone.
   *
   * Python: `OI_LEVELS_RULES` in backtest/strategies.py, replay in backtest/oi_levels.py;
   * tests/test_oi_levels.py checks these twelve entries match.
   */
  {
    setup: "OIS5-A1",
    strategy: "nifty-oi-reversal-s5-atr1",
    strategyName: "NIFTY OI reversal at pivot + OI levels [single side, OI 5% in 15 min, SL NIFTY ATR/1, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up in the zone at a resistance buys a put; put OI up at a support buys a call. Threshold 5% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/1 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI single side · 5% · SL ATR/1",
    instrument: "NIFTY",
  },
  {
    setup: "OIS5-A2",
    strategy: "nifty-oi-reversal-s5-atr2",
    strategyName: "NIFTY OI reversal at pivot + OI levels [single side, OI 5% in 15 min, SL NIFTY ATR/2, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up in the zone at a resistance buys a put; put OI up at a support buys a call. Threshold 5% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/2 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI single side · 5% · SL ATR/2",
    instrument: "NIFTY",
  },
  {
    setup: "OIS5-A3",
    strategy: "nifty-oi-reversal-s5-atr3",
    strategyName: "NIFTY OI reversal at pivot + OI levels [single side, OI 5% in 15 min, SL NIFTY ATR/3, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up in the zone at a resistance buys a put; put OI up at a support buys a call. Threshold 5% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/3 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI single side · 5% · SL ATR/3",
    instrument: "NIFTY",
  },
  {
    setup: "OIS10-A1",
    strategy: "nifty-oi-reversal-s10-atr1",
    strategyName: "NIFTY OI reversal at pivot + OI levels [single side, OI 10% in 15 min, SL NIFTY ATR/1, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up in the zone at a resistance buys a put; put OI up at a support buys a call. Threshold 10% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/1 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI single side · 10% · SL ATR/1",
    instrument: "NIFTY",
  },
  {
    setup: "OIS10-A2",
    strategy: "nifty-oi-reversal-s10-atr2",
    strategyName: "NIFTY OI reversal at pivot + OI levels [single side, OI 10% in 15 min, SL NIFTY ATR/2, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up in the zone at a resistance buys a put; put OI up at a support buys a call. Threshold 10% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/2 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI single side · 10% · SL ATR/2",
    instrument: "NIFTY",
  },
  {
    setup: "OIS10-A3",
    strategy: "nifty-oi-reversal-s10-atr3",
    strategyName: "NIFTY OI reversal at pivot + OI levels [single side, OI 10% in 15 min, SL NIFTY ATR/3, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up in the zone at a resistance buys a put; put OI up at a support buys a call. Threshold 10% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/3 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI single side · 10% · SL ATR/3",
    instrument: "NIFTY",
  },
  {
    setup: "OIB5-A1",
    strategy: "nifty-oi-reversal-b5-atr1",
    strategyName: "NIFTY OI reversal at pivot + OI levels [both sides, OI 5% in 15 min, SL NIFTY ATR/1, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up and put OI down in the zone at a resistance buys a put; put OI up and call OI down at a support buys a call. Threshold 5% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/1 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI both sides · 5% · SL ATR/1",
    instrument: "NIFTY",
  },
  {
    setup: "OIB5-A2",
    strategy: "nifty-oi-reversal-b5-atr2",
    strategyName: "NIFTY OI reversal at pivot + OI levels [both sides, OI 5% in 15 min, SL NIFTY ATR/2, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up and put OI down in the zone at a resistance buys a put; put OI up and call OI down at a support buys a call. Threshold 5% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/2 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI both sides · 5% · SL ATR/2",
    instrument: "NIFTY",
  },
  {
    setup: "OIB5-A3",
    strategy: "nifty-oi-reversal-b5-atr3",
    strategyName: "NIFTY OI reversal at pivot + OI levels [both sides, OI 5% in 15 min, SL NIFTY ATR/3, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up and put OI down in the zone at a resistance buys a put; put OI up and call OI down at a support buys a call. Threshold 5% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/3 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI both sides · 5% · SL ATR/3",
    instrument: "NIFTY",
  },
  {
    setup: "OIB10-A1",
    strategy: "nifty-oi-reversal-b10-atr1",
    strategyName: "NIFTY OI reversal at pivot + OI levels [both sides, OI 10% in 15 min, SL NIFTY ATR/1, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up and put OI down in the zone at a resistance buys a put; put OI up and call OI down at a support buys a call. Threshold 10% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/1 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI both sides · 10% · SL ATR/1",
    instrument: "NIFTY",
  },
  {
    setup: "OIB10-A2",
    strategy: "nifty-oi-reversal-b10-atr2",
    strategyName: "NIFTY OI reversal at pivot + OI levels [both sides, OI 10% in 15 min, SL NIFTY ATR/2, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up and put OI down in the zone at a resistance buys a put; put OI up and call OI down at a support buys a call. Threshold 10% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/2 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI both sides · 10% · SL ATR/2",
    instrument: "NIFTY",
  },
  {
    setup: "OIB10-A3",
    strategy: "nifty-oi-reversal-b10-atr3",
    strategyName: "NIFTY OI reversal at pivot + OI levels [both sides, OI 10% in 15 min, SL NIFTY ATR/3, 1:3 then 5-pt trail]",
    version: 1,
    label: "NIFTY OI reversal",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Call OI up and put OI down in the zone at a resistance buys a put; put OI up and call OI down at a support buys a call. Threshold 10% over 15 min, zone = level strike ±2, NIFTY within 25 points. " +
      "1-ITM weekly option, SL = NIFTY 5-min ATR/3 on NIFTY's price, +3R → +2R then 5-pt trail, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-oi-reversal",
    tag: "OI both sides · 10% · SL ATR/3",
    instrument: "NIFTY",
  },

  /*
   * NIFTY pivot continuation with OI (2026-12-04). Above P longs only, below P shorts only. A
   * 5-minute close through a pivot (P/R1-R3 up, P/S1-S3 down) with the call OI change since the
   * start of the day over the 4 strikes beyond it - long: < 0 above, short: > 0 below - checked at
   * the break and at the entry; entry when a 5-minute candle touches the 21 EMA and a later one
   * closes back beyond the EMA and the touching close. ATM option, 1 lot; stop on NIFTY's price at
   * its 5-min ATR / 1 or / 2; trail +15 -> +10 then +5 per 5 NIFTY points; 2 a day, flat 15:15.
   *
   * Python: `PIVOT_CONT_RULES` in backtest/strategies.py, replay in backtest/pivot_continuation.py;
   * tests/test_pivot_continuation.py checks these two entries match.
   */
  {
    setup: "PVC-A1",
    strategy: "nifty-pivot-continuation-atr1",
    strategyName: "NIFTY pivot continuation with OI [SL NIFTY ATR/1, trail +15 -> +10 then 5-pt steps]",
    version: 1,
    label: "NIFTY pivot continuation",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Above P: a 5-min close above P/R1/R2/R3 with call OI down (since the open) on the 4 strikes above, " +
      "then a pullback to the 5-min 21 EMA and a close back above it buys the ATM call; below P the mirror " +
      "with call OI up on the 4 strikes below buys the ATM put. SL = NIFTY 5-min ATR/1 on NIFTY's price, " +
      "+15 → +10 then 5-pt trail, 2 a day, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-pivot-continuation",
    tag: "Pivot continuation · SL ATR/1",
    instrument: "NIFTY",
  },
  {
    setup: "PVC-A2",
    strategy: "nifty-pivot-continuation-atr2",
    strategyName: "NIFTY pivot continuation with OI [SL NIFTY ATR/2, trail +15 -> +10 then 5-pt steps]",
    version: 1,
    label: "NIFTY pivot continuation",
    side: "BOTH",
    option: "CE/PE",
    description:
      "Above P: a 5-min close above P/R1/R2/R3 with call OI down (since the open) on the 4 strikes above, " +
      "then a pullback to the 5-min 21 EMA and a close back above it buys the ATM call; below P the mirror " +
      "with call OI up on the 4 strikes below buys the ATM put. SL = NIFTY 5-min ATR/2 on NIFTY's price, " +
      "+15 → +10 then 5-pt trail, 2 a day, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-pivot-continuation",
    tag: "Pivot continuation · SL ATR/2",
    instrument: "NIFTY",
  },

  /*
   * The ATR600 rule on the stock itself (2026-12-04): A, B and C exactly as -ATR600 enters them,
   * but buying the stock (long) or selling it short (short), intraday on 5x margin. Stop = the
   * stock's 5-min ATR per share, never under 0.3% of price; shares = min(650 / stop, 2.5 lakh /
   * price, free margin x 5 / price) on Rs 20,000 (the run's capital ledger when set); ATR600's
   * Rs 600 ladder; flat 15:15; equity intraday charges.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_EQ` / `BREAKDOWN_RETRACE_21EMA_EQ` in backtest/strategies.py,
   * sizing in backtest/cash.py; tests/test_cash.py checks these three entries match.
   */
  {
    setup: "A-EQ",
    strategy: "breakout-retrace-21ema-eq",
    strategyName: "Level Break → 21 EMA Retrace [stock intraday 5x, risk Rs 650, SL 5-min ATR (>= 0.3%), ladder Rs 600]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A-ATR600's entry, but buys the stock intraday on 5x margin: SL = the stock's 5-min ATR per share " +
      "(at least 0.3% of price), shares sized so a full stop loses ₹650 within the free margin; ₹600 ladder, flat 15:15.",
    backtestOnly: true,
    book: "atr600-cash",
    tag: "Stock 5x · risk ₹650 · SL ATR",
  },
  {
    setup: "B-EQ",
    strategy: "breakout-retrace-21ema-eq",
    strategyName: "Level Break → 21 EMA Retrace [stock intraday 5x, risk Rs 650, SL 5-min ATR (>= 0.3%), ladder Rs 600]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B-ATR600's entry, but buys the stock intraday on 5x margin: SL = the stock's 5-min ATR per share " +
      "(at least 0.3% of price), shares sized so a full stop loses ₹650 within the free margin; ₹600 ladder, flat 15:15.",
    backtestOnly: true,
    book: "atr600-cash",
    tag: "Stock 5x · risk ₹650 · SL ATR",
  },
  {
    setup: "C-EQ",
    strategy: "breakdown-retrace-21ema-eq",
    strategyName: "Support Break → 21 EMA Retrace (Short) [stock intraday 5x, risk Rs 650, SL 5-min ATR (>= 0.3%), ladder Rs 600]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C-ATR600's entry, but sells the stock short intraday on 5x margin: SL = the stock's 5-min ATR per share " +
      "(at least 0.3% of price), shares sized so a full stop loses ₹650 within the free margin; ₹600 ladder, flat 15:15.",
    backtestOnly: true,
    book: "atr600-cash",
    tag: "Stock 5x · risk ₹650 · SL ATR",
  },

  /*
   * NIFTY opening range breakout at 40% (2026-12-05), three range lengths from 09:15: 15, 30, 45
   * minutes, entries from the range's end. Buy line = high + 40% of the range, sell line = low -
   * 40%; the first 1-minute close beyond a line buys the ATM weekly call / put, 1 lot; stop = the
   * other side of the range on NIFTY's price; one trade a day; no target (stop or 15:15).
   *
   * Python: `NIFTY_ORB_15M_40` / `NIFTY_ORB_30M` / `NIFTY_ORB_45M_40` in backtest/strategies.py,
   * replay in backtest/orb30.py; tests/test_orb30.py checks these entries match.
   */
  {
    setup: "ORB15-40",
    strategy: "nifty-orb-15m-40pct",
    strategyName: "NIFTY 15-min Opening Range Breakout, lines at 40% of the range",
    version: 1,
    label: "NIFTY 15-min range break at 40%",
    side: "BOTH",
    option: "CE/PE",
    description:
      "NIFTY 09:15–09:29 high/low. Buy line = high + 40% of the range, sell line = low − 40%. From 09:30 the " +
      "first 1-min close beyond a line buys the ATM call / put, 1 lot; stop = the other side of the range on NIFTY; " +
      "one trade a day; no target — stop or 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-orb-40pct",
    tag: "15-min range · lines ±40% · SL other side",
    instrument: "NIFTY",
  },
  {
    setup: "ORB30",
    strategy: "nifty-orb-30m-40pct",
    strategyName: "NIFTY 30-min Opening Range Breakout, lines at 40% of the range",
    version: 1,
    label: "NIFTY 30-min range break at 40%",
    side: "BOTH",
    option: "CE/PE",
    description:
      "NIFTY 09:15–09:44 high/low. Buy line = high + 40% of the range, sell line = low − 40%. From 09:45 the " +
      "first 1-min close beyond a line buys the ATM call / put, 1 lot; stop = the other side of the range on NIFTY; " +
      "one trade a day; no target — stop or 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-orb-40pct",
    tag: "30-min range · lines ±40% · SL other side",
    instrument: "NIFTY",
  },
  {
    setup: "ORB45-40",
    strategy: "nifty-orb-45m-40pct",
    strategyName: "NIFTY 45-min Opening Range Breakout, lines at 40% of the range",
    version: 1,
    label: "NIFTY 45-min range break at 40%",
    side: "BOTH",
    option: "CE/PE",
    description:
      "NIFTY 09:15–09:59 high/low. Buy line = high + 40% of the range, sell line = low − 40%. From 10:00 the " +
      "first 1-min close beyond a line buys the ATM call / put, 1 lot; stop = the other side of the range on NIFTY; " +
      "one trade a day; no target — stop or 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-orb-40pct",
    tag: "45-min range · lines ±40% · SL other side",
    instrument: "NIFTY",
  },
  /*
   * The ORB at 40%, from the analysis of 2026-12-05 (shorts made all the money): ORB15-40 and ORB30
   * as shorts only (S - the day's first break decides; an upward first break means no trade),
   * + stop to the entry once NIFTY is 1R in favour (BE), + then a stop 1R behind NIFTY's best (TR).
   * Python: `ORB_40PCT_VARIANTS` in backtest/strategies.py; tests/test_orb30.py checks these match.
   */
  {
    setup: "ORB15-40S",
    strategy: "nifty-orb-15m-40pct-short",
    strategyName: "NIFTY 15-min Opening Range Breakout, lines at 40% of the range [shorts only]",
    version: 1,
    label: "NIFTY 15-min range break at 40% [shorts only]",
    side: "SHORT",
    option: "PE",
    description:
      "NIFTY 09:15–09:29 range, sell line = low − 40% of the range. If the day's first 1-min close beyond a line " +
      "(from 09:30) is under the sell line, buy the ATM put, 1 lot; an upward first break means no trade. " +
      "stop = the range high on NIFTY; no target — stop or 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-orb-40pct",
    tag: "15-min · shorts only",
    instrument: "NIFTY",
  },
  {
    setup: "ORB15-40BE",
    strategy: "nifty-orb-15m-40pct-short-be",
    strategyName: "NIFTY 15-min Opening Range Breakout, lines at 40% of the range [shorts only, SL to cost at +1R]",
    version: 1,
    label: "NIFTY 15-min range break at 40% [shorts only, SL to cost at +1R]",
    side: "SHORT",
    option: "PE",
    description:
      "NIFTY 09:15–09:29 range, sell line = low − 40% of the range. If the day's first 1-min close beyond a line " +
      "(from 09:30) is under the sell line, buy the ATM put, 1 lot; an upward first break means no trade. " +
      "stop = the range high on NIFTY, moved to the entry once NIFTY is 1R in favour; stop or 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-orb-40pct",
    tag: "15-min · shorts · SL to cost at +1R",
    instrument: "NIFTY",
  },
  {
    setup: "ORB15-40TR",
    strategy: "nifty-orb-15m-40pct-short-trail",
    strategyName: "NIFTY 15-min Opening Range Breakout, lines at 40% of the range [shorts only, SL to cost at +1R, then trail 1R behind]",
    version: 1,
    label: "NIFTY 15-min range break at 40% [shorts only, SL to cost at +1R, then trail 1R behind]",
    side: "SHORT",
    option: "PE",
    description:
      "NIFTY 09:15–09:29 range, sell line = low − 40% of the range. If the day's first 1-min close beyond a line " +
      "(from 09:30) is under the sell line, buy the ATM put, 1 lot; an upward first break means no trade. " +
      "stop = the range high, to the entry at +1R, then 1R behind NIFTY's best; stop or 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-orb-40pct",
    tag: "15-min · shorts · cost at +1R · trail 1R",
    instrument: "NIFTY",
  },
  {
    setup: "ORB30S",
    strategy: "nifty-orb-30m-40pct-short",
    strategyName: "NIFTY 30-min Opening Range Breakout, lines at 40% of the range [shorts only]",
    version: 1,
    label: "NIFTY 30-min range break at 40% [shorts only]",
    side: "SHORT",
    option: "PE",
    description:
      "NIFTY 09:15–09:44 range, sell line = low − 40% of the range. If the day's first 1-min close beyond a line " +
      "(from 09:45) is under the sell line, buy the ATM put, 1 lot; an upward first break means no trade. " +
      "stop = the range high on NIFTY; no target — stop or 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-orb-40pct",
    tag: "30-min · shorts only",
    instrument: "NIFTY",
  },
  {
    setup: "ORB30BE",
    strategy: "nifty-orb-30m-40pct-short-be",
    strategyName: "NIFTY 30-min Opening Range Breakout, lines at 40% of the range [shorts only, SL to cost at +1R]",
    version: 1,
    label: "NIFTY 30-min range break at 40% [shorts only, SL to cost at +1R]",
    side: "SHORT",
    option: "PE",
    description:
      "NIFTY 09:15–09:44 range, sell line = low − 40% of the range. If the day's first 1-min close beyond a line " +
      "(from 09:45) is under the sell line, buy the ATM put, 1 lot; an upward first break means no trade. " +
      "stop = the range high on NIFTY, moved to the entry once NIFTY is 1R in favour; stop or 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-orb-40pct",
    tag: "30-min · shorts · SL to cost at +1R",
    instrument: "NIFTY",
  },
  {
    setup: "ORB30TR",
    strategy: "nifty-orb-30m-40pct-short-trail",
    strategyName: "NIFTY 30-min Opening Range Breakout, lines at 40% of the range [shorts only, SL to cost at +1R, then trail 1R behind]",
    version: 1,
    label: "NIFTY 30-min range break at 40% [shorts only, SL to cost at +1R, then trail 1R behind]",
    side: "SHORT",
    option: "PE",
    description:
      "NIFTY 09:15–09:44 range, sell line = low − 40% of the range. If the day's first 1-min close beyond a line " +
      "(from 09:45) is under the sell line, buy the ATM put, 1 lot; an upward first break means no trade. " +
      "stop = the range high, to the entry at +1R, then 1R behind NIFTY's best; stop or 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "nifty-orb-40pct",
    tag: "30-min · shorts · cost at +1R · trail 1R",
    instrument: "NIFTY",
  },

  /*
   * ATR600 + a Bollinger middle-band check (2026-12-06): -ATR600's legs exactly, and a long only
   * above the middle band, a short only below it. On the wrong side the signal waits up to 60 min
   * (never past 13:00) for a 1-minute bar to trade through the band, and is taken then. Middle band =
   * 21 EMA on 5-min (-BB5) or 15-min (-BB15) bars.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_BB5` / `_BB15` and the BREAKDOWN pair in backtest/strategies.py;
   * tests/test_bollinger.py checks these six entries match.
   */
  {
    setup: "A-BB5",
    strategy: "breakout-retrace-21ema-atr600-bb5",
    strategyName: "Level Break → 21 EMA Retrace [ATR600 + Bollinger middle (21 EMA, 5-min), wait 60 min]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A-ATR600, entered only while the stock is above its Bollinger middle band (21 EMA, 5-min). " +
      "On the wrong side it waits up to 60 min for a 1-min bar to trade through the band, then enters.",
    backtestOnly: true,
    book: "atr600-bb5",
    tag: "ATR600 · BB middle 5-min · wait 60",
  },
  {
    setup: "B-BB5",
    strategy: "breakout-retrace-21ema-atr600-bb5",
    strategyName: "Level Break → 21 EMA Retrace [ATR600 + Bollinger middle (21 EMA, 5-min), wait 60 min]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B-ATR600, entered only while the stock is above its Bollinger middle band (21 EMA, 5-min). " +
      "On the wrong side it waits up to 60 min for a 1-min bar to trade through the band, then enters.",
    backtestOnly: true,
    book: "atr600-bb5",
    tag: "ATR600 · BB middle 5-min · wait 60",
  },
  {
    setup: "C-BB5",
    strategy: "breakdown-retrace-21ema-atr600-bb5",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR600 + Bollinger middle (21 EMA, 5-min), wait 60 min]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C-ATR600, entered only while the stock is below its Bollinger middle band (21 EMA, 5-min). " +
      "On the wrong side it waits up to 60 min for a 1-min bar to trade through the band, then enters.",
    backtestOnly: true,
    book: "atr600-bb5",
    tag: "ATR600 · BB middle 5-min · wait 60",
  },
  {
    setup: "A-BB15",
    strategy: "breakout-retrace-21ema-atr600-bb15",
    strategyName: "Level Break → 21 EMA Retrace [ATR600 + Bollinger middle (21 EMA, 15-min), wait 60 min]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A-ATR600, entered only while the stock is above its Bollinger middle band (21 EMA, 15-min). " +
      "On the wrong side it waits up to 60 min for a 1-min bar to trade through the band, then enters.",
    backtestOnly: true,
    book: "atr600-bb15",
    tag: "ATR600 · BB middle 15-min · wait 60",
  },
  {
    setup: "B-BB15",
    strategy: "breakout-retrace-21ema-atr600-bb15",
    strategyName: "Level Break → 21 EMA Retrace [ATR600 + Bollinger middle (21 EMA, 15-min), wait 60 min]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B-ATR600, entered only while the stock is above its Bollinger middle band (21 EMA, 15-min). " +
      "On the wrong side it waits up to 60 min for a 1-min bar to trade through the band, then enters.",
    backtestOnly: true,
    book: "atr600-bb15",
    tag: "ATR600 · BB middle 15-min · wait 60",
  },
  {
    setup: "C-BB15",
    strategy: "breakdown-retrace-21ema-atr600-bb15",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR600 + Bollinger middle (21 EMA, 15-min), wait 60 min]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C-ATR600, entered only while the stock is below its Bollinger middle band (21 EMA, 15-min). " +
      "On the wrong side it waits up to 60 min for a 1-min bar to trade through the band, then enters.",
    backtestOnly: true,
    book: "atr600-bb15",
    tag: "ATR600 · BB middle 15-min · wait 60",
  },

  /*
   * Setup A, the re-break version (2026-12-07), on the ATR600 exit. After the break of the major
   * resistance (P / R1 / R2 / R3): a pullback back under the level needs the retrace to the EMA zone,
   * then a 1-minute close above the level; a pullback that stayed above it needs price to touch the
   * 21 EMA (no buffer), then a 5-minute close above the EMA. No kill; till 13:00. C-RB (below) is its
   * mirror, in the same book, so the two run together or either alone.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_RB` in backtest/strategies.py, the entry in
   * backtest/signals.py `_a_rebreak`; tests/test_a_rebreak.py checks this entry matches.
   */
  {
    setup: "A-RB",
    strategy: "breakout-retrace-21ema-atr600-rb",
    strategyName: "Level Break → 21 EMA Retrace [ATR600, A re-break: 1-min close back over the level / 5-min close over the EMA]",
    version: 1,
    label: "Break & retrace (re-break)",
    side: "LONG",
    option: "CE",
    description:
      "After the break of the major resistance: if the pullback went back under the level, retrace to the EMA " +
      "zone and enter on a 1-min close back above the level; if it stayed above, touch the 21 EMA and enter on a " +
      "5-min close above it. No kill, till 13:00. ATR600 exit.",
    backtestOnly: true,
    book: "atr600-a-rebreak",
    tag: "ATR600 · A re-break",
  },

  /*
   * Setup C, the re-break version (2026-12-07): A-RB's mirror, same book. After the break of the major
   * support (P / S1 / S2 / S3): a rally back above the level needs the rally to the EMA zone, then a
   * 1-minute close below the level; a rally that stayed below needs price to touch the 21 EMA (no
   * buffer), then a 5-minute close below the EMA. No kill; till 13:00. ATR600 exit.
   *
   * Python: `BREAKDOWN_RETRACE_21EMA_RB` in backtest/strategies.py, the entry in
   * backtest/signals.py `_c_rebreak`; tests/test_c_rebreak.py checks this entry matches.
   */
  {
    setup: "C-RB",
    strategy: "breakdown-retrace-21ema-atr600-rb",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR600, C re-break: 1-min close back under the level / 5-min close under the EMA]",
    version: 1,
    label: "Breakdown & retrace (re-break)",
    side: "SHORT",
    option: "PE",
    description:
      "After the break of the major support: if the rally went back above the level, rally to the EMA zone " +
      "and enter on a 1-min close back below the level; if it stayed below, touch the 21 EMA and enter on a " +
      "5-min close below it. No kill, till 13:00. ATR600 exit.",
    backtestOnly: true,
    book: "atr600-a-rebreak",
    tag: "ATR600 · C re-break",
  },

  /*
   * ATR600 with the full ATR as the stop (2026-12-07): -ATR600 exactly - entries, cost at +₹900, the
   * ₹600 ladder, 13:00, 3 open - but the SL is the stock's whole 5-min ATR(14), straight off the
   * premium, for A, B and C (not ATR/3). On a run with a capital ledger, ₹35,000 more is paid in on the
   * first trading day of each later month (ledger.py, ATRF only).
   *
   * Python: `BREAKOUT_RETRACE_21EMA_ATRF` / `BREAKDOWN_RETRACE_21EMA_ATRF` in backtest/strategies.py;
   * tests/test_atr_full.py checks these three entries match.
   */
  {
    setup: "A-ATRF",
    strategy: "breakout-retrace-21ema-atr600-full",
    strategyName: "Level Break → 21 EMA Retrace [ATR600 with SL = full 5-min ATR (A, B, C)]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A-ATR600 exactly, but the SL is the stock's full 5-min ATR(14) in premium points (not ATR/3). " +
      "Cost at +₹900, ₹600 ladder, entries till 13:00. With a capital: starts ₹35,000, +₹35,000 every month.",
    backtestOnly: true,
    book: "atr600-full",
    tag: "ATR600 · SL full ATR",
  },
  {
    setup: "B-ATRF",
    strategy: "breakout-retrace-21ema-atr600-full",
    strategyName: "Level Break → 21 EMA Retrace [ATR600 with SL = full 5-min ATR (A, B, C)]",
    version: 1,
    label: "Support hold & level cross",
    side: "LONG",
    option: "CE",
    description:
      "Setup B-ATR600 exactly, but the SL is the stock's full 5-min ATR(14) in premium points (not ATR/3). " +
      "Cost at +₹900, ₹600 ladder, entries till 13:00. With a capital: starts ₹35,000, +₹35,000 every month.",
    backtestOnly: true,
    book: "atr600-full",
    tag: "ATR600 · SL full ATR",
  },
  {
    setup: "C-ATRF",
    strategy: "breakdown-retrace-21ema-atr600-full",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR600 with SL = full 5-min ATR (A, B, C)]",
    version: 1,
    label: "Breakdown & retrace",
    side: "SHORT",
    option: "PE",
    description:
      "Setup C-ATR600 exactly, but the SL is the stock's full 5-min ATR(14) in premium points (not ATR/3). " +
      "Cost at +₹900, ₹600 ladder, entries till 13:00. With a capital: starts ₹35,000, +₹35,000 every month.",
    backtestOnly: true,
    book: "atr600-full",
    tag: "ATR600 · SL full ATR",
  },

  /*
   * The re-break pair on the full-ATR stop (2026-12-07): A-RB / C-RB entries exactly, with ATRF's risk
   * (SL = the whole 5-min ATR(14) off the premium, cost at +₹900, ₹600 ladder) and its monthly top-up
   * (₹35,000 more each month on a run with a capital). A book of its own.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_RBF` / `BREAKDOWN_RETRACE_21EMA_RBF` in backtest/strategies.py;
   * tests/test_c_rebreak.py checks these entries match.
   */
  {
    setup: "A-RBF",
    strategy: "breakout-retrace-21ema-atr600-rb-full",
    strategyName: "Level Break → 21 EMA Retrace [re-break (A / C) with SL = full 5-min ATR, +Rs 35k a month]",
    version: 1,
    label: "Break & retrace (re-break)",
    side: "LONG",
    option: "CE",
    description:
      "A-RB's entry (1-min close back over the level / 5-min close over the EMA), SL = the full 5-min ATR. " +
      "Cost at +₹900, ₹600 ladder, till 13:00. With a capital: starts ₹35,000, +₹35,000 every month.",
    backtestOnly: true,
    book: "atr600-rebreak-full",
    tag: "Re-break · SL full ATR",
  },
  {
    setup: "C-RBF",
    strategy: "breakdown-retrace-21ema-atr600-rb-full",
    strategyName: "Support Break → 21 EMA Retrace (Short) [re-break (A / C) with SL = full 5-min ATR, +Rs 35k a month]",
    version: 1,
    label: "Breakdown & retrace (re-break)",
    side: "SHORT",
    option: "PE",
    description:
      "C-RB's entry (1-min close back under the level / 5-min close under the EMA), SL = the full 5-min ATR. " +
      "Cost at +₹900, ₹600 ladder, till 13:00. With a capital: starts ₹35,000, +₹35,000 every month.",
    backtestOnly: true,
    book: "atr600-rebreak-full",
    tag: "Re-break · SL full ATR",
  },

  /*
   * ATR600U (2026-12-09, Gaurav's spec and name). Levels as -ATR600. On 1-minute closes after the
   * break of the major level: if price closed back past the level, the pullback must reach within
   * 0.15% of the 21 EMA (or through it), then the first 1-min close back past the level is the entry;
   * if it never did, the first 1-min close at (or past) the 21 EMA. No kill, till 13:00. SL = the
   * stock's 5-min ATR in premium points, capped at ₹1,000 a lot (points = 1,000 / qty, rounded down).
   * ATR600's exit. A and C, together or alone.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_U` / `BREAKDOWN_RETRACE_21EMA_U` in backtest/strategies.py, the
   * entries in backtest/signals.py `_a_u` / `_c_u`; tests/test_atr600u.py checks these entries match.
   */
  {
    setup: "A-ATR600U",
    strategy: "breakout-retrace-21ema-atr600u",
    strategyName: "Level Break → 21 EMA Retrace [ATR600U: re-break / 1-min close at the EMA, zone 0.15%, SL 5-min ATR capped Rs 1,000]",
    version: 1,
    label: "Break & retrace (ATR600U)",
    side: "LONG",
    option: "CE",
    description:
      "After the break: back under the level -> retrace within 0.15% of the 21 EMA, enter on a 1-min close above " +
      "the level; never back under -> enter on a 1-min close at or below the 21 EMA. SL = 5-min ATR, max ₹1,000. " +
      "ATR600 exit, till 13:00.",
    backtestOnly: true,
    book: "atr600-u",
    tag: "ATR600U",
  },
  {
    setup: "C-ATR600U",
    strategy: "breakdown-retrace-21ema-atr600u",
    strategyName: "Support Break → 21 EMA Retrace (Short) [ATR600U: re-break / 1-min close at the EMA, zone 0.15%, SL 5-min ATR capped Rs 1,000]",
    version: 1,
    label: "Breakdown & retrace (ATR600U)",
    side: "SHORT",
    option: "PE",
    description:
      "After the breakdown: back above the level -> rally within 0.15% of the 21 EMA, enter on a 1-min close below " +
      "the level; never back above -> enter on a 1-min close at or above the 21 EMA. SL = 5-min ATR, max ₹1,000. " +
      "ATR600 exit, till 13:00.",
    backtestOnly: true,
    book: "atr600-u",
    tag: "ATR600U",
  },

  /*
   * Opened below P, 1-min close below S1 (2026-12-10, Gaurav's rule). Stocks, daily Fibonacci P and
   * S1 only. Opens below P and above S1 (a gap under S1 = no trade); the first 1-min close below S1
   * buys the ATM put, 1 lot. SL ₹600 a lot; 1:1 trail with no fixed target (+600 -> cost, +1,200 ->
   * +600, every +600). One a stock a day, no open-trade limit, flat 15:15. Entries till 09:30 or 09:45.
   * v2: entries only from the 09:16 candle; no trade books more than -₹600 a lot, spread included.
   *
   * Python: `OPEN_S1_0930` / `OPEN_S1_0945` in backtest/strategies.py, replay in backtest/open_s1.py;
   * tests/test_open_s1.py checks these entries match.
   */
  {
    setup: "S1-0930",
    strategy: "open-below-p-s1-break-0930",
    strategyName: "Opened below P -> 1-min close below S1 (Short), entries till 09:30 [Open < P, 1-min close < S1, SL 600, 1:1 trail]",
    version: 2,
    label: "Open below P, S1 break till 09:30",
    side: "SHORT",
    option: "PE",
    description:
      "Stock opens below its daily Fibonacci P and above S1. The first 1-min close below S1 (candles 09:16 to 09:29; " +
      "09:15 ignored) buys the ATM put, 1 lot. SL ₹600, never more (spread included); at +600 to cost, +1,200 to +600, " +
      "then every +600. One a stock a day, no open-trade limit, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "open-s1",
    tag: "Open < P · S1 close till 09:30 · SL 600 · 1:1 trail",
  },
  {
    setup: "S1-0945",
    strategy: "open-below-p-s1-break-0945",
    strategyName: "Opened below P -> 1-min close below S1 (Short), entries till 09:45 [Open < P, 1-min close < S1, SL 600, 1:1 trail]",
    version: 2,
    label: "Open below P, S1 break till 09:45",
    side: "SHORT",
    option: "PE",
    description:
      "Stock opens below its daily Fibonacci P and above S1. The first 1-min close below S1 (candles 09:16 to 09:44; " +
      "09:15 ignored) buys the ATM put, 1 lot. SL ₹600, never more (spread included); at +600 to cost, +1,200 to +600, " +
      "then every +600. One a stock a day, no open-trade limit, flat 15:15.",
    backtestOnly: true,
    standalone: true,
    book: "open-s1",
    tag: "Open < P · S1 close till 09:45 · SL 600 · 1:1 trail",
  },

  /*
   * Relative-volume variants (2026-12-11, from the trend-day study of the forward test): the desk's
   * rule as it stands (long v14 / short v10), frozen at v1, plus one change at relative volume >= 2x
   * (09:15 to the signal minute vs the same window over the last 10 sessions). -RV filters, -RVX
   * trails the stock by 2 x its 5-min ATR, -RVR re-enters once within 15 minutes.
   *
   * Python: `RV_VARIANTS` in backtest/strategies.py, backtest/relvol.py, backtest/voltrail.py;
   * tests/test_relvol.py checks these entries match.
   */
  {
    setup: "A-RV",
    strategy: "breakout-retrace-21ema-rv",
    strategyName: "Level Break → 21 EMA Retrace [volume >= 2x only]",
    version: 1,
    label: "Break & retrace (Vol ≥ 2x)",
    side: "LONG",
    option: "CE",
    description:
      "The desk's rule (long v14 / short v10), taken only when the stock's volume from 09:15 to the signal minute is at least 2x the same window's average over the last 10 sessions.",
    backtestOnly: true,
    book: "desk-rv",
    tag: "Vol ≥ 2x",
  },
  {
    setup: "B-RV",
    strategy: "breakout-retrace-21ema-rv",
    strategyName: "Level Break → 21 EMA Retrace [volume >= 2x only]",
    version: 1,
    label: "Support hold & level cross (Vol ≥ 2x)",
    side: "LONG",
    option: "CE",
    description:
      "The desk's rule (long v14 / short v10), taken only when the stock's volume from 09:15 to the signal minute is at least 2x the same window's average over the last 10 sessions.",
    backtestOnly: true,
    book: "desk-rv",
    tag: "Vol ≥ 2x",
  },
  {
    setup: "C-RV",
    strategy: "breakdown-retrace-21ema-rv",
    strategyName: "Support Break → 21 EMA Retrace (Short) [volume >= 2x only]",
    version: 1,
    label: "Breakdown & retrace (Vol ≥ 2x)",
    side: "SHORT",
    option: "PE",
    description:
      "The desk's rule (long v14 / short v10), taken only when the stock's volume from 09:15 to the signal minute is at least 2x the same window's average over the last 10 sessions.",
    backtestOnly: true,
    book: "desk-rv",
    tag: "Vol ≥ 2x",
  },
  {
    setup: "A-RVX",
    strategy: "breakout-retrace-21ema-rvx",
    strategyName: "Level Break → 21 EMA Retrace [volume >= 2x: SL 2x ATR on the stock, trailed]",
    version: 1,
    label: "Break & retrace (Vol ≥ 2x · stock ATR trail)",
    side: "LONG",
    option: "CE",
    description:
      "The desk's rule (long v14 / short v10). At volume ≥ 2x: stop on the stock, 2 x 5-min ATR from the entry on 1-min closes, trailed 2 x ATR behind the best price, no ladder, premium backstop ₹2,000 a lot, flat 15:15. Under 2x: the desk's exit.",
    backtestOnly: true,
    book: "desk-rvx",
    tag: "Vol ≥ 2x · stock ATR trail",
  },
  {
    setup: "B-RVX",
    strategy: "breakout-retrace-21ema-rvx",
    strategyName: "Level Break → 21 EMA Retrace [volume >= 2x: SL 2x ATR on the stock, trailed]",
    version: 1,
    label: "Support hold & level cross (Vol ≥ 2x · stock ATR trail)",
    side: "LONG",
    option: "CE",
    description:
      "The desk's rule (long v14 / short v10). At volume ≥ 2x: stop on the stock, 2 x 5-min ATR from the entry on 1-min closes, trailed 2 x ATR behind the best price, no ladder, premium backstop ₹2,000 a lot, flat 15:15. Under 2x: the desk's exit.",
    backtestOnly: true,
    book: "desk-rvx",
    tag: "Vol ≥ 2x · stock ATR trail",
  },
  {
    setup: "C-RVX",
    strategy: "breakdown-retrace-21ema-rvx",
    strategyName: "Support Break → 21 EMA Retrace (Short) [volume >= 2x: SL 2x ATR on the stock, trailed]",
    version: 1,
    label: "Breakdown & retrace (Vol ≥ 2x · stock ATR trail)",
    side: "SHORT",
    option: "PE",
    description:
      "The desk's rule (long v14 / short v10). At volume ≥ 2x: stop on the stock, 2 x 5-min ATR from the entry on 1-min closes, trailed 2 x ATR behind the best price, no ladder, premium backstop ₹2,000 a lot, flat 15:15. Under 2x: the desk's exit.",
    backtestOnly: true,
    book: "desk-rvx",
    tag: "Vol ≥ 2x · stock ATR trail",
  },
  {
    setup: "A-RVR",
    strategy: "breakout-retrace-21ema-rvr",
    strategyName: "Level Break → 21 EMA Retrace [volume >= 2x: one re-entry within 15 min]",
    version: 1,
    label: "Break & retrace (Vol ≥ 2x · re-entry)",
    side: "LONG",
    option: "CE",
    description:
      "The desk's rule (long v14 / short v10). A trade at volume ≥ 2x stopped out (stop, trail or cost) is taken once more if the stock closes back past its entry within 15 minutes; desk exit. Under 2x: the desk's.",
    backtestOnly: true,
    book: "desk-rvr",
    tag: "Vol ≥ 2x · re-entry",
  },
  {
    setup: "B-RVR",
    strategy: "breakout-retrace-21ema-rvr",
    strategyName: "Level Break → 21 EMA Retrace [volume >= 2x: one re-entry within 15 min]",
    version: 1,
    label: "Support hold & level cross (Vol ≥ 2x · re-entry)",
    side: "LONG",
    option: "CE",
    description:
      "The desk's rule (long v14 / short v10). A trade at volume ≥ 2x stopped out (stop, trail or cost) is taken once more if the stock closes back past its entry within 15 minutes; desk exit. Under 2x: the desk's.",
    backtestOnly: true,
    book: "desk-rvr",
    tag: "Vol ≥ 2x · re-entry",
  },
  {
    setup: "C-RVR",
    strategy: "breakdown-retrace-21ema-rvr",
    strategyName: "Support Break → 21 EMA Retrace (Short) [volume >= 2x: one re-entry within 15 min]",
    version: 1,
    label: "Breakdown & retrace (Vol ≥ 2x · re-entry)",
    side: "SHORT",
    option: "PE",
    description:
      "The desk's rule (long v14 / short v10). A trade at volume ≥ 2x stopped out (stop, trail or cost) is taken once more if the stock closes back past its entry within 15 minutes; desk exit. Under 2x: the desk's.",
    backtestOnly: true,
    book: "desk-rvr",
    tag: "Vol ≥ 2x · re-entry",
  },
];

export function listSetups(): SetupOption[] {
  const out: SetupOption[] = [];
  for (const strategy of activeStrategies()) {
    for (const setup of strategy.setups) {
      out.push({
        setup: setup.id,
        strategy: strategy.id,
        strategyName: strategy.name,
        version: strategy.version,
        label: setup.label,
        side: setup.side,
        option: setup.side === "LONG" ? "CE" : "PE",
        description: setup.description,
        book: "desk",
      });
    }
  }
  out.sort((a, b) => a.setup.localeCompare(b.setup));
  return [...out, ...BACKTEST_ONLY];
}

/** Why a set of setups cannot be run together, or null when it can. */
export function mixError(setupIds: string[]): string | null {
  const all = listSetups();
  const alone = all.find((s) => s.standalone && setupIds.includes(s.setup));
  if (alone && new Set(setupIds).size > 1) {
    return `${alone.setup} runs on its own — replay it in a run of its own`;
  }
  const books = new Set(
    setupIds.map((id) => all.find((s) => s.setup === id)?.book).filter(Boolean)
  );
  if (books.size > 1) {
    return "A/B/C, its variants (-ADR, -PB, -DL, -SK, -CAP, -35K, -ATR, -ATR600, -2X, -OEMA, -ATR2, -ATR1, -F, -FA, -EQ, -BB5, -BB15, -RB, -ATRF, -RBF, -ATR600U, -RV, -RVX, -RVR) and the NIFTY legs (-NIFTY, -NATR2, -NATR1, -NLVL2, -NLVL1) are alternatives, not additions — replay each set in a run of its own";
  }
  return null;
}

export function isKnownSetup(id: string): boolean {
  return listSetups().some((s) => s.setup === id);
}

/** The strategies the named setups belong to. */
export function strategiesFor(setupIds: string[]): string[] {
  const all = listSetups();
  const ids = new Set<string>();
  for (const id of setupIds) {
    const found = all.find((s) => s.setup === id);
    if (found) ids.add(found.strategy);
  }
  return [...ids].sort();
}
