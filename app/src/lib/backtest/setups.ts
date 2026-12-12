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
   * ("desk"), a variant of them ("atr-stop-600", "atr600-u", "desk-rv", "desk-rvx",
   * "desk-rvr", "desk-u14", "desk-u05"), NIFTY's ("nifty-atr2"), or a standalone rule ("open-s1").
   * Mirrors `book_of` in backtest/strategies.py.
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
 * here instead. The Python side defines the same rules in
 * `backtest/strategies.py`; the id, setup and version must match.
 */
/** A-U14 / B-U14 / C-U14 (2026-12-11): the desk's rule as it trades today, frozen (backtest/strategies.py U14). */
const U14_DESCRIPTION =
  "The desk's rule exactly as it trades on 11 Dec 2026 (long v14 / short v10: A and C ATR600U with the wick rule, B on its ₹550 ladder), frozen - plain A / B / C follow the desk when it changes, these never do.";

/** A-U05 / C-U05 (2026-12-12): the desk's ATR600U A and C with the 0.8% band made 0.5% (backtest/strategies.py U05). */
const U05_DESCRIPTION =
  "The desk's A / C as they trade at long v14 / short v10 (ATR600U entry with the wick rule, SL the 5-min ATR capped ₹1,000, ₹600 ladder, cost at +900), frozen, with the 0.8% band made 0.5% twice: a level is confirmed only when its OI strike is within 0.5% of the pivot, and the break counts only on a candle trading within 0.5% of the level (Current Special at 0.5%). Backtest only.";

const BACKTEST_ONLY: SetupOption[] = [
  /*
   * The ATR600 exit (2026-11-25). Entries: the ADR retrace with the per-pivot skew
   * (frozen at v1); the SL is the stock's ATR(14) on 5-minute bars / 3, applied straight
   * to the option premium in points, so R = ATR/3 × lot - no ₹550, no floor, no ceiling.
   * The ladder in fixed ₹600 steps: cost at +900, +600 at +1,200, then every +600.
   *
   * Python: `BREAKOUT_RETRACE_21EMA_ATR600` / `BREAKDOWN_RETRACE_21EMA_ATR600` in
   * backtest/strategies.py; tests/test_atr_stop.py checks these three entries match.
   */
  {
    setup: "A-ATR600",
    strategy: "breakout-retrace-21ema-atr600",
    strategyName: "Level Break → 21 EMA Retrace [ATR/3 SL, ladder Rs 600]",
    version: 1,
    label: "Break & retrace",
    side: "LONG",
    option: "CE",
    description:
      "Setup A (per-pivot skew, ADR retrace). " +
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
      "Setup B. " +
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
      "Setup C (per-pivot skew, ADR retrace). " +
      "SL = the stock's 5-min ATR(14) / 3, in option premium points (ATR 14.40 → SL 4.80 under the fill); R = that × lot. No ₹550. " +
      "Ladder in fixed ₹600 steps: SL to cost at +₹900, +₹600 locked at +₹1,200, then every +₹600.",
    backtestOnly: true,
    book: "atr-stop-600",
    tag: "ATR/3 SL · ladder ₹600 · BE ₹900",
  },

  /*
   * NIFTY on the ATR600 exit (2026-11-29). A/B/C on every pivot of NIFTY's weekly options,
   * the stop at NIFTY's 5-min ATR / 2 in premium points; ₹600 ladder, re-arm, 2 entries a
   * day, no entries on the weekly expiry day.
   *
   * Python: `NIFTY_BREAKOUT_RETRACE_21EMA_NATR2` / `NIFTY_BREAKDOWN_RETRACE_21EMA_NATR2` in
   * backtest/strategies.py; tests/test_nifty_atr.py checks these three entries match.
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
  {
    setup: "A-U14",
    strategy: "breakout-retrace-21ema-u14",
    strategyName: "Level Break → 21 EMA Retrace [frozen: desk long v14 / short v10]",
    version: 1,
    label: "Break & retrace (frozen v14)",
    side: "LONG",
    option: "CE",
    description: U14_DESCRIPTION,
    backtestOnly: true,
    book: "desk-u14",
    tag: "Frozen v14/v10",
  },
  {
    setup: "B-U14",
    strategy: "breakout-retrace-21ema-u14",
    strategyName: "Level Break → 21 EMA Retrace [frozen: desk long v14 / short v10]",
    version: 1,
    label: "Support hold & level cross (frozen v14)",
    side: "LONG",
    option: "CE",
    description: U14_DESCRIPTION,
    backtestOnly: true,
    book: "desk-u14",
    tag: "Frozen v14/v10",
  },
  {
    setup: "C-U14",
    strategy: "breakdown-retrace-21ema-u14",
    strategyName: "Support Break → 21 EMA Retrace (Short) [frozen: desk long v14 / short v10]",
    version: 1,
    label: "Breakdown & retrace (frozen v10)",
    side: "SHORT",
    option: "PE",
    description: U14_DESCRIPTION,
    backtestOnly: true,
    book: "desk-u14",
    tag: "Frozen v14/v10",
  },
  {
    setup: "A-U05",
    strategy: "breakout-retrace-21ema-u05",
    strategyName: "Level Break → 21 EMA Retrace [0.5% band: levels and Current Special]",
    version: 1,
    label: "Break & retrace (0.5% band)",
    side: "LONG",
    option: "CE",
    description: U05_DESCRIPTION,
    backtestOnly: true,
    book: "desk-u05",
    tag: "0.5% band",
  },
  {
    setup: "C-U05",
    strategy: "breakdown-retrace-21ema-u05",
    strategyName: "Support Break → 21 EMA Retrace (Short) [0.5% band: levels and Current Special]",
    version: 1,
    label: "Breakdown & retrace (0.5% band)",
    side: "SHORT",
    option: "PE",
    description: U05_DESCRIPTION,
    backtestOnly: true,
    book: "desk-u05",
    tag: "0.5% band",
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
    return "A/B/C and its variants (-ATR600, -ATR600U, -RV, -RVX, -RVR, -U14) and the NIFTY legs (-NATR2) are alternatives, not additions — replay each set in a run of its own";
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
