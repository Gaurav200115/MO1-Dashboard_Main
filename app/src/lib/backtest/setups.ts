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
   * ("desk") or a variant of them ("atr-stop-600", "atr600-u"). S1-0930 / S1-0945, -P15 / -RV5 / -RV3,
   * the -SEC filters and NIFTY's -NATR2 were removed 2026-12-21 (archive/removed-strategies-2026-12-21).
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
  /**
   * The quant ideas and the MTF swing: "stock" buys or shorts the share itself, "option" buys an option,
   * "study" trades nothing. Set means the run reads the 5 years of stock prices, not the option range.
   */
  trades?: "stock" | "option" | "study";
  /** The account this rule is meant for, filled in when it is picked (half of it is used, as always). */
  account?: number;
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
   * The 1-hour swing (2026-12-24, Gaurav's spec). The desk's A, B and C entries as they run live, on
   * 1-HOUR candles with the 55 EMA (not the 21 on 5-min): every check the desk makes on a 1-minute
   * close made on a 1-hour close. Levels: the previous session's pivots + OI. Entries on any 1-hour
   * close up to 15:14 (v2; v1 had the desk's 13:00), 1 a stock a day, 3 open. Held up to 3 sessions (out 15:15 on the 3rd; an option also on its expiry day).
   * SL = the stock's 1-hour ATR(14) / 2; at +1 ATR the SL goes to cost, then up 1 ATR every 1 ATR.
   * Two books, run apart: -H1 the ATM option (ATR in premium points), -H1EQ the stock for delivery,
   * Rs 35,000 a trade (A and B only - a cash short cannot be held overnight).
   *
   * Python: `H1_LONG` / `H1_SHORT` / `H1EQ_LONG` in backtest/strategies.py, replayed by
   * backtest/hour_swing.py; tests/test_hour_swing.py checks these entries match.
   */
  ...(
    [
      ["A-H1", "breakout-retrace-55ema-h1", "Break & retrace", "LONG", "h1-option"],
      ["B-H1", "breakout-retrace-55ema-h1", "Support hold & level cross", "LONG", "h1-option"],
      ["C-H1", "breakdown-retrace-55ema-h1", "Breakdown & retrace", "SHORT", "h1-option"],
      ["A-H1EQ", "breakout-retrace-55ema-h1-stock", "Break & retrace (stock)", "LONG", "h1-stock"],
      ["B-H1EQ", "breakout-retrace-55ema-h1-stock", "Support hold & level cross (stock)", "LONG", "h1-stock"],
    ] as const
  ).map(([setup, strategy, label, side, book]): SetupOption => {
    const stock = book === "h1-stock";
    const tag = "1-hour, 55 EMA, SL 1h ATR/2, BE at +1 ATR then +1 ATR steps, hold 3 days";
    return {
      setup,
      strategy,
      strategyName:
        side === "SHORT"
          ? `Support Break → 55 EMA Retrace (Short) [${tag}]`
          : stock
            ? `Level Break → 55 EMA Retrace [stock, delivery, Rs 35,000 a trade, ${tag}]`
            : `Level Break → 55 EMA Retrace [${tag}]`,
      version: 2,
      label,
      side,
      option: side === "LONG" ? "CE" : "PE",
      description:
        `Setup ${setup[0]} exactly as the desk runs it, on 1-hour closes with the 55 EMA (1-hour candles). ` +
        "Entries on any 1-hour close up to 15:14. Held up to 3 sessions. SL = 1-hour ATR(14) / 2" +
        (stock ? " on the stock's price; the stock bought for delivery, ₹35,000 a trade. " : " in option premium points; ATM option, 1 lot. ") +
        "At +1 ATR the SL moves to cost, then up 1 ATR for every further 1 ATR.",
      backtestOnly: true,
      book,
      tag: stock ? "1H · stock · hold 3d" : "1H · option · hold 3d",
    };
  }),

  /*
   * Stronger OI walls (2026-12-24, Gaurav's spec). The desk's A, B and C exactly as they run live; only
   * the OI wall changes: one side at least 3x (or 5x) the other instead of 1.8x, AND that side's OI
   * among the 3 highest of its side in the ATM ±8 window. The major's own 5x bar for R1, R3, S1, S3
   * stays. Two books, 3x and 5x, run apart.
   *
   * Python: `WALL3_*` / `WALL5_*` in backtest/strategies.py, the filter in backtest/levels.py
   * `top_oi_walls`; tests/test_oi_walls.py checks these entries match.
   */
  ...([3, 5] as const).flatMap((ratio) =>
    (
      [
        ["A", "breakout-retrace-21ema", "Break & retrace", "LONG"],
        ["B", "breakout-retrace-21ema", "Support hold & level cross", "LONG"],
        ["C", "breakdown-retrace-21ema", "Breakdown & retrace", "SHORT"],
      ] as const
    ).map(
      ([leg, strategy, label, side]): SetupOption => ({
        setup: `${leg}-WALL${ratio}`,
        strategy: `${strategy}-wall${ratio}`,
        strategyName: `${
          side === "SHORT" ? "Support Break → 21 EMA Retrace (Short)" : "Level Break → 21 EMA Retrace"
        } [OI wall ${ratio}x + top 3 OI]`,
        version: 1,
        label,
        side,
        option: side === "LONG" ? "CE" : "PE",
        description:
          `Setup ${leg} exactly as the desk runs it, with stronger OI walls: a resistance needs call OI at least ` +
          `${ratio}x put OI and among the 3 highest call OI of the ATM ±8 strikes; a support the same with put OI.`,
        backtestOnly: true,
        book: `wall-${ratio}x`,
        tag: `OI wall ${ratio}x · top 3 OI`,
      })
    )
  ),

  /*
   * The quant ideas (2026-12-25, reports/Quant ideas for NIFTY 200 stocks.pdf): ideas 0, A1, B1, B2, B3
   * and C1. Each is a book of its own - one idea a run - and each finished run carries its marks
   * (`ideaCheck`, the "Check" button). They read stock prices, so the dates may go back 5 years.
   *
   * Python: `IDEAS` in backtest/strategies.py, replayed by edge_test.py, daily_ideas.py and
   * stock_ideas.py; tests/test_ideas.py checks these entries match.
   */
  ...(
    [
      ["IDEA0", "idea-0-edge-test", "Idea 0: edge test of the A, B, C signals", "BOTH", "study",
        "A study, no trades. Every A, B and C signal of the desk's rule, and how the stock moved after it (30 min to 3 days, NIFTY's move taken off) against random entries. Run this one first."],
      ["A1", "idea-a1-breakout-52w", "Idea A1: 52-week-high breakout, 3 ATR trail (stock)", "LONG", "stock",
        "The close is the highest of 250 sessions -> buy the next open. Trail 3 daily ATR under the highest close, no target. Size: ₹600 of risk."],
      ["A1-PB", "idea-a1-breakout-52w-pullback", "Idea A1 v2: 52-week-high breakout after a 21-day EMA pullback (stock)", "LONG", "stock",
        "A1, but it waits for a pullback to the 21-day EMA and a fresh close over the level that was broken."],
      ["B1", "idea-b1-dip-in-uptrend", "Idea B1: 3-day dip in an uptrend (stock)", "LONG", "stock",
        "Over the 200-day average and in the stronger half over 6 months: buy the 3 weakest over 3 days at the next open. Out after a close over the 5-day average or 5 sessions; emergency stop 3 daily ATR. ₹35,000 each, 3 open. Results days are not skipped (no calendar)."],
      ["B2", "idea-b2-hold-day2", "Idea B2: B's signal held to day 2 (stock)", "LONG", "stock",
        "Every B signal, bought in the stock for delivery, ₹35,000. Stop one daily ATR. Out 15:15 on day 2. The main test."],
      ["B2-D1", "idea-b2-hold-day1", "Idea B2: B's signal held to day 1 (stock)", "LONG", "stock",
        "B2, out on day 1. Only for the record."],
      ["B2-D3", "idea-b2-hold-day3", "Idea B2: B's signal held to day 3 (stock)", "LONG", "stock",
        "B2, out on day 3. Only for the record."],
      ["B3", "idea-b3-scored", "Idea B3: B2 with a win-chance score (stock)", "LONG", "stock",
        "B2, but only signals a win-chance formula gives 50% or more. It learns each month from signals already finished and takes nothing until it has seen 100. Useful only if B2 passes."],
      ["C1", "idea-c1-short", "Idea C1: C's breakdown sold short, intraday (stock)", "SHORT", "stock",
        "Every C signal: the stock sold short for the day, ₹35,000, stop one daily ATR, out 15:15."],
      ["C1-PUT", "idea-c1-put", "Idea C1: C's breakdown with a bought put", "SHORT", "option",
        "Every C signal: buy the ATM put, 1 lot. Out when the stock reaches one daily ATR over the entry, or 15:15."],
      ["C1-WARN", "idea-c1-warning", "Idea C1: B2 with C as a do-not-buy warning (stock)", "LONG", "stock",
        "B2, without the B signals in a stock whose C signal has already fired that day."],
    ] as const
  ).map(
    ([setup, strategy, name, side, trades, description]): SetupOption => ({
      setup,
      strategy,
      strategyName: name,
      version: 1,
      label: name,
      side,
      option: side === "LONG" ? "CE" : side === "SHORT" ? "PE" : "CE/PE",
      trades,
      description,
      backtestOnly: true,
      book: `idea-${setup.toLowerCase()}`,
    })
  ),

  /*
   * Gamma Blast on NIFTY's expiry days (2026-12-27): the alerts of scripts/gamma_alert, traded over the
   * archive. Each is a run of its own; the finished run carries its marks ("Check").
   *
   * Python: `GAMMAS` in backtest/strategies.py, replayed by gamma_blast.py; tests/test_gamma_blast.py
   * checks these entries match.
   */
  ...(
    [
      ["GB4", "gamma-blast-4", "Gamma Blast: every 4/4 alert (NIFTY weekly, ATM)", "score 4",
        "On every NIFTY expiry the live alert's own score, every 5 minutes from 13:30. At 4/4: buy 1 lot of the ATM call (up) or put (down) one minute later. Stop 50% of the premium; once doubled, half of the highest premium. Out 15:20, 2 trades a day. Run this one first."],
      ["GB3", "gamma-blast-3", "Gamma Blast: every 3/4 and 4/4 alert (NIFTY weekly, ATM)", "score 3+",
        "The same trades on the watchlist alerts too, bought towards the OI wall."],
      ["GB1400", "gamma-blast-1400", "Gamma Blast yardstick: call + put at 14:00 (NIFTY weekly, ATM)", "no score",
        "No score: the ATM call and the ATM put at 14:00 on every expiry, same stop and exit. What the score has to beat."],
    ] as const
  ).map(
    ([setup, strategy, name, tag, description]): SetupOption => ({
      setup,
      strategy,
      strategyName: name,
      version: 1,
      label: name,
      side: "BOTH",
      option: "CE/PE",
      description,
      backtestOnly: true,
      book: strategy,
      tag,
      instrument: "NIFTY",
    })
  ),

  /*
   * The MTF swing (2026-12-29, Gaurav's rules): stocks bought on Kotak Neo's Margin Trading Facility and
   * held up to 10 trading days. The two differ only in how far back the sectors' return is measured.
   *
   * Python: `MTFS` in backtest/strategies.py, replayed by mtf_swing.py; tests/test_mtf_swing.py checks
   * these entries match.
   */
  ...(
    [
      ["MTF-1M", "mtf-swing-1m", "MTF swing: top 3 sectors by 1-month return (stock, Kotak MTF)", "1-month", "The main version."],
      ["MTF-3M", "mtf-swing-3m", "MTF swing: top 3 sectors by 3-month return (stock, Kotak MTF)", "3-month", "The same rule, to compare."],
    ] as const
  ).map(
    ([setup, strategy, name, months, note]): SetupOption => ({
      setup,
      strategy,
      strategyName: name,
      version: 1,
      label: name,
      side: "LONG",
      option: "CE",
      trades: "stock",
      account: 120000,
      description:
        `${note} Only stocks in the 3 sectors with the best ${months} return. Every 15-min close of the last 5-10 sessions ` +
        "between weekly S1 and R2, then the 55 EMA crosses over the 144: limit buy at the range's highest-volume price, waiting " +
        "2 days at most. SL the second pivot below. At 1:2 the SL goes to 1.5R, at 1:3 to 2.5R, and on. Out by day 10. " +
        "₹10,000 of own money at 4x, 5 positions, Kotak MTF charges.",
      backtestOnly: true,
      book: strategy,
      tag: `15-min · sectors ${months}`,
    })
  ),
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

/**
 * Books whose legs may share one run (2026-12-13): ATR600U has no B, so its A and C may run beside
 * ATR600's B - one version of each leg. Mirrors `BOOK_FAMILY` in backtest/strategies.py.
 */
const BOOK_FAMILY: Record<string, string> = { "atr-stop-600": "atr600", "atr600-u": "atr600" };

export function bookFamily(book: string | undefined): string | undefined {
  return book == null ? book : (BOOK_FAMILY[book] ?? book);
}

/** The leg a setup runs: "A-ATR600U" is leg A. */
export function legOf(setup: string): string {
  return setup.split("-")[0];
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
  if (new Set([...books].map(bookFamily)).size > 1) {
    return "A/B/C, its variants (-ATR600, -ATR600U, -WALL3, -WALL5), the quant ideas, Gamma Blast and the MTF swings are alternatives, not additions — replay each set in a run of its own (A-ATR600U / C-ATR600U may run with B-ATR600)";
  }
  if (books.size > 1) {
    const legs = [...new Set(setupIds)].map(legOf);
    const twice = [...new Set(legs.filter((leg, i) => legs.indexOf(leg) !== i))].sort();
    if (twice.length > 0) return `Leg ${twice.join(", ")} picked twice — pick one version of each leg`;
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
