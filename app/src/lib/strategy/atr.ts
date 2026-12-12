import type { Candle } from "@/lib/kite/history";

/**
 * Wilder's ATR over closed candles, oldest first - true range with the previous
 * close, seeded with the plain mean of the first `period`. The same definition
 * as the backtest (backtest/atr_stop.py). Null with fewer than `period` bars.
 *
 * A and C (long v13+ / short v9+) set their stop from the stock's 5-min ATR(14)
 * at the signal (engine.ts). Moved here from the retired ATR600 paper shadow
 * (2026-12-12), which was the only other reader.
 */
export function atrOf(candles: Candle[], period = 14): number | null {
  let value: number | null = null;
  let prevClose: number | null = null;
  const first: number[] = [];
  for (const bar of candles) {
    const tr =
      prevClose == null
        ? bar.h - bar.l
        : Math.max(bar.h - bar.l, Math.abs(bar.h - prevClose), Math.abs(bar.l - prevClose));
    prevClose = bar.c;
    if (value == null) {
      first.push(tr);
      if (first.length === period) value = first.reduce((a, b) => a + b, 0) / period;
    } else {
      value = (value * (period - 1) + tr) / period;
    }
  }
  return value;
}
