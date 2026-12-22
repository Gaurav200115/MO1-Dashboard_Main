import type { FeedEvent } from "@/lib/kite/feed";
import type { Quote } from "@/lib/types";
import { tradeExpiry } from "../strategy/expiryRoll";
import type { PremiumQuote } from "../strategy/options";
import type { ScripWatcher, Unwatch } from "./feed";
import type { KotakContract, KotakMaster } from "./instruments";
import type { ScripTick } from "./sfeed";

/**
 * Option premiums from Kotak's websocket, held ready before a signal needs them (Kotak Neo
 * move, Stage 2, 2026-12-22 - his choice over REST quotes).
 *
 * Why the websocket: Kotak's REST quote has no last-trade time, and the entry gate's
 * "ask far above the last print" check (tradeable.ts) needs one. The websocket's touch line
 * carries it, with the best bid and offer, volume and OI. And a price already held is faster
 * than any request: the entry reads it instead of waiting on a round trip.
 *
 * What is held:
 *   - For every desk stock, the at-the-money call and put of the series the desk would trade
 *     (expiryRoll.ts decides it, as for Kite), plus one strike either side. As a stock moves,
 *     the window follows it: the new ATM was already an edge strike, so it already has a price.
 *     A strike is let go only once it is more than two away, so a stock sitting between two
 *     strikes does not flap subscriptions.
 *   - Any contract a caller holds (an open position) for as long as it holds it.
 * About 6 contracts a stock, ~1,200 for the desk; Kotak allows 3,000 a connection, and the window
 * stops growing at 2,800 so holds and the tick tape always have room.
 *
 * Ticks are full snapshots (no merging). After a reconnect a held price is not trusted until a
 * fresh tick for it arrives: Kotak re-sends every subscribed contract's state on subscribe.
 */

/** Strikes either side of ATM that are subscribed... */
export const WINDOW = 1;
/** ...and how far from ATM a window strike may drift before it is let go. */
export const KEEP = 2;
/** The window stops growing here; holds may go to HOLD_LIMIT. Kotak's limit is 3,000. */
export const WINDOW_LIMIT = 2_800;
export const HOLD_LIMIT = 2_950;
const RECENTRE_MS = 250;
/** A contract read through premiums() stays subscribed this long after its last read. */
export const KEEP_WARM_MS = 10 * 60_000;
const SWEEP_EVERY = 120; // recentre passes: every 30 s

/** What the book needs from the Kotak feed (KotakFeed has all of it). */
export interface BookFeed {
  onTick(listener: (quote: Quote, arrivedAt: number) => void): () => void;
  /** The stock prices already in, to centre the windows at once. */
  snapshot?(): Quote[];
  subscribe(listener: (event: FeedEvent) => void): () => void;
  watchScrip(key: string, onTick: ScripWatcher, opts?: { defer?: boolean }): Unwatch;
  flushSubscriptions(): void;
  subscribedCount(): number;
  /** The connection's status, if the feed can tell: a read does not wait for a first tick from a feed that is down. */
  state?(): { status: string };
}

export interface ContractRef {
  underlying: string;
  expiry: string;
  strike: number;
  type: "CE" | "PE";
}

export function contractId(c: ContractRef): string {
  return `${c.underlying}|${c.expiry}|${c.strike}|${c.type}`;
}

export function feedKeyOf(c: Pick<KotakContract, "token">): string {
  return `nse_fo|${c.token}`;
}

/** The rung nearest spot; the lower strike on an exact tie. `rungs` sorted by strike. */
export function nearestIndex(rungs: { strike: number }[], spot: number): number {
  let best = 0;
  for (let i = 1; i < rungs.length; i += 1) {
    if (Math.abs(rungs[i].strike - spot) < Math.abs(rungs[best].strike - spot)) best = i;
  }
  return best;
}

/** A Kotak touch-line tick as the desk's premium quote. Null without a traded price. */
export function premiumFromTick(key: string, tick: ScripTick, at: number): PremiumQuote | null {
  if (!(tick.ltp > 0)) return null;
  const bid = tick.bid[0]?.price;
  const ask = tick.ask[0]?.price;
  return {
    key,
    last: tick.ltp,
    bid: bid != null && bid > 0 ? bid : null,
    ask: ask != null && ask > 0 ? ask : null,
    oi: tick.oi,
    volume: tick.volume,
    lastTradeAt: tick.lastTradeAt,
    at,
  };
}

interface Ladder {
  expiry: string;
  CE: KotakContract[];
  PE: KotakContract[];
}

interface Sub {
  contract: KotakContract;
  stop: Unwatch;
  /** In some stock's ATM window. */
  window: boolean;
  holds: number;
}

export interface BookStats {
  stocks: number;
  subscribed: number;
  inWindow: number;
  held: number;
  /** Of those held, read through premiums() in the last 10 minutes. */
  warm: number;
  ticks: number;
  recentres: number;
  /** Subscriptions refused because the limit was reached. Should stay 0. */
  capped: number;
}

export class KotakOptionBook {
  private ladders = new Map<string, Ladder>();
  private byId = new Map<string, KotakContract>();
  private bySymbol = new Map<string, KotakContract>();
  /** Contracts read through premiums(): feed key -> last read. Each holds its subscription. */
  private warm = new Map<string, number>();
  private passes = 0;
  private subs = new Map<string, Sub>();
  /** Window strikes per "SYMBOL|CE": feed key -> rung index. */
  private windowOf = new Map<string, Map<string, number>>();
  private latest = new Map<string, { tick: ScripTick; at: number; epoch: number }>();
  private waiters = new Map<string, Set<() => void>>();
  private spot = new Map<string, number>();
  private dirty = new Set<string>();
  /** Bumped whenever the socket stops being live: older ticks are not current any more. */
  private epoch = 0;
  private unhook: (() => void)[] = [];
  private timer: NodeJS.Timeout | null = null;
  private counts = { ticks: 0, recentres: 0, capped: 0 };

  constructor(
    private readonly feed: BookFeed,
    private readonly now: () => number = () => Date.now()
  ) {}

  /** Today's contracts from Kotak's master; the ladders are the series the desk would trade. */
  load(master: KotakMaster, today: string): void {
    this.byId.clear();
    this.bySymbol.clear();
    this.ladders.clear();
    const byUnderlying = new Map<string, KotakContract[]>();
    for (const c of master.options) {
      this.byId.set(contractId(c), c);
      this.bySymbol.set(c.tradingsymbol, c);
      if (c.instType !== "OPTSTK" || !master.equities[c.underlying]) continue;
      const list = byUnderlying.get(c.underlying) ?? [];
      list.push(c);
      byUnderlying.set(c.underlying, list);
    }
    for (const [symbol, contracts] of byUnderlying) {
      const expiries = [...new Set(contracts.map((c) => c.expiry))].filter((e) => e >= today).sort();
      if (expiries.length === 0) continue;
      const expiry = tradeExpiry(symbol, today, expiries[0], expiries);
      const side = (type: "CE" | "PE") =>
        contracts.filter((c) => c.expiry === expiry && c.type === type).sort((a, b) => a.strike - b.strike);
      this.ladders.set(symbol, { expiry, CE: side("CE"), PE: side("PE") });
    }
  }

  /** Follows the feed's stock prices and connection. */
  start(): void {
    if (this.timer) return;
    this.unhook.push(this.feed.onTick((quote) => this.onSpot(quote.symbol, quote.ltp)));
    this.unhook.push(
      this.feed.subscribe((event) => {
        if (event.type === "state" && event.state.status !== "live") this.epoch += 1;
      })
    );
    this.timer = setInterval(() => {
      this.recentre();
      this.passes += 1;
      if (this.passes % SWEEP_EVERY === 0) this.sweepWarm();
    }, RECENTRE_MS);
    this.timer.unref();
  }

  stop(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
    for (const off of this.unhook) off();
    this.unhook = [];
    for (const sub of this.subs.values()) sub.stop({ defer: true });
    this.feed.flushSubscriptions();
    this.subs.clear();
    this.windowOf.clear();
    this.latest.clear();
    this.warm.clear();
  }

  onSpot(symbol: string, ltp: number): void {
    if (!(ltp > 0) || !this.ladders.has(symbol)) return;
    this.spot.set(symbol, ltp);
    this.dirty.add(symbol);
  }

  /** Moves the windows of the stocks that ticked since the last pass. One frame for all of it. */
  recentre(): void {
    if (this.dirty.size === 0) return;
    const symbols = [...this.dirty];
    this.dirty.clear();
    let changed = false;
    for (const symbol of symbols) {
      const ladder = this.ladders.get(symbol);
      const spot = this.spot.get(symbol);
      if (!ladder || spot == null) continue;
      for (const type of ["CE", "PE"] as const) {
        const rungs = ladder[type];
        if (rungs.length === 0) continue;
        const atm = nearestIndex(rungs, spot);
        const mine = this.windowOf.get(`${symbol}|${type}`) ?? new Map<string, number>();
        this.windowOf.set(`${symbol}|${type}`, mine);
        for (const [key, index] of mine) {
          if (Math.abs(index - atm) <= KEEP) continue;
          mine.delete(key);
          changed = this.release(key, "window") || changed;
        }
        for (let i = Math.max(0, atm - WINDOW); i <= Math.min(rungs.length - 1, atm + WINDOW); i += 1) {
          const key = feedKeyOf(rungs[i]);
          if (mine.has(key)) continue;
          if (this.ensure(rungs[i], "window")) changed = true;
          if (this.subs.get(key)?.window) mine.set(key, i);
        }
      }
    }
    if (changed) {
      this.counts.recentres += 1;
      this.feed.flushSubscriptions();
    }
  }

  /** Kotak's contract by its trading symbol, if it lists one today. */
  findBySymbol(tradingsymbol: string): KotakContract | null {
    return this.bySymbol.get(tradingsymbol) ?? null;
  }

  /** Kotak's contract for an underlying/expiry/strike/side, if it lists one today. */
  find(ref: ContractRef): KotakContract | null {
    return this.byId.get(contractId(ref)) ?? null;
  }

  /** The series the desk would trade today for a stock, and its strikes. */
  ladder(symbol: string): Ladder | null {
    return this.ladders.get(symbol) ?? null;
  }

  /** Is this contract subscribed right now? */
  watching(contract: KotakContract): boolean {
    return this.subs.has(feedKeyOf(contract));
  }

  /**
   * The contract's premium as of now, if the socket is live and has sent this contract's state
   * since it (re)connected. `key` is what the quote is labelled with (the desk's own key).
   */
  quote(contract: KotakContract, key = feedKeyOf(contract)): PremiumQuote | null {
    const entry = this.latest.get(feedKeyOf(contract));
    if (!entry || entry.epoch !== this.epoch) return null;
    // The book is the current state: nothing has changed since the last tick, or Kotak would
    // have sent another. So it is priced as of the read, as Kite's /quote is.
    return premiumFromTick(key, entry.tick, this.now());
  }

  /** When this contract's last tick arrived, and whether it is from the current connection. */
  lastTick(contract: KotakContract): { at: number; current: boolean } | null {
    const entry = this.latest.get(feedKeyOf(contract));
    return entry ? { at: entry.at, current: entry.epoch === this.epoch } : null;
  }

  /** Keeps a contract subscribed (an open position) until the returned function is called. */
  hold(contract: KotakContract): () => void {
    const key = feedKeyOf(contract);
    if (this.ensure(contract, "hold")) this.feed.flushSubscriptions();
    if (!this.subs.get(key)) return () => {};
    let done = false;
    return () => {
      if (done) return;
      done = true;
      if (this.release(key, "hold")) this.feed.flushSubscriptions();
    };
  }

  /**
   * Premiums for contracts, each labelled with the caller's key, waiting up to `waitMs` for any
   * not priced yet. Every contract read stays subscribed until KEEP_WARM_MS after its last read,
   * so an open position re-read every 2 s keeps its price wherever the window has moved, and an
   * entry's contract is not subscribed and dropped again.
   */
  async premiums(wanted: Map<string, KotakContract>, waitMs = 1_500): Promise<Map<string, PremiumQuote>> {
    const now = this.now();
    let changed = false;
    for (const contract of wanted.values()) {
      const key = feedKeyOf(contract);
      if (!this.warm.has(key)) {
        if (this.ensure(contract, "hold")) changed = true;
        if (!this.subs.has(key)) continue; // at the limit: not held, not priced
      }
      this.warm.set(key, now);
    }
    if (changed) this.feed.flushSubscriptions();

    const out = new Map<string, PremiumQuote>();
    const waits: Promise<void>[] = [];
    const status = this.feed.state?.()?.status;
    const down = status != null && status !== "live";
    for (const contract of wanted.values()) {
      if (down) break;
      const key = feedKeyOf(contract);
      if (this.warm.has(key) && !this.quote(contract)) waits.push(this.firstTick(key, waitMs));
    }
    if (waits.length > 0) await Promise.all(waits);
    for (const [label, contract] of wanted) {
      const q = this.quote(contract, label);
      if (q) out.set(label, q);
    }
    return out;
  }

  /** Lets go of contracts not read for KEEP_WARM_MS. Runs every 30 s on the book's timer. */
  sweepWarm(): void {
    const cutoff = this.now() - KEEP_WARM_MS;
    let dropped = false;
    for (const [key, lastRead] of this.warm) {
      if (lastRead > cutoff) continue;
      this.warm.delete(key);
      if (this.release(key, "hold")) dropped = true;
    }
    if (dropped) this.feed.flushSubscriptions();
  }

  stats(): BookStats {
    let inWindow = 0;
    let held = 0;
    for (const sub of this.subs.values()) {
      if (sub.window) inWindow += 1;
      if (sub.holds > 0) held += 1;
    }
    return {
      stocks: this.ladders.size,
      subscribed: this.subs.size,
      inWindow,
      held,
      warm: this.warm.size,
      ticks: this.counts.ticks,
      recentres: this.counts.recentres,
      capped: this.counts.capped,
    };
  }

  // ---------------------------------------------------------------- internals

  /** Subscribes (deferred) if needed and marks why. True if a new subscription was made. */
  private ensure(contract: KotakContract, why: "window" | "hold"): boolean {
    const key = feedKeyOf(contract);
    let sub = this.subs.get(key);
    let created = false;
    if (!sub) {
      const limit = why === "window" ? WINDOW_LIMIT : HOLD_LIMIT;
      if (this.feed.subscribedCount() >= limit) {
        this.counts.capped += 1;
        return false;
      }
      const stop = this.feed.watchScrip(key, (tick, at) => this.onOptionTick(key, tick, at), { defer: true });
      sub = { contract, stop, window: false, holds: 0 };
      this.subs.set(key, sub);
      created = true;
    }
    if (why === "window") sub.window = true;
    else sub.holds += 1;
    return created;
  }

  /** Drops one reason; unsubscribes (deferred) when none is left. True if it unsubscribed. */
  private release(key: string, why: "window" | "hold"): boolean {
    const sub = this.subs.get(key);
    if (!sub) return false;
    if (why === "window") sub.window = false;
    else sub.holds = Math.max(0, sub.holds - 1);
    if (sub.window || sub.holds > 0) return false;
    sub.stop({ defer: true });
    this.subs.delete(key);
    this.latest.delete(key);
    return true;
  }

  private onOptionTick(key: string, tick: ScripTick, at: number): void {
    this.counts.ticks += 1;
    this.latest.set(key, { tick, at, epoch: this.epoch });
    const waiting = this.waiters.get(key);
    if (!waiting) return;
    this.waiters.delete(key);
    for (const wake of waiting) wake();
  }

  private firstTick(key: string, waitMs: number): Promise<void> {
    const entry = this.latest.get(key);
    if (entry && entry.epoch === this.epoch) return Promise.resolve();
    return new Promise((resolve) => {
      const set = this.waiters.get(key) ?? new Set<() => void>();
      this.waiters.set(key, set);
      const done = () => {
        clearTimeout(timer);
        set.delete(done);
        if (set.size === 0 && this.waiters.get(key) === set) this.waiters.delete(key);
        resolve();
      };
      const timer = setTimeout(done, waitMs);
      set.add(done);
    });
  }
}
