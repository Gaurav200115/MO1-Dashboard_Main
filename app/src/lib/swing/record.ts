import type { Candle } from "@/lib/kite/history";
import { istDate, istMinutes, MARKET_CLOSE_MIN } from "@/lib/strategy/ist";
import { BREAK_MOVE } from "./setup";
import { SWING_RULE, type SwingPick, type SwingSeen, type SwingStock } from "./types";

/**
 * The record of what became of the stocks on the list (2026-12-30). Pure.
 *
 * A record holds how a stock started; everything after that is read again from its 15-minute candles
 * on every pass, so a missed pass or a restart loses nothing. The exits are those of
 * scripts/backtest/backtest/mtf_swing.py, on 15-minute instead of 1-minute candles: the low is
 * tested against the stop before the high can raise it, and a raised stop counts from the next candle.
 */

const CANDLE_MS = SWING_RULE.candleMinutes * 60_000;
/** Further than this from the stored start price, the candles have been adjusted for a split since. */
const RESCALED = 0.05;

/**
 * When and at what price a stock's next record starts, or null when it gets none now.
 *
 * One record a cross: a stock on record starts again only once that record is sold and its EMAs have
 * crossed anew. A stock marked "No trade" that is still listed when its sector turns up starts a
 * second record then, because only then could a trade have been planned.
 */
export function nextStart(
  seen: SwingSeen,
  stock: SwingStock | null,
  noTrade: boolean,
  picks: SwingPick[],
  asOf: number
): { at: number; price: number } | null {
  const mine = picks.filter((p) => p.symbol === seen.symbol).sort((a, b) => a.startedAt - b.startedAt);
  const same = mine.filter((p) => noTrade || !p.noTrade).pop();
  if (same && !(same.sold && stock && stock.crossedAt > same.startedAt)) return null;

  const latest = mine.pop();
  const free = Math.max(latest ? latest.startedAt + 1 : 0, same?.sold?.at ?? 0, stock?.crossedAt ?? 0);
  if (seen.firstSeenAt >= free) return { at: seen.firstSeenAt, price: seen.firstClose };
  return stock ? { at: asOf, price: stock.close } : null;
}

export type PickStart = Omit<SwingPick, "id" | "stopNow" | "sold" | "last" | "high" | "low" | "days" | "done">;

export function newPick(start: PickStart): SwingPick {
  const at = { at: start.startedAt, price: start.start };
  return {
    ...start,
    id: `${start.symbol}:${start.startedAt}${start.noTrade ? ":no-trade" : ""}`,
    stopNow: start.stop.price,
    sold: null,
    last: at,
    high: at,
    low: at,
    days: [],
    done: false,
  };
}

/** The record as its candles (finished, oldest first, read up to `asOf`) make it. */
export function follow(pick: SwingPick, candles: Candle[], asOf: number): SwingPick {
  const { startedAt, start } = pick;
  const { trailStartR, trailGapR, trailStepR, holdSessions, exitMinute } = SWING_RULE;
  const base = candles.filter((c) => c.t < startedAt).pop();
  const scale = base && Math.abs(base.c / start - 1) > RESCALED ? start / base.c : 1;
  const firstDay = istDate(startedAt);
  const risk = start - pick.stop.price;

  const next = newPick(pick);
  for (const raw of candles) {
    const day = istDate(raw.t);
    if (day < firstDay) continue;
    const c = { t: raw.t, o: raw.o * scale, h: raw.h * scale, l: raw.l * scale, c: raw.c * scale };
    let row = next.days[next.days.length - 1];
    if (row?.day !== day) {
      if (next.days.length === holdSessions) {
        next.done = true;
        break;
      }
      row = { day, o: c.o, h: c.h, l: c.l, c: c.c };
      next.days.push(row);
    } else {
      row.h = Math.max(row.h, c.h);
      row.l = Math.min(row.l, c.l);
      row.c = c.c;
    }
    if (c.t < startedAt) continue;

    const end = c.t + CANDLE_MS;
    if (!next.sold) {
      if (Math.abs(c.o / next.last.price - 1) > BREAK_MOVE) {
        next.sold = { ...next.last, why: "price-jump" };
      } else if (next.days.length === holdSessions && istMinutes(c.t) >= exitMinute) {
        next.sold = { ...next.last, why: "time" };
      } else if (c.l <= next.stopNow) {
        next.sold = { at: end, price: Math.min(c.o, next.stopNow), why: next.stopNow > start ? "raised-stop" : "stop" };
      } else {
        const gained = (c.h - start) / risk + 1e-9;
        if (gained >= trailStartR) {
          const reached = trailStartR + Math.floor((gained - trailStartR) / trailStepR) * trailStepR;
          next.stopNow = Math.max(next.stopNow, start + (reached - trailGapR) * risk);
        }
      }
    }
    if (c.h > next.high.price) next.high = { at: end, price: c.h };
    if (c.l < next.low.price) next.low = { at: end, price: c.l };
    next.last = { at: end, price: c.c };
  }

  // The 10th session is over once a pass has read past its close.
  const tenth = next.days[holdSessions - 1]?.day;
  if (tenth && (istDate(asOf) > tenth || istMinutes(asOf) > MARKET_CLOSE_MIN)) next.done = true;
  if (next.done && !next.sold) next.sold = { ...next.last, why: "time" };
  return next;
}
