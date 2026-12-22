/**
 * Where the desk's market data comes from: MARKET_DATA=kite (the default) or MARKET_DATA=kotak
 * (Kotak Neo move, Stage 2, 2026-12-22).
 *
 * One switch for all of it - the live feed, the option contract list, option premiums, candle
 * history, the nightly OI scan, and what starts the day:
 *
 *   kite   Kite's websocket and REST, and the day starts when Kite is signed in (as before).
 *   kotak  Kotak's websocket (lib/kotak/market.ts), Kotak's contract list and history; the
 *          login is automatic, so the day starts on a clock at 08:30 IST instead of a sign-in.
 *
 * Orders are not part of it: each live desk sends to its own broker (lib/execution/desk.ts).
 * Read at every call, so a restart with the new value is all a switch takes.
 */

export type MarketDataSource = "kite" | "kotak";

export function marketData(): MarketDataSource {
  return process.env.MARKET_DATA?.trim().toLowerCase() === "kotak" ? "kotak" : "kite";
}

export function onKotakData(): boolean {
  return marketData() === "kotak";
}

/** Can the data source be read now: a Kite token today, or a Kotak login that works. */
export async function dataSessionReady(): Promise<boolean> {
  if (onKotakData()) {
    const { kotakLoginReady } = await import("./kotak/market");
    return kotakLoginReady();
  }
  const { readSession } = await import("./kite/session");
  return (await readSession()) != null;
}

/** What to tell someone when the data source has no session. */
export function noSessionDetail(): string {
  return onKotakData() ? "Kotak login unavailable - check the Kotak keys and the login alerts" : "Sign in to Kite first";
}
