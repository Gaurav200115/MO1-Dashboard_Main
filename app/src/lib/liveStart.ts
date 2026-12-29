/**
 * Whether the live desk is starting its day: the morning scan, the sector chain and the strategies'
 * warm-up (lib/startup.ts). They share the broker's history limit with everything else, so work that
 * can wait - the Swing scan - asks here first and keeps out of the way.
 */

/** After startup returns the strategies are still reading candles for their averages. */
const WARM_UP_MS = 3 * 60_000;

const ref = globalThis as typeof globalThis & { __liveStart?: { running: number; endedAt: number } };

function state() {
  return (ref.__liveStart ??= { running: 0, endedAt: 0 });
}

export function liveStartBegan(): void {
  state().running += 1;
}

export function liveStartEnded(now = Date.now()): void {
  const s = state();
  s.running = Math.max(0, s.running - 1);
  s.endedAt = now;
}

export function liveStartBusy(now = Date.now()): boolean {
  const s = state();
  return s.running > 0 || now - s.endedAt < WARM_UP_MS;
}
