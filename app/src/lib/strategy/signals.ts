import type { ConfirmedLevel } from "@/lib/eod/confluence";
import { crossCandidates, type SymbolPlan } from "./levels";
import { rulerFor, type Ruler } from "./ruler";
import type {
  PhaseA,
  PhaseB,
  PhaseC,
  Retracement,
  SetupId,
  StrategyParams,
  TradeAdr,
} from "./types";

/**
 * The entry rules, as a state machine per stock.
 *
 * A machine rather than a predicate because both legs of the rule are about
 * *sequence*, not about a condition being true right now. "Below the level, then
 * crosses it, then retraces" cannot be answered from a single tick — price
 * sitting above a level says nothing about whether it ever crossed from below,
 * and the difference between those two is the whole setup.
 *
 * Every distance the retrace legs measure — the EMA zone, the minimum pullback,
 * the entry turn, the closed-bar kill line — is asked of a ruler (ruler.ts):
 * a fixed percent of price up to long v8 / short v4, the stock's own average
 * daily range from long v9 / short v5. The machine is the same for both.
 */

export interface SymbolState {
  symbol: string;

  /** Setup A — break the major resistance, then pull back to the EMA. */
  phaseA: PhaseA;
  crossedAt: number | null;
  crossPrice: number | null;
  /** Highest price seen since the break, so a real pullback can be required. */
  highSinceCross: number;
  /**
   * Lowest price reached since price entered the EMA zone, and when it got
   * there. This is the pivot the entry rebound is measured off, and it keeps
   * falling for as long as the pullback deepens — so the trigger always sits
   * 0.2% above wherever the retracement actually bottomed, not above wherever it
   * first happened to touch the zone.
   */
  zoneLow: number | null;
  zoneAt: number | null;

  /** Setup B — holding above the major support, crossing some other level. */
  phaseB: PhaseB;
  /** Pivot label -> was price below this level on the previous read. */
  below: Map<string, boolean>;

  /**
   * Setup C — the short. Mirror of A: break the major support downward, rally
   * back to the 21 EMA, then roll over off the high of that rally.
   */
  phaseC: PhaseC;
  brokeAt: number | null;
  /** Lowest price since the breakdown, so a real rally back can be required. */
  lowSinceBreak: number;
  /** Highest price reached inside the EMA zone — what the drop is measured off. */
  zoneHigh: number | null;
  zoneHighAt: number | null;

  /*
   * ATR600U (`uEntry`, long v13 / short v9) - setup A: has a 1-minute close been back under the
   * level since the break (way 1), the lowest close since the break, and has a close been above
   * the 21 EMA since the break (way 2's real pullback). Setup C: the mirror.
   */
  uWentBelow: boolean;
  uLow: number | null;
  uAboveEma: boolean;
  uWentAbove: boolean;
  uHigh: number | null;
  uBelowEma: boolean;

  lastLtp: number | null;
  tradesToday: number;
  /** Why the last evaluation did not produce a signal, for the status panel. */
  note: string | null;
}

export interface Signal {
  setup: SetupId;
  symbol: string;
  spot: number;
  ema: number;
  /** Setup A: the resistance broken. Setup B: the level crossed. */
  level: ConfirmedLevel;
  /** Setup B: the major support being held above. Null for setup A. */
  basis: ConfirmedLevel | null;
  /** Setup A: the pullback this entry was taken off. Null for setup B. */
  retracement: Retracement | null;
  crossedAt: number | null;
  at: number;
  /** ADR-measured rules: the stock's ADR and the bands it set. Null under the percent rule. */
  adr: TradeAdr | null;
  /** ATR600U only: the re-break (way 1) or the close at the EMA (way 2). */
  path?: "re-break" | "ema-close";
}

/**
 * Seeded from the previous session's official close rather than from the first
 * tick of the day.
 *
 * This is deliberate and it changes what the rule does. A stock that closed
 * below its major resistance and gaps open above it has crossed that level —
 * the cross happened in the auction — and seeding from the first tick would
 * class it as "was never below" and sit out the entire move. Seeding from the
 * close treats the gap as the break it is.
 */
export function initialState(plan: SymbolPlan): SymbolState {
  const below = new Map<string, boolean>();
  for (const level of plan.marked) below.set(level.pivot, plan.close < level.pivotValue);

  const resistance = plan.majorResistance;
  const support = plan.majorSupport;
  return {
    symbol: plan.symbol,
    phaseA: resistance ? (plan.close < resistance.pivotValue ? "below" : "idle") : "idle",
    crossedAt: null,
    crossPrice: null,
    highSinceCross: 0,
    zoneLow: null,
    zoneAt: null,
    phaseC: support ? (plan.close > support.pivotValue ? "above" : "idle") : "idle",
    brokeAt: null,
    lowSinceBreak: 0,
    zoneHigh: null,
    zoneHighAt: null,
    phaseB: plan.majorSupport ? "watching" : "idle",
    below,
    uWentBelow: false,
    uLow: null,
    uAboveEma: false,
    uWentAbove: false,
    uHigh: null,
    uBelowEma: false,
    lastLtp: null,
    tradesToday: 0,
    note: null,
  };
}

export interface EvaluateInput {
  plan: SymbolPlan;
  state: SymbolState;
  params: StrategyParams;
  ltp: number;
  /**
   * The 1-minute candle's low and high, for the wick rule (`uWickClear`, long v14 / short v10).
   * Left out, the candle is taken to be its close alone - no wick.
   */
  low?: number | null;
  high?: number | null;
  /** EMA from the last closed bar, or null while it is still warming. */
  ema: number | null;
  /** Close of the last bar to have closed, for the invalidation test. */
  lastBarClose: number | null;
  at: number;
  /** False after the entry cutoff — tracking continues, entries do not. */
  entriesOpen: boolean;
  /**
   * Which legs this strategy runs. The long rule and the short rule are separate
   * strategies with separate state, and each must only be able to fire its own.
   */
  setups: ReadonlySet<SetupId>;
}

/**
 * Advances one stock's state by one tick and returns a signal if one fired.
 *
 * Level tracking runs even when entries are closed or the EMA is still warming.
 * Skipping it would leave the machine in the wrong phase the moment it *is*
 * allowed to trade — a break that happened during warm-up is still a break.
 */
export function evaluateSymbol(input: EvaluateInput): Signal | null {
  const { plan, state, params, ltp, ema, at } = input;
  if (!Number.isFinite(ltp) || ltp <= 0) return null;

  state.lastLtp = ltp;
  state.note = null;

  // `ready` is only ever false for the ADR rule on a stock with no ADR (under
  // 14 sessions of history, or not yet computed): it still tracks its levels,
  // but its A and C legs cannot arm without a band to arm against.
  const rule = rulerFor(plan, params);

  // --- Setup A: break the major resistance, then retrace to the EMA ----------
  const resistance = plan.majorResistance;
  if (input.setups.has("A") && resistance && state.phaseA !== "spent") {
    const level = resistance.pivotValue;

    if (state.phaseA === "idle" && ltp < level) {
      // Price came back under the level, so a fresh break is now observable.
      state.phaseA = "below";
    } else if (state.phaseA === "below" && ltp > level && !wickOnLevelA(input, level)) {
      state.phaseA = "crossed";
      state.crossedAt = at;
      state.crossPrice = ltp;
      state.highSinceCross = ltp;
      if (params.uEntry) {
        state.uWentBelow = false;
        state.uLow = null;
        state.zoneLow = null;
        state.zoneAt = null;
        // The break minute's own close counts towards way 2's "closed above the EMA first".
        state.uAboveEma = ema != null && ltp > ema;
      }
    } else if ((state.phaseA === "crossed" || state.phaseA === "retraced") && params.uEntry) {
      // Long v13: ATR600U - the re-break after the retrace, or a 1-min close at the EMA. No kill.
      state.highSinceCross = Math.max(state.highSinceCross, ltp);
      const signal = stepAU(input, resistance, rule);
      if (signal) return signal;
    } else if (state.phaseA === "crossed" || state.phaseA === "retraced") {
      state.highSinceCross = Math.max(state.highSinceCross, ltp);

      /*
       * A closed bar decisively under the EMA ends the setup rather than
       * arming it. The rule wants a pullback that the EMA holds; price closing
       * through it is the pullback failing, and re-requiring a fresh break is
       * what stops one dead break from arming all afternoon.
       */
      const broke =
        rule.ready &&
        ema != null &&
        input.lastBarClose != null &&
        rule.closedBelowZone(input.lastBarClose, ema);

      if (broke) {
        state.phaseA = ltp < level ? "below" : "idle";
        state.crossedAt = null;
        state.crossPrice = null;
        state.highSinceCross = 0;
        state.zoneLow = null;
        state.zoneAt = null;
      } else if (ema == null) {
        state.note = "EMA warming";
      } else if (!rule.ready) {
        state.note = "no ADR history";
      } else {
        /*
         * Two separate events, in order. Reaching the zone is the setup; turning
         * back up off the low of it is the trigger. Splitting them is the whole
         * point of the v2 change — entering on the touch buys into a pullback
         * that is still falling, and waiting for the rebound means the trade is
         * only taken once the EMA has actually held.
         */
        if (state.phaseA === "crossed") {
          if (!rule.near(ltp, ema)) {
            state.note = "waiting for retrace";
          } else if (!retraced(state, ltp, rule)) {
            /*
             * Price at the EMA is not the same event as price having come back
             * to it. If a break stalls and goes sideways, the EMA rises into the
             * price and the zone test starts passing without any retrace having
             * happened. Requiring price to be a band below its own post-break
             * high separates "pulled back" from "was caught up with".
             */
            state.note = "EMA caught up, no pullback";
          } else {
            state.phaseA = "retraced";
            state.zoneLow = ltp;
            state.zoneAt = at;
          }
        }

        if (state.phaseA === "retraced" && state.zoneLow != null) {
          // The pullback may deepen after it first reaches the zone; the rebound
          // is always measured from the lowest point it actually reached.
          if (ltp < state.zoneLow) state.zoneLow = ltp;

          const low = state.zoneLow;
          const trigger = rule.triggerUp(low);

          if (ltp < trigger) {
            state.note = `retraced to ${low.toFixed(2)}, needs ${showTrigger(trigger, "up")}`;
          } else if (ltp <= ema) {
            /*
             * The zone is two-sided so a wick through the EMA still counts as
             * reaching it, which means a rebound can trigger from below the
             * line. Requiring the entry itself to be above the EMA keeps a long
             * from being opened while price is still under it.
             */
            state.note = "rebounded but still under the EMA";
          } else if (input.entriesOpen && canTrade(state, params)) {
            state.phaseA = "spent";
            return {
              setup: "A",
              symbol: plan.symbol,
              spot: ltp,
              ema,
              level: resistance,
              basis: null,
              retracement: {
                extreme: low,
                emaGapPct: (Math.abs(low - ema) / ema) * 100,
                at: state.zoneAt ?? at,
                turnPct: ((ltp - low) / low) * 100,
              },
              crossedAt: state.crossedAt,
              at,
              adr: rule.record(),
            };
          }
        }
      }
    }
  }

  // --- Setup B: hold above the major support, cross another marked level ----
  const support = plan.majorSupport;
  let fired: Signal | null = null;

  if (input.setups.has("B") && support && state.phaseB === "watching") {
    const holding = ltp > support.pivotValue;

    for (const level of crossCandidates(plan)) {
      const wasBelow = state.below.get(level.pivot) ?? plan.close < level.pivotValue;

      if (
        !fired &&
        holding &&
        wasBelow &&
        ltp > level.pivotValue &&
        ema != null &&
        ltp > ema &&
        input.entriesOpen &&
        canTrade(state, params)
      ) {
        fired = {
          setup: "B",
          symbol: plan.symbol,
          spot: ltp,
          ema,
          level,
          basis: support,
          retracement: null,
          crossedAt: at,
          at,
          adr: rule.record(),
        };
      }

      state.below.set(level.pivot, ltp < level.pivotValue);
    }

    if (fired) state.phaseB = "spent";
    else if (!holding) state.note = state.note ?? "below major support";
  }

  // Keep the ladder's own memory current even when setup B is spent, so a later
  // strategy reading this state is not looking at a snapshot frozen at entry.
  if (!fired && state.phaseB !== "watching") {
    for (const level of plan.marked) state.below.set(level.pivot, ltp < level.pivotValue);
  }

  /* --- Setup C: break the major support, rally to the EMA, roll over --------
   *
   * The mirror image of setup A, and deliberately written as one rather than
   * folded into it with sign flips. Every comparison reverses — a break is
   * downward, the pullback is a rally, the confirmation is a drop, and the
   * invalidation is a close back *above* the EMA — and the version of this with
   * a `direction` multiplier scattered through it is the version where one
   * missed flip silently shorts a stock that is going up.
   */
  const shortBasis = plan.majorSupport;
  if (!fired && input.setups.has("C") && shortBasis && state.phaseC !== "spent") {
    const level = shortBasis.pivotValue;

    if (state.phaseC === "idle" && ltp > level) {
      state.phaseC = "above";
    } else if (state.phaseC === "above" && ltp < level && !wickOnLevelC(input, level)) {
      state.phaseC = "broken";
      state.brokeAt = at;
      state.lowSinceBreak = ltp;
      if (params.uEntry) {
        state.uWentAbove = false;
        state.uHigh = null;
        state.zoneHigh = null;
        state.zoneHighAt = null;
        state.uBelowEma = ema != null && ltp < ema;
      }
    } else if ((state.phaseC === "broken" || state.phaseC === "retraced") && params.uEntry) {
      // Short v9: ATR600U, the mirror of the long's. No kill.
      state.lowSinceBreak = Math.min(state.lowSinceBreak, ltp);
      const signal = stepCU(input, shortBasis, rule);
      if (signal) return signal;
    } else if (state.phaseC === "broken" || state.phaseC === "retraced") {
      state.lowSinceBreak = Math.min(state.lowSinceBreak, ltp);

      // A bar closing back above the EMA is the breakdown failing.
      const reclaimed =
        rule.ready &&
        ema != null &&
        input.lastBarClose != null &&
        rule.closedAboveZone(input.lastBarClose, ema);

      if (reclaimed) {
        state.phaseC = ltp > level ? "above" : "idle";
        state.brokeAt = null;
        state.lowSinceBreak = 0;
        state.zoneHigh = null;
        state.zoneHighAt = null;
      } else if (ema == null) {
        state.note = "EMA warming";
      } else if (!rule.ready) {
        state.note = "no ADR history";
      } else {
        if (state.phaseC === "broken") {
          if (!rule.near(ltp, ema)) {
            state.note = "waiting for retrace";
          } else if (!rallied(state, ltp, rule)) {
            state.note = "EMA came down, no rally";
          } else {
            state.phaseC = "retraced";
            state.zoneHigh = ltp;
            state.zoneHighAt = at;
          }
        }

        if (state.phaseC === "retraced" && state.zoneHigh != null) {
          if (ltp > state.zoneHigh) state.zoneHigh = ltp;

          const high = state.zoneHigh;
          const trigger = rule.triggerDown(high);

          if (ltp > trigger) {
            state.note = `retraced to ${high.toFixed(2)}, needs ${showTrigger(trigger, "down")}`;
          } else if (ltp >= ema) {
            state.note = "rolled over but still above the EMA";
          } else if (input.entriesOpen && canTrade(state, params)) {
            state.phaseC = "spent";
            return {
              setup: "C",
              symbol: plan.symbol,
              spot: ltp,
              ema,
              level: shortBasis,
              basis: null,
              retracement: {
                extreme: high,
                emaGapPct: (Math.abs(high - ema) / ema) * 100,
                at: state.zoneHighAt ?? at,
                turnPct: ((high - ltp) / high) * 100,
              },
              crossedAt: state.brokeAt,
              at,
              adr: rule.record(),
            };
          }
        }
      }
    }
  }

  return fired;
}

/*
 * ATR600U - setups A and C from long v13 / short v9 (Gaurav, 2026-12-09 / 10). Mirrors the
 * backtest's signals._a_u / _c_u line for line. Fed one 1-minute close at a time (signalOn
 * "minute-close"), from the minute after the break:
 *
 *   way 1  price has closed back past the level L: the pullback must also have reached the 21 EMA
 *          - a close within `uZonePct` (0.15%) of it, or through it, in either order - then the
 *          first 1-minute close past L again is the entry;
 *   way 2  price never closed back past L: the entry is the first 1-minute close at the 21 EMA
 *          (at or under it for A, at or over it for C) - once a close since the break, the break
 *          minute's included, has been on the far side of it (`uPullbackFirst`). That keeps a
 *          stock that opens over the level but under yesterday's EMA from being bought at 09:16.
 *
 * No kill, no pullback-size check, no ADR: only an entry or the 13:00 cutoff ends it. A worked
 * example, A on a level of 1,000: break at 1,004 (EMA 998) -> close 999 (back under, and within
 * 0.15% of the EMA) -> close 1,001 = entry, way 1. Or: break at 1,004 (EMA 998), never under 1,000,
 * EMA rises to 1,002, close 1,001.80 = entry, way 2 (1,004 was the close above the EMA).
 */

/*
 * The wick rule (`uWickClear`, long v14 / short v10 - Gaurav, 2026-12-10): a candle that closes past
 * the level while its wick still touches it is not a break. For A the break and way 1's re-break need
 * the 1-minute candle's low above L as well as its close; for C, its high below L. Touching counts as
 * touching: a low exactly on L is not clear of it. Way 2 (the close at the EMA) does not read it.
 * Example, A on R2 = 1,140.46: a candle closing 1,140.60 with a low of 1,139.90 waits; the next one,
 * low 1,140.80 and close 1,141.50, is the entry.
 */

/** A: does this candle's low reach the level (so it is not wholly above it)? */
function wickOnLevelA(input: EvaluateInput, level: number): boolean {
  if (!input.params.uWickClear) return false;
  const low = input.low ?? input.ltp;
  return low <= level;
}

/** C: does this candle's high reach the level (so it is not wholly below it)? */
function wickOnLevelC(input: EvaluateInput, level: number): boolean {
  if (!input.params.uWickClear) return false;
  const high = input.high ?? input.ltp;
  return high >= level;
}

/** Has the pullback come down to within `pct`% of the 21 EMA, or through it? EMA 1,000 at 0.15%: 1,001.50 or lower. */
function uZoneLong(ltp: number, ema: number, pct: number): boolean {
  return ltp <= ema * (1 + pct / 100);
}

/** The short's mirror: 998.50 or higher on an EMA of 1,000. */
function uZoneShort(ltp: number, ema: number, pct: number): boolean {
  return ltp >= ema * (1 - pct / 100);
}

function stepAU(input: EvaluateInput, resistance: ConfirmedLevel, rule: Ruler): Signal | null {
  const { plan, state, params, ltp, ema, at } = input;
  const level = resistance.pivotValue;
  if (ltp < level) state.uWentBelow = true;
  state.uLow = state.uLow == null ? ltp : Math.min(state.uLow, ltp);
  if (ema == null) {
    state.note = "EMA warming";
    return null;
  }
  if (ltp > ema) state.uAboveEma = true;
  const pct = params.uZonePct ?? 0.15;
  if (state.phaseA === "crossed" && uZoneLong(ltp, ema, pct)) {
    state.phaseA = "retraced";
    state.zoneAt = at;
  }

  let path: "re-break" | "ema-close";
  if (state.uWentBelow) {
    if (state.phaseA !== "retraced") {
      state.note = `back under the level, waiting for a close within ${pct}% of the EMA`;
      return null;
    }
    if (ltp <= level) {
      state.note = `retraced, waiting for a 1-min close above ${level.toFixed(2)}`;
      return null;
    }
    if (wickOnLevelA(input, level)) {
      state.note = `closed above ${level.toFixed(2)} but the candle's low touched it - waiting for a whole candle above`;
      return null;
    }
    path = "re-break";
  } else {
    if (ltp > ema) {
      state.note = "above the level, waiting for a 1-min close at or below the 21 EMA";
      return null;
    }
    if (params.uPullbackFirst && !state.uAboveEma) {
      state.note = "at or under the 21 EMA but no close above it since the break yet";
      return null;
    }
    path = "ema-close";
  }

  if (!(input.entriesOpen && canTrade(state, params))) return null;
  state.phaseA = "spent";
  const low = state.uLow;
  return {
    setup: "A",
    symbol: plan.symbol,
    spot: ltp,
    ema,
    level: resistance,
    basis: null,
    retracement: {
      extreme: low,
      emaGapPct: (Math.abs(low - ema) / ema) * 100,
      at: state.zoneAt ?? at,
      turnPct: ((ltp - low) / low) * 100,
    },
    crossedAt: state.crossedAt,
    at,
    adr: rule.record(),
    path,
  };
}

function stepCU(input: EvaluateInput, support: ConfirmedLevel, rule: Ruler): Signal | null {
  const { plan, state, params, ltp, ema, at } = input;
  const level = support.pivotValue;
  if (ltp > level) state.uWentAbove = true;
  state.uHigh = state.uHigh == null ? ltp : Math.max(state.uHigh, ltp);
  if (ema == null) {
    state.note = "EMA warming";
    return null;
  }
  if (ltp < ema) state.uBelowEma = true;
  const pct = params.uZonePct ?? 0.15;
  if (state.phaseC === "broken" && uZoneShort(ltp, ema, pct)) {
    state.phaseC = "retraced";
    state.zoneHighAt = at;
  }

  let path: "re-break" | "ema-close";
  if (state.uWentAbove) {
    if (state.phaseC !== "retraced") {
      state.note = `back above the level, waiting for a close within ${pct}% of the EMA`;
      return null;
    }
    if (ltp >= level) {
      state.note = `rallied, waiting for a 1-min close below ${level.toFixed(2)}`;
      return null;
    }
    if (wickOnLevelC(input, level)) {
      state.note = `closed below ${level.toFixed(2)} but the candle's high touched it - waiting for a whole candle below`;
      return null;
    }
    path = "re-break";
  } else {
    if (ltp < ema) {
      state.note = "below the level, waiting for a 1-min close at or above the 21 EMA";
      return null;
    }
    if (params.uPullbackFirst && !state.uBelowEma) {
      state.note = "at or over the 21 EMA but no close below it since the break yet";
      return null;
    }
    path = "ema-close";
  }

  if (!(input.entriesOpen && canTrade(state, params))) return null;
  state.phaseC = "spent";
  const high = state.uHigh;
  return {
    setup: "C",
    symbol: plan.symbol,
    spot: ltp,
    ema,
    level: support,
    basis: null,
    retracement: {
      extreme: high,
      emaGapPct: (Math.abs(high - ema) / ema) * 100,
      at: state.zoneHighAt ?? at,
      turnPct: ((high - ltp) / high) * 100,
    },
    crossedAt: state.brokeAt,
    at,
    adr: rule.record(),
    path,
  };
}

/**
 * Renders a trigger price so the number shown would actually fire.
 *
 * Rounding to the nearest paise is wrong here in one direction: a long needing
 * 1206.909 displayed as "1206.91" is fine, but a short needing 1193.109 shown as
 * "1193.11" names a price a paise *above* the threshold, which would not
 * trigger. Round away from the level in each case instead.
 */
function showTrigger(price: number, towards: "up" | "down"): string {
  const rounded =
    towards === "up" ? Math.ceil(price * 100) / 100 : Math.floor(price * 100) / 100;
  return rounded.toFixed(2);
}

/**
 * The short's mirror of `retraced`: did price actually rally back up to the EMA,
 * as opposed to the EMA falling to meet a price that never moved?
 */
function rallied(state: SymbolState, ltp: number, rule: Ruler): boolean {
  return rule.rallied(state.lowSinceBreak, ltp);
}

/**
 * Did price actually come back down to the EMA, as opposed to the EMA rising to
 * meet a price that never moved? Measured against the high since the break, and
 * held to the same size as the entry rebound — a pullback smaller than the move
 * that would confirm it is not a pullback worth arming on.
 */
function retraced(state: SymbolState, ltp: number, rule: Ruler): boolean {
  return rule.pulledBack(state.highSinceCross, ltp);
}

function canTrade(state: SymbolState, params: StrategyParams): boolean {
  return state.tradesToday < params.maxTradesPerSymbolPerDay;
}
