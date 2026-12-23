import { loadOptionUniverse, type OptionContract } from "@/lib/eod/chain";
import { kiteClient } from "@/lib/kite/client";
import { quoteGate } from "@/lib/kite/gate";
import { readSession } from "@/lib/kite/session";
import { kotakOptionUniverse, kotakPremiums } from "../kotak/market";
import { onKotakData } from "../marketData";
import { tradeExpiry } from "./expiryRoll";
import { istDate } from "./ist";
import type { OptionType, TradeInstrument } from "./types";

/**
 * Resolving the contract a signal actually buys, and pricing it.
 *
 * The overnight scan already reads the option chain, but it reads open interest
 * off yesterday's close. A trade needs two different things from the chain: the
 * strike nearest *live* spot at the moment of the signal, and the premium being
 * quoted for it right now.
 */

/** Kite caps /quote at 500 instruments. Open positions never approach this. */
const QUOTE_BATCH = 400;

interface UniverseCache {
  asOf: string;
  loadedAt: number;
  byUnderlying: Map<string, OptionContract[]>;
}

const globalRef = globalThis as typeof globalThis & {
  __strategyOptionUniverse?: UniverseCache | null;
  __strategyUniverseInFlight?: Promise<UniverseCache> | null;
  __strategyContractIndex?: { loadedAt: number; bySymbol: Map<string, OptionContract & { underlying: string }> } | null;
  __strategyPremiumListeners?: Set<PremiumListener>;
};

/**
 * The NFO dump, cached for the trading day.
 *
 * Kite regenerates instrument tokens daily, so the cache is keyed on the IST
 * date rather than a bare TTL — an overnight process that never restarts must
 * not keep yesterday's contracts. Single-flighted because the engine can resolve
 * several signals in the same second and the dump is a multi-megabyte CSV.
 */
async function universe(): Promise<UniverseCache> {
  const today = istDate();
  const cached = globalRef.__strategyOptionUniverse;
  // Keyed on the date alone (2026-12-12). A 6-hour TTL used to drop a 09:00 load at 15:00 and put
  // the multi-MB download back in front of a late signal; a new login still resets it.
  if (cached && cached.asOf === today) return cached;
  if (globalRef.__strategyUniverseInFlight) return globalRef.__strategyUniverseInFlight;

  const load = (async (): Promise<UniverseCache> => {
    // MARKET_DATA=kotak: Kotak's own contract list, so the symbol and token traded are Kotak's.
    const byUnderlying = onKotakData() ? await kotakOptionUniverse() : await kiteOptionUniverse();
    const fresh: UniverseCache = { asOf: today, loadedAt: Date.now(), byUnderlying };
    globalRef.__strategyOptionUniverse = fresh;
    return fresh;
  })().finally(() => {
    globalRef.__strategyUniverseInFlight = null;
  });

  globalRef.__strategyUniverseInFlight = load;
  return load;
}

async function kiteOptionUniverse(): Promise<Map<string, OptionContract[]>> {
  const session = await readSession();
  if (!session) throw new Error("No Kite session — cannot resolve option contracts");
  return loadOptionUniverse(session.accessToken);
}

/**
 * Loads today's NFO dump ahead of the first signal (2026-12-12), so no entry waits on a multi-MB
 * download. Called when the engines start - boot, and after every Kite sign-in. Never throws: a
 * failed preload only means the first signal loads it, as before.
 */
export async function preloadOptionUniverse(): Promise<void> {
  try {
    const started = Date.now();
    const { byUnderlying } = await universe();
    console.log(`[strategy] option contracts ready - ${byUnderlying.size} underlyings in ${Date.now() - started} ms`);
  } catch (err) {
    console.warn(`[strategy] option contracts not preloaded: ${err instanceof Error ? err.message : String(err)}`);
  }
}

/** Discard the cache — used when a fresh login invalidates the old token. */
export function resetOptionUniverse(): void {
  globalRef.__strategyOptionUniverse = null;
}

/**
 * Nearest expiry on or after the trading day.
 *
 * On or after, not strictly after: on expiry day the series is still the live
 * one, and rolling to the next month early would price the trade off contracts
 * nobody is trading yet. It differs from the EOD scan's rule, which excludes the
 * session it was computed from because that series had already settled.
 */
function nearestExpiry(contracts: OptionContract[], onOrAfter: string): string | null {
  let nearest: string | null = null;
  for (const contract of contracts) {
    if (contract.expiry < onOrAfter) continue;
    if (!nearest || contract.expiry < nearest) nearest = contract.expiry;
  }
  return nearest;
}

export class NoContractError extends Error {
  constructor(symbol: string, detail: string) {
    super(`${symbol}: ${detail}`);
    this.name = "NoContractError";
  }
}

/**
 * The at-the-money contract on one side, chosen against live spot.
 *
 * `preferExpiry` lets the caller pin the series the overnight scan measured open
 * interest on, so the level analysis and the contract traded describe the same
 * book. It is a preference rather than a requirement: if that expiry has since
 * settled, the nearest live one is used instead.
 */
export async function resolveAtm(
  symbol: string,
  spot: number,
  type: OptionType,
  preferExpiry?: string
): Promise<TradeInstrument> {
  if (!Number.isFinite(spot) || spot <= 0) {
    throw new NoContractError(symbol, `spot price is not usable (${spot})`);
  }

  const { byUnderlying } = await universe();
  const contracts = byUnderlying.get(symbol);
  if (!contracts || contracts.length === 0) {
    throw new NoContractError(symbol, "has no listed options");
  }

  const today = istDate();
  const live = nearestExpiry(contracts, today);
  if (!live) throw new NoContractError(symbol, "has no unexpired series");

  const near = preferExpiry && preferExpiry >= today ? preferExpiry : live;
  // From E-2 to expiry day, next month's series: Zerodha refuses fresh buys of
  // current-month stock options in the last two days (physical delivery).
  // Paper and live both follow this, so they stay comparable (expiryRoll.ts).
  const expiry = tradeExpiry(symbol, today, near, contracts.map((c) => c.expiry));

  let best: OptionContract | null = null;
  for (const contract of contracts) {
    if (contract.expiry !== expiry || contract.type !== type) continue;
    if (!best || Math.abs(contract.strike - spot) < Math.abs(best.strike - spot)) {
      best = contract;
    }
  }

  if (!best) throw new NoContractError(symbol, `has no ${type} on ${expiry}`);
  if (best.lotSize <= 0) {
    // Without the multiplier the rupee risk cannot be converted to a premium
    // stop, and a trade with no stop is worse than no trade.
    throw new NoContractError(symbol, `lot size missing for ${best.tradingsymbol}`);
  }

  return {
    tradingsymbol: best.tradingsymbol,
    strike: best.strike,
    type: best.type,
    expiry: best.expiry,
    lotSize: best.lotSize,
    tickSize: best.tickSize,
    token: best.token,
  };
}

/**
 * A Kite trading symbol's contract (underlying, expiry, strike, side), from the contract list
 * already loaded today - never loads it. Null before the first load or for an unknown symbol.
 * The Kotak shadow uses it to find the same contract on Kotak (2026-12-22).
 */
export function loadedContract(tradingsymbol: string): (OptionContract & { underlying: string }) | null {
  const cached = globalRef.__strategyOptionUniverse;
  if (!cached || cached.asOf !== istDate()) return null;
  let index = globalRef.__strategyContractIndex;
  if (!index || index.loadedAt !== cached.loadedAt) {
    const bySymbol = new Map<string, OptionContract & { underlying: string }>();
    for (const [underlying, contracts] of cached.byUnderlying) {
      for (const contract of contracts) bySymbol.set(contract.tradingsymbol, { ...contract, underlying });
    }
    index = { loadedAt: cached.loadedAt, bySymbol };
    globalRef.__strategyContractIndex = index;
  }
  return index.bySymbol.get(tradingsymbol) ?? null;
}

type PremiumListener = (quotes: Map<string, PremiumQuote>) => void;

function premiumListeners(): Set<PremiumListener> {
  return (globalRef.__strategyPremiumListeners ??= new Set());
}

/**
 * Sees every premium read the desk makes, after it is made (2026-12-22: the Kotak shadow
 * compares each one with Kotak's websocket price for the same contract). A listener must be
 * quick; it cannot change or delay what the desk gets, and one that throws is ignored.
 */
export function onPremiums(listener: PremiumListener): () => void {
  premiumListeners().add(listener);
  return () => premiumListeners().delete(listener);
}

export function quoteKey(instrument: Pick<TradeInstrument, "tradingsymbol">): string {
  return `NFO:${instrument.tradingsymbol}`;
}

export interface PremiumQuote {
  key: string;
  last: number;
  /** Best bid and ask from the depth book. Null when the book came back empty. */
  bid: number | null;
  ask: number | null;
  /** Contracts outstanding on this strike. */
  oi: number | null;
  /** Units traded today. Zero means nobody has touched this contract. */
  volume: number | null;
  /**
   * When this contract last actually traded.
   *
   * Load-bearing for the entry gate: `last` on a contract that has not printed
   * for an hour is a stale number, and comparing a live ask against it would
   * reject good books and accept bad ones. Null when Kite sends no timestamp.
   */
  lastTradeAt: number | null;
  at: number;
}

/**
 * Live premiums for a set of contracts, in one batched call per 400.
 *
 * Goes through the shared 1 req/sec quote gate at foreground priority: an open
 * position waiting on its stop is the most time-critical read the desk makes,
 * and it must not queue behind an EOD scan's background batches. `urgent` is the entry's own
 * quote: it goes ahead of the open positions' re-quotes as well (gate.ts).
 */
export async function fetchPremiums(
  keys: string[],
  opts?: { urgent?: boolean }
): Promise<Map<string, PremiumQuote>> {
  if (keys.length === 0) return new Map<string, PremiumQuote>();
  // MARKET_DATA=kotak: from the option book on Kotak's websocket (lib/kotak/market.ts).
  // `urgent` is the entry's read: on Kotak it is never filled from REST (no last-trade time there).
  const out = onKotakData() ? await kotakPremiums(keys, { entry: opts?.urgent }) : await kitePremiums(keys, opts);

  for (const listener of premiumListeners()) {
    try {
      listener(out);
    } catch {
      // an observer; never the desk's problem
    }
  }
  return out;
}

async function kitePremiums(keys: string[], opts?: { urgent?: boolean }): Promise<Map<string, PremiumQuote>> {
  const out = new Map<string, PremiumQuote>();
  const session = await readSession();
  if (!session) throw new Error("No Kite session — cannot price options");

  const kc = kiteClient(session.accessToken);

  const unique = [...new Set(keys)];

  for (let start = 0; start < unique.length; start += QUOTE_BATCH) {
    const batch = unique.slice(start, start + QUOTE_BATCH);
    const quotes = await quoteGate.run(() => kc.getQuote(batch), { urgent: opts?.urgent });
    const at = Date.now();

    for (const [key, quote] of Object.entries(quotes)) {
      const last = typeof quote.last_price === "number" ? quote.last_price : NaN;
      if (!Number.isFinite(last)) continue;
      const traded = quote.last_trade_time ? new Date(quote.last_trade_time).getTime() : NaN;
      out.set(key, {
        key,
        last,
        bid: topOf(quote.depth?.buy),
        ask: topOf(quote.depth?.sell),
        oi: typeof quote.oi === "number" ? quote.oi : null,
        volume: typeof quote.volume === "number" ? quote.volume : null,
        lastTradeAt: Number.isFinite(traded) ? traded : null,
        at,
      });
    }
  }

  return out;
}

function topOf(side: { price: number }[] | undefined): number | null {
  const price = side?.[0]?.price;
  return typeof price === "number" && price > 0 ? price : null;
}

/**
 * The price a paper fill is booked at.
 *
 * Crossing the spread rather than assuming a fill at the last traded price.
 * Stock option books are wide — a 2% spread on an ATM premium is ordinary — and
 * a blotter that buys and sells at the mid quietly manufactures a return the
 * strategy never earned. Falls back to the last price only when the book is
 * empty, which is where the optimism is genuinely unavoidable.
 */
export function fillPrice(quote: PremiumQuote, action: "buy" | "sell"): number {
  if (action === "buy") return quote.ask ?? quote.last;
  return quote.bid ?? quote.last;
}
