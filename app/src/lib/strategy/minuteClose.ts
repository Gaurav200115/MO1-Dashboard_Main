/**
 * Ticks into closed 1-minute candles, one stock at a time (long v12 / short v8, 2026-12-06).
 *
 * The backtest decides on each 1-minute bar's close; up to v11 / v7 the desk decided on every tick,
 * and with the same levels the two agreed on only one trade in three (audit of 6 Dec). From v12 / v8
 * the desk hands each tick here instead, and a stock's signal is decided once its minute has ended,
 * on the minute's last price - the price the backtest calls that minute's close.
 *
 * A minute is closed by the first tick of a later minute or, for a stock that has stopped ticking,
 * by `sweep` (the engine calls it every second). A stock with no tick in a minute has no candle for
 * that minute - as the archive has no bar for it. A tick older than the open candle is ignored.
 */
export type MinuteCloseHandler = (symbol: string, close: number, minuteStart: number) => void;

const MINUTE = 60_000;

export function minuteStart(at: number): number {
  return Math.floor(at / MINUTE) * MINUTE;
}

export class MinuteCloser {
  private readonly open = new Map<string, { start: number; ltp: number }>();

  constructor(private readonly onClose: MinuteCloseHandler) {}

  /** One tick. Closes the stock's previous minute first if this tick starts a new one. */
  tick(symbol: string, ltp: number, at: number): void {
    const start = minuteStart(at);
    const candle = this.open.get(symbol);
    if (candle && start < candle.start) return;
    if (candle && start > candle.start) this.onClose(symbol, candle.ltp, candle.start);
    this.open.set(symbol, { start, ltp });
  }

  /** Closes every candle whose minute ended before `now`. */
  sweep(now: number): void {
    const start = minuteStart(now);
    for (const [symbol, candle] of [...this.open]) {
      if (candle.start >= start) continue;
      this.open.delete(symbol);
      this.onClose(symbol, candle.ltp, candle.start);
    }
  }

  clear(): void {
    this.open.clear();
  }

  get size(): number {
    return this.open.size;
  }
}
