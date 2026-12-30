import { fibPivots, type PivotSet } from "@/lib/eod/pivots";
import type { Candle } from "@/lib/kite/history";
import { Ema } from "@/lib/strategy/ema";
import { istDate } from "@/lib/strategy/ist";
import { SWING_RULE } from "./types";

/**
 * The two points of the setup, read off one stock's 15-minute closes. Pure.
 *
 * The same rule as find_signals in scripts/backtest/backtest/mtf_swing.py: closes only (wicks are
 * ignored), each close measured against its own week's Fibonacci pivots.
 */

/** A jump between two closes no trading explains (a split Kite has not adjusted yet): start again. */
export const BREAK_MOVE = 0.4;

export type PivotsFor = (day: string) => PivotSet | null;

/** The Monday of a date's week. */
function weekOf(day: string): string {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
  return d.toISOString().slice(0, 10);
}

/** A day's weekly pivots: from the last week the stock traded before that day's week. */
export function weeklyPivots(daily: Candle[]): PivotsFor {
  const weeks = new Map<string, { h: number; l: number; c: number }>();
  for (const candle of daily) {
    const key = weekOf(istDate(candle.t));
    const week = weeks.get(key);
    if (!week) weeks.set(key, { h: candle.h, l: candle.l, c: candle.c });
    else {
      week.h = Math.max(week.h, candle.h);
      week.l = Math.min(week.l, candle.l);
      week.c = candle.c;
    }
  }
  const keys = [...weeks.keys()].sort();
  const cache = new Map<string, PivotSet | null>();
  return (day) => {
    const week = weekOf(day);
    let pivots = cache.get(week);
    if (pivots === undefined) {
      const before = keys.filter((key) => key < week).pop();
      const hlc = before ? weeks.get(before) : undefined;
      pivots = hlc ? fibPivots(hlc.h, hlc.l, hlc.c) : null;
      cache.set(week, pivots);
    }
    return pivots;
  };
}

export interface Cross {
  /** Index of the candle whose close crossed. */
  index: number;
  session: number;
  /** The closes had been inside the range long enough when it crossed. */
  inRange: boolean;
  /** Where the volume profile starts: the range's start, at most 10 sessions back. */
  profileFrom: number;
}

export interface Setup {
  /** Sessions in the candles, oldest first, and each one's first candle. */
  sessions: string[];
  firstOf: number[];
  /** Every 55-over-144 cross, oldest first. */
  crosses: Cross[];
  /** Inside the range now, for at least the shortest time. */
  inRange: boolean;
  rangeFrom: number;
  rangeSessions: number;
  /** The cross that puts the stock on the list, or null. */
  fresh: Cross | null;
}

/** `candles` must be finished 15-minute candles, oldest first. */
export function readSetup(candles: Candle[], pivotsFor: PivotsFor): Setup {
  const need = SWING_RULE.rangeSessionsMin;
  const most = SWING_RULE.rangeSessionsMax;
  let fast = new Ema(SWING_RULE.emaFast);
  let slow = new Ema(SWING_RULE.emaSlow);
  const sessions: string[] = [];
  const firstOf: number[] = [];
  const crosses: Cross[] = [];
  let pivots: PivotSet | null = null;
  let lastOutside = -1;
  let before: number | null = null;
  let over: boolean | null = null;

  candles.forEach((candle, i) => {
    const day = istDate(candle.t);
    if (sessions[sessions.length - 1] !== day) {
      sessions.push(day);
      firstOf.push(i);
      pivots = pivotsFor(day);
    }
    const close = candle.c;
    if (before != null && Math.abs(close / before - 1) > BREAK_MOVE) {
      fast = new Ema(SWING_RULE.emaFast);
      slow = new Ema(SWING_RULE.emaSlow);
      over = null;
      lastOutside = i - 1;
    }
    before = close;
    const f = fast.push(close);
    const s = slow.push(close);
    if (!pivots || close < pivots.s1 || close > pivots.r2) lastOutside = i;

    const was = over;
    over = f != null && s != null ? f > s : null;
    if (over === true && was === false) {
      const n = sessions.length;
      crosses.push({
        index: i,
        session: n - 1,
        inRange: n >= need && lastOutside < firstOf[n - need],
        profileFrom: Math.max(lastOutside + 1, firstOf[n - Math.min(most, n)]),
      });
    }
  });

  const n = sessions.length;
  const rangeFrom = lastOutside + 1;
  const last = crosses[crosses.length - 1];
  const fresh =
    last && over === true && last.inRange && lastOutside < last.index && n - 1 - last.session <= SWING_RULE.crossSessionsBack
      ? last
      : null;
  return {
    sessions,
    firstOf,
    crosses,
    inRange: n >= need && lastOutside < firstOf[n - need],
    rangeFrom,
    rangeSessions: firstOf.filter((first, k) => (firstOf[k + 1] ?? candles.length) > rangeFrom).length,
    fresh,
  };
}

/**
 * The middle of the price row that traded the most. The bars' low to high is cut into equal rows
 * and each bar's volume is shared over the rows it touched; of two equal rows, the one nearer `near`.
 */
export function mostTradedPrice(bars: Pick<Candle, "l" | "h" | "v">[], near: number): number | null {
  const traded = bars.filter((bar) => bar.v > 0);
  if (traded.length === 0) return null;
  let low = Infinity;
  let high = -Infinity;
  for (const bar of traded) {
    low = Math.min(low, bar.l);
    high = Math.max(high, bar.h);
  }
  if (high - low < 1e-9) return low;

  const rows = SWING_RULE.profileRows;
  const step = (high - low) / rows;
  const volume = new Array<number>(rows).fill(0);
  for (const bar of traded) {
    const first = Math.min(rows - 1, Math.floor((bar.l - low) / step));
    const last = Math.min(rows - 1, Math.floor((bar.h - low) / step));
    if (first === last || bar.h - bar.l < 1e-12) {
      volume[first] += bar.v;
      continue;
    }
    for (let r = first; r <= last; r += 1) {
      const shared = Math.min(bar.h, low + (r + 1) * step) - Math.max(bar.l, low + r * step);
      volume[r] += (bar.v * Math.max(0, shared)) / (bar.h - bar.l);
    }
  }
  const most = Math.max(...volume);
  let best: number | null = null;
  volume.forEach((v, r) => {
    if (v < most * (1 - 1e-9)) return;
    const middle = low + (r + 0.5) * step;
    if (best == null || Math.abs(middle - near) < Math.abs(best - near)) best = middle;
  });
  return best;
}

/** The second pivot strictly under a price: from P that is S2, from between P and R1 it is S1. */
export function stopUnder(pivots: PivotSet | null, price: number): { name: string; price: number } | null {
  if (!pivots) return null;
  const below = Object.entries(pivots)
    .filter(([, value]) => value < price - 1e-9)
    .sort((a, b) => b[1] - a[1]);
  const stop = below[SWING_RULE.stopPivotsBelow - 1];
  return stop ? { name: stop[0].toUpperCase(), price: stop[1] } : null;
}

/** Percent from the close 21 sessions back to the last close, or null while the history is short. */
export function monthReturn(candles: Candle[], setup: Setup): number | null {
  const back = setup.firstOf.length - 21;
  if (back < 1) return null;
  const then = candles[setup.firstOf[back] - 1].c;
  return (candles[candles.length - 1].c / then - 1) * 100;
}
