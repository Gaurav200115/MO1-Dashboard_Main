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
   * ("desk") or a variant of them ("atr-stop-600", "atr600-u", "desk-b-atr", NIFTY's "nifty-b-atr"), or a rule of its own (NIFTY's afternoon "pm-afternoon"). S1-0930 / S1-0945, -P15 / -RV5 / -RV3,
   * the -SEC filters and NIFTY's -NATR2 were removed 2026-12-21 (archive/removed-strategies-2026-12-21);
   * -H1EQ, -WALL3 / -WALL5, the quant ideas and NIFTY's Gamma Blast 2026-12-30 (archive/removed-strategies-2026-12-30).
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
  /** The MTF swing: "stock" buys the share itself. Set means the run reads the 5 years of stock prices, not the option range. */
  trades?: "stock";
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
      "ATR600 exit; entries until the run's \"Entries until\" (13:00 as live).",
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
      "ATR600 exit; entries until the run's \"Entries until\" (13:00 as live).",
    backtestOnly: true,
    book: "atr600-u",
    tag: "ATR600U",
  },

  /*
   * B on the ATR stop (2026-12-30, Gaurav: "test B also on the ATR basis"). The desk exactly as it runs live
   * (long v14 / short v10) with one change: B trades A's and C's exit instead of the ₹550 - SL = the stock's
   * 5-min ATR(14) in premium points, capped at ₹1,000 a lot, then the ₹600 ladder (cost at +900, +600 locked
   * at +1,200, every +600). A-BATR and C-BATR are the desk's A and C unchanged, so the three together are the
   * desk with only B's exit changed; B-BATR alone is B on the ATR stop.
   *
   * Python: `B_ATR_LONG` / `B_ATR_SHORT` in backtest/strategies.py; tests/test_b_atr.py checks these
   * entries match.
   */
  ...(
    [
      ["A", "breakout-retrace-21ema", "Break & retrace", "LONG"],
      ["B", "breakout-retrace-21ema", "Support hold & level cross", "LONG"],
      ["C", "breakdown-retrace-21ema", "Breakdown & retrace", "SHORT"],
    ] as const
  ).map(
    ([leg, strategy, label, side]): SetupOption => ({
      setup: `${leg}-BATR`,
      strategy: `${strategy}-batr`,
      strategyName: `${
        side === "SHORT" ? "Support Break → 21 EMA Retrace (Short)" : "Level Break → 21 EMA Retrace"
      } [B on the ATR stop]`,
      version: 1,
      label,
      side,
      option: side === "LONG" ? "CE" : "PE",
      description:
        leg === "B"
          ? "Setup B exactly as the desk runs it, but with A's and C's exit: SL = the stock's 5-min ATR(14) in option " +
            "premium points, max ₹1,000 a lot; SL to cost at +₹900, +₹600 locked at +₹1,200, then every +₹600. No ₹550."
          : `Setup ${leg} exactly as the desk runs it - run it with B-BATR to see the desk with only B's exit changed.`,
      backtestOnly: true,
      book: "desk-b-atr",
      tag: leg === "B" ? "B · ATR stop" : "as the desk",
    })
  ),

  /*
   * B on the ATR stop, on NIFTY (2026-12-31, Gaurav: "let's try this BATR in the Nifty as well"). A-BATR /
   * B-BATR / C-BATR exactly, on NIFTY's own weekly options: levels from NIFTY's previous session (pivots +
   * the weekly chain's OI), NIFTY's 21 EMA and 5-min ATR, the nearest weekly ATM option, 1 lot (65). B on A's
   * and C's exit: SL = NIFTY's 5-min ATR(14) in premium points, max ₹1,000 a lot, then the ₹600 ladder. Each
   * setup at most once a day, 3 open. Expiry day trades the contract expiring that day.
   *
   * Python: `NIFTY_B_ATR_LONG` / `NIFTY_B_ATR_SHORT` in backtest/strategies.py; tests/test_nifty_batr.py
   * checks these entries match.
   */
  ...(
    [
      ["A", "breakout-retrace-21ema", "Break & retrace", "LONG"],
      ["B", "breakout-retrace-21ema", "Support hold & level cross", "LONG"],
      ["C", "breakdown-retrace-21ema", "Breakdown & retrace", "SHORT"],
    ] as const
  ).map(
    ([leg, strategy, label, side]): SetupOption => ({
      setup: `${leg}-NBATR`,
      strategy: `nifty-${strategy}-batr`,
      strategyName: `NIFTY ${
        side === "SHORT" ? "Support Break → 21 EMA Retrace (Short)" : "Level Break → 21 EMA Retrace"
      } [B on the ATR stop]`,
      version: 1,
      label: `NIFTY ${label.toLowerCase()}`,
      side,
      option: side === "LONG" ? "CE" : "PE",
      description:
        (leg === "B"
          ? "Setup B on NIFTY with A's and C's exit: SL = NIFTY's 5-min ATR(14) in option premium points, max ₹1,000 a lot; " +
            "SL to cost at +₹900, +₹600 locked at +₹1,200, then every +₹600. No ₹550."
          : `Setup ${leg} on NIFTY exactly as the desk runs it on stocks - run it with B-NBATR to see the whole set on NIFTY.`) +
        " NIFTY's weekly ATM option, 1 lot; levels from NIFTY's previous session and its weekly chain's OI; each setup once a day.",
      backtestOnly: true,
      book: "nifty-b-atr",
      tag: leg === "B" ? "NIFTY · B · ATR stop" : "NIFTY · as the desk",
      instrument: "NIFTY",
    })
  ),

  /*
   * The 1-hour swing (2026-12-24, Gaurav's spec). The desk's A, B and C entries as they run live, on
   * 1-HOUR candles with the 55 EMA (not the 21 on 5-min): every check the desk makes on a 1-minute
   * close made on a 1-hour close. Levels: the previous session's pivots + OI. Entries on any 1-hour
   * close up to 15:14 (v2; v1 had the desk's 13:00), 1 a stock a day, 3 open. Held up to 3 sessions (out 15:15 on the 3rd; an option also on its expiry day).
   * SL = the stock's 1-hour ATR(14) / 2; at +1 ATR the SL goes to cost, then up 1 ATR every 1 ATR.
   * The ATM option, 1 lot, the ATR in premium points. (The stock version, -H1EQ, was removed 2026-12-30.)
   *
   * Python: `H1_LONG` / `H1_SHORT` in backtest/strategies.py, replayed by
   * backtest/hour_swing.py; tests/test_hour_swing.py checks these entries match.
   */
  ...(
    [
      ["A-H1", "breakout-retrace-55ema-h1", "Break & retrace", "LONG", "h1-option"],
      ["B-H1", "breakout-retrace-55ema-h1", "Support hold & level cross", "LONG", "h1-option"],
      ["C-H1", "breakdown-retrace-55ema-h1", "Breakdown & retrace", "SHORT", "h1-option"],
    ] as const
  ).map(([setup, strategy, label, side, book]): SetupOption => {
    const tag = "1-hour, 55 EMA, SL 1h ATR/2, BE at +1 ATR then +1 ATR steps, hold 3 days";
    return {
      setup,
      strategy,
      strategyName:
        side === "SHORT" ? `Support Break → 55 EMA Retrace (Short) [${tag}]` : `Level Break → 55 EMA Retrace [${tag}]`,
      version: 2,
      label,
      side,
      option: side === "LONG" ? "CE" : "PE",
      description:
        `Setup ${setup[0]} exactly as the desk runs it, on 1-hour closes with the 55 EMA (1-hour candles). ` +
        "Entries on any 1-hour close up to 15:14. Held up to 3 sessions. SL = 1-hour ATR(14) / 2 in option premium " +
        "points; ATM option, 1 lot. At +1 ATR the SL moves to cost, then up 1 ATR for every further 1 ATR.",
      backtestOnly: true,
      book,
      tag: "1H · option · hold 3d",
    };
  }),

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

  /*
   * NIFTY's afternoon window (2027-01-01, Gaurav: "from 1:45 p.m. to 3 p.m. there is a move in Nifty most of the
   * times ... the entry can be from 1:45 to 2:20 and exit till 3 p.m. or 3:15"): three rules of their own, each
   * long or short, entries on the 5-minute closes of 13:45-14:20, NIFTY's weekly ATM call or put, 1 lot, one trade
   * a day each. Stop = the rule's own line, the premium capped at ₹1,000 a lot; ATR600's ₹600 ladder. v1 holds the
   * grid's middle settings; each takes its grid winner's after `run.py afternoon`.
   *
   * Python: `PMS` in backtest/strategies.py, replayed by backtest/afternoon.py; tests/test_afternoon.py checks
   * these entries match.
   */
  ...(
    [
      ["PM-EMA", "nifty-pm-ema", "NIFTY afternoon: 21 / 55 EMA pullback", "21/55 EMA",
        "The 21 EMA over the 55 (under, for a short); the 3 candles before all close within 0.10% of the 21 EMA, on the 55's right side; the signal candle closes past their high (low). Line: the 55 EMA."],
      ["PM-FIB", "nifty-pm-fib", "NIFTY afternoon: Fibonacci pullback of the day's move", "Fibonacci",
        "The day's move to 13:45, at least 0.3%: a pullback to its 38.2% retracement, no close past the 78.6%, then a close past the previous candle the move's way. Line: the 78.6% level."],
      ["PM-ST", "nifty-pm-st", "NIFTY afternoon: 5-min Supertrend", "Supertrend",
        "The 5-min Supertrend (10, 3) turns inside the window: trade the new direction. Line: the Supertrend line - out when it turns back."],
    ] as const
  ).map(
    ([setup, strategy, name, tag, rule]): SetupOption => ({
      setup,
      strategy,
      strategyName: name,
      version: 1,
      label: name,
      side: "BOTH",
      option: "CE/PE",
      description:
        `${rule} Entries on the 5-min closes of 13:45-14:20, only the day's way (NIFTY at 13:45 against the previous close); ` +
        "NIFTY's weekly ATM call or put, 1 lot, one trade a day. A 1-min NIFTY close past the line exits; the premium never loses " +
        "more than ₹1,000 a lot. Cost at +₹900, +₹600 locked at +₹1,200, then every +₹600. Out at 15:15.",
      backtestOnly: true,
      book: "pm-afternoon",
      tag: `NIFTY · 13:45-14:20 · ${tag}`,
      instrument: "NIFTY",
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
    return "A/B/C, its variants (-ATR600, -ATR600U, -BATR), NIFTY's -NBATR, the 1-hour swing, the MTF swings and NIFTY's afternoon PM- rules are alternatives, not additions — replay each set in a run of its own (A-ATR600U / C-ATR600U may run with B-ATR600)";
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
