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
   * ("desk"), a variant of them ("atr-stop-600", "atr600-u", "desk-p15", "desk-rv5", "desk-rv3", and the
   * sector filters "desk-sec1", "atr-stop-600-sec1", "atr600-u-sec1" ... -sec2, -sec6), NIFTY's
   * ("nifty-atr2"), or a standalone rule ("open-s1").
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
];

/*
 * Entry filters (2026-12-15): the desk's rule as it trades today (long v14 / short v10), frozen at
 * v1, with ONE entry filter added - exits and every other rule are the desk's.
 * Python: `FILTERS` in backtest/strategies.py, backtest/relrank.py; tests/test_entry_filters.py
 * checks these match.
 */
const DESK_LEGS = [
  { leg: "A", strategy: "breakout-retrace-21ema", name: "Level Break -> 21 EMA Retrace", label: "Break & retrace", side: "LONG", option: "CE" },
  { leg: "B", strategy: "breakout-retrace-21ema", name: "Level Break -> 21 EMA Retrace", label: "Support hold & level cross", side: "LONG", option: "CE" },
  { leg: "C", strategy: "breakdown-retrace-21ema", name: "Support Break -> 21 EMA Retrace (Short)", label: "Breakdown & retrace", side: "SHORT", option: "PE" },
] as const;

const RANK_RULE =
  "relative volume = the stock's volume from 09:15 to the signal minute against the median of the same window over the last 20 sessions, and at least 1.5x";

const ENTRY_FILTERS = [
  {
    suffix: "P15",
    name: "premium >= Rs 15",
    tag: "Premium ≥ ₹15",
    description:
      "The desk's rule (long v14 / short v10), taken only when the option's premium at entry is ₹15 or more - no cheap options, where one price step is a large share of the price.",
  },
  {
    suffix: "RV5",
    name: "top 5 by relative volume",
    tag: "Top 5 rel. volume",
    description: `The desk's rule (long v14 / short v10), taken only when the stock is in the top 5 of the day's watched stocks by relative volume at the signal minute (${RANK_RULE}).`,
  },
  {
    suffix: "RV3",
    name: "top 3 by relative volume",
    tag: "Top 3 rel. volume",
    description: `The desk's rule (long v14 / short v10), taken only when the stock is in the top 3 of the day's watched stocks by relative volume at the signal minute (${RANK_RULE}).`,
  },
];

const FILTER_VARIANTS: SetupOption[] = ENTRY_FILTERS.flatMap((f) =>
  DESK_LEGS.map((l) => ({
    setup: `${l.leg}-${f.suffix}`,
    strategy: `${l.strategy}-${f.suffix.toLowerCase()}`,
    strategyName: `${l.name} [${f.name}]`,
    version: 1,
    label: `${l.label} (${f.tag})`,
    side: l.side,
    option: l.option,
    description: f.description,
    backtestOnly: true,
    book: `desk-${f.suffix.toLowerCase()}`,
    tag: f.tag,
  }))
);

/*
 * Sector filters (2026-12-16): trade only stocks whose sector is in the right phase. The quadrant is
 * the desk's rotation (lib/sector/rotation.ts) on the sector chain rebuilt from the VPS archive
 * (backtest/sectors.py, Mongo sector_index_vps - the "Sector data (VPS)" card on this page), read at
 * the close of the trading day before the trade. A stock whose sector has no index is skipped.
 * On the desk's A/B/C (long v14 / short v10), ATR600's A/B/C and ATR600U's A/C, each frozen at v1
 * with ONE filter added. Python: `SECTOR_FILTERS` / `SECTOR_BASES` in backtest/strategies.py;
 * tests/test_sector_filter.py checks these match.
 */
const SECTOR_RULE =
  "The sector's quadrant at the previous session's close, on the sector chain rebuilt from the VPS archive; a stock whose sector has no index (under 8 members) is skipped.";

const SECTOR_FILTERS = [
  {
    suffix: "SEC1",
    name: "sector: long Leading, short Lagging",
    tag: "Sector · long Leading · short Lagging",
    description: `Long only when the stock's sector is Leading, short only when it is Lagging. ${SECTOR_RULE}`,
  },
  {
    suffix: "SEC2",
    name: "sector: long Leading, short Weakening",
    tag: "Sector · long Leading · short Weakening",
    description: `Long only when the stock's sector is Leading, short only when it is Weakening. ${SECTOR_RULE}`,
  },
  {
    suffix: "SEC6",
    name: "sector: long not Lagging, short any",
    tag: "Sector · long not Lagging · short any",
    description: `Long in any sector that is not Lagging, short in any sector. ${SECTOR_RULE}`,
  },
];

/** The books the sector filters are built on, besides the desk's own legs. */
const SECTOR_BASE_BOOKS = ["atr-stop-600", "atr600-u"];

function sectorVariants(): SetupOption[] {
  const bases: SetupOption[] = [
    ...DESK_LEGS.map((l) => ({
      setup: l.leg,
      strategy: l.strategy,
      strategyName: l.name,
      version: 1,
      label: l.label,
      side: l.side,
      option: l.option,
      description: "The desk's rule (long v14 / short v10).",
      book: "desk",
    })),
    ...BACKTEST_ONLY.filter((s) => SECTOR_BASE_BOOKS.includes(s.book)),
  ];
  return SECTOR_FILTERS.flatMap((f) =>
    bases.map((b) => ({
      setup: `${b.setup}-${f.suffix}`,
      strategy: `${b.strategy}-${f.suffix.toLowerCase()}`,
      strategyName: `${b.strategyName} [${f.name}]`,
      version: 1,
      label: `${b.label} (${f.tag})`,
      side: b.side,
      option: b.option,
      description: `${f.description} Rule: ${b.description}`,
      backtestOnly: true,
      book: `${b.book}-${f.suffix.toLowerCase()}`,
      tag: f.tag,
    }))
  );
}

const SECTOR_VARIANTS = sectorVariants();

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
  return [...out, ...BACKTEST_ONLY, ...FILTER_VARIANTS, ...SECTOR_VARIANTS];
}

/**
 * Books whose legs may share one run (2026-12-13): ATR600U has no B, so its A and C may run beside
 * ATR600's B - one version of each leg. Mirrors `BOOK_FAMILY` in backtest/strategies.py.
 */
const BOOK_FAMILY: Record<string, string> = { "atr-stop-600": "atr600", "atr600-u": "atr600" };
// The sector-filtered ATR600 / ATR600U books pair the same way, one filter at a time.
for (const f of SECTOR_FILTERS) {
  const s = f.suffix.toLowerCase();
  BOOK_FAMILY[`atr-stop-600-${s}`] = `atr600-${s}`;
  BOOK_FAMILY[`atr600-u-${s}`] = `atr600-${s}`;
}

export function bookFamily(book: string | undefined): string | undefined {
  return book == null ? book : (BOOK_FAMILY[book] ?? book);
}

/** The leg a setup runs: "A-ATR600U" is leg A, "A-ATR600U-SEC1" too. */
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
    return "A/B/C and its variants (-ATR600, -ATR600U, -P15, -RV5, -RV3, -SEC1, -SEC2, -SEC6) and the NIFTY legs (-NATR2) are alternatives, not additions — replay each set in a run of its own (A-ATR600U / C-ATR600U may run with B-ATR600, and the same with one -SEC filter)";
  }
  if (books.size > 1) {
    const legs = [...new Set(setupIds)].map(legOf);
    const twice = [...new Set(legs.filter((leg, i) => legs.indexOf(leg) !== i))].sort();
    if (twice.length > 0) return `Leg ${twice.join(", ")} picked twice — pick one version of each leg`;
  }
  return null;
}

/** A leg with a sector filter (-SEC1 / -SEC2 / -SEC6): its run covers only the sector data's window. */
export function isSectorSetup(id: string): boolean {
  return SECTOR_VARIANTS.some((s) => s.setup === id);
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
