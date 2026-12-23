import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { FLUSH_MS, RUNTIME_DIR } from "@/lib/kite/config";
import type { FeedEvent, FeedState, FeedStatus, TickListener, TickWatcher, WireTick } from "@/lib/kite/feed";
import type { Quote } from "@/lib/types";
import { isTradingDay } from "../strategy/expiryRoll";
import { requireKotakConfig } from "./config";
import { KotakError } from "./http";
import { loadKotakMaster } from "./instruments";
import { dropKotakSession, ensureKotakSession, type KotakSession } from "./session";
import {
  MSG_AUTH_FAILED,
  MSG_AUTH_OK,
  MSG_CONNECTED,
  authFrame,
  decodePacket,
  dividersFrom,
  feedAddress,
  scripFrames,
  splitBatch,
  type ScripTick,
} from "./sfeed";

/**
 * Kotak's live market data for the desk: one websocket, fanned out exactly as the Kite feed
 * does it (lib/kite/feed.ts) - the same seven calls (state, snapshot, subscribe, onTick, watch,
 * ensureStarted, restart), the same Quote and tick shapes, so the engine, the minute candles,
 * the tick tape and the browser stream can read either one without knowing which.
 *
 * Kotak Neo move, Stage 2 (2026-12-22). Until the switch-over it runs as a SHADOW beside the
 * Kite feed (lib/kotak/feedShadow.ts): nothing on the desk reads it, and it is compared with
 * Kite minute by minute.
 *
 * What differs from Kite, all inside this file:
 *   - Login is automatic (session.ts); there is no "Connect" step. A refused login stops it
 *     with status "no-session" and the reason - it never retries a refusal on its own.
 *   - Data is touch-line level: last price, OHLC, volume, OI, best bid and offer, last-trade
 *     time. Enough for the desk's table and candles, and for the tick tape's bid/ask.
 *   - The socket sends no application heartbeat, so a silent socket during market hours is
 *     treated as dead after 30 s and reconnected. Kotak forgets subscriptions on reconnect;
 *     this re-sends them.
 *   - The session dies at IST midnight; the socket is restarted onto a fresh one.
 */

/** A websocket constructor, replaceable for tests. Node 22's global WebSocket in production. */
export interface FeedSocket {
  binaryType: string;
  readyState: number;
  onopen: ((ev: unknown) => void) | null;
  onmessage: ((ev: { data: unknown }) => void) | null;
  onclose: ((ev: { code?: number; reason?: string }) => void) | null;
  onerror: ((ev: unknown) => void) | null;
  send(data: string): void;
  close(): void;
}

export const kotakFeedDeps: {
  socket: (url: string) => FeedSocket;
  session: () => Promise<KotakSession>;
  dropSession: () => Promise<void>;
  /** Desk symbol -> nse_cm token, and the desk symbols Kotak has no equity row for. */
  equities: (session: KotakSession) => Promise<{ bySymbol: Map<string, string>; unresolved: string[] }>;
  now: () => number;
} = {
  socket: (url) => new (globalThis as unknown as { WebSocket: new (url: string) => FeedSocket }).WebSocket(url),
  session: () => ensureKotakSession(),
  dropSession: () => dropKotakSession(),
  equities: async (session) => {
    const master = await loadKotakMaster(session);
    const bySymbol = new Map<string, string>();
    for (const [symbol, row] of Object.entries(master.equities)) bySymbol.set(symbol, row.token);
    return { bySymbol, unresolved: master.unresolved };
  },
  now: () => Date.now(),
};

const PERSIST_MS = 30_000;
const SESSION_CHECK_MS = 60_000;
const SILENCE_CHECK_MS = 10_000;
/** No frame at all for this long during market hours: the socket is dead. */
const SILENT_MS = 30_000;
/** No auth reply within this long after the socket opened: give up on this socket. */
const AUTH_WAIT_MS = 10_000;
const RECONNECT_BASE_MS = 5_000;
const RECONNECT_MAX_MS = 60_000;
const IST_OFFSET_MS = 5.5 * 3_600_000;

/** 09:15-15:30 IST on an NSE trading day: when a silent socket means a dead one. */
export function inMarketHours(now: number): boolean {
  const ist = new Date(now + IST_OFFSET_MS);
  const day = ist.getUTCDay();
  if (day === 0 || day === 6) return false;
  // A weekday holiday sends nothing all day; that silence is not a dead socket.
  if (!isTradingDay(ist.toISOString().slice(0, 10))) return false;
  const minutes = ist.getUTCHours() * 60 + ist.getUTCMinutes();
  return minutes >= 9 * 60 + 15 && minutes < 15 * 60 + 30;
}

/** A Kotak touch-line tick as the desk's Quote. Null without a usable last price. */
export function quoteFromTick(symbol: string, tick: ScripTick, now: number): Quote | null {
  if (!(tick.ltp > 0)) return null;
  const close = tick.close != null && tick.close > 0 ? tick.close : null;
  const change = close != null ? tick.ltp - close : 0;
  const changePct = close != null ? (change / close) * 100 : 0;
  const complete = tick.open != null && tick.high != null && tick.low != null && close != null;
  return {
    symbol,
    ltp: tick.ltp,
    change,
    changePct,
    ts: tick.updatedAt ?? tick.lastTradeAt ?? now,
    ohlc: complete ? { open: tick.open!, high: tick.high!, low: tick.low!, close: close! } : null,
    volume: tick.volume,
    atp: tick.atp,
  };
}

/** A Kotak tick in the shape the tick tape reads from Kite's (last_price, depth, volume_traded...). */
export function wireTickFrom(tick: ScripTick): WireTick {
  const stamp = tick.updatedAt ?? tick.lastTradeAt;
  return {
    instrument_token: Number(tick.token),
    last_price: tick.ltp,
    volume_traded: tick.volume ?? undefined,
    oi: tick.oi ?? undefined,
    exchange_timestamp: stamp != null ? new Date(stamp) : null,
    last_trade_time: tick.lastTradeAt != null ? new Date(tick.lastTradeAt) : undefined,
    average_traded_price: tick.atp ?? undefined,
    depth: {
      buy: tick.bid.map((r) => ({ price: r.price, quantity: r.qty })),
      sell: tick.ask.map((r) => ({ price: r.price, quantity: r.qty })),
    },
  } as unknown as WireTick;
}

function bytesOf(data: unknown): Uint8Array | null {
  if (data instanceof ArrayBuffer) return new Uint8Array(data);
  if (ArrayBuffer.isView(data)) return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
  return null;
}

type Listener = (event: FeedEvent) => void;

/** A watched F&O contract's raw Kotak tick, and when it arrived. */
export type ScripWatcher = (tick: ScripTick, arrivedAt: number) => void;

/** Ends one watch. `defer` leaves the unsubscribe for the next flushSubscriptions(). */
export type Unwatch = (opts?: { defer?: boolean }) => void;

export interface KotakFeedOptions {
  /** Where the last quotes are kept for a restart's first paint. Null: not kept (the shadow). */
  quotesFile: string | null;
  /** Console prefix. */
  log: string;
  /** When set, the feed only connects while this is true (the desk feed: market hours only). */
  activeWindow?: (now: number) => boolean;
}

export class KotakFeed {
  private socket: FeedSocket | null = null;
  private starting: Promise<FeedState> | null = null;
  private session: KotakSession | null = null;
  private dividers = new Map<number, number>();
  private authed = false;
  private lastFrameAt = 0;
  private authTimer: NodeJS.Timeout | null = null;

  private quotes = new Map<string, Quote>();
  private dirty = new Set<string>();
  private listeners = new Set<Listener>();
  private tickListeners = new Set<TickListener>();
  /** Every Kotak tick of a desk stock, raw - the shadow comparison reads these. */
  private rawListeners = new Set<(symbol: string, tick: ScripTick, arrivedAt: number) => void>();

  /** "nse_cm|2885" -> desk symbol. */
  private keyToSymbol = new Map<string, string>();
  private keys: string[] = [];
  private watched = new Map<string, Set<ScripWatcher>>();
  /** Subscription changes not sent yet: many watches at once go out as one frame per 200 keys. */
  private pendingSub = new Set<string>();
  private pendingUnsub = new Set<string>();

  private status: FeedStatus = "stopped";
  private detail: string | null = null;
  private unresolved: string[] = [];
  private lastTickAt: number | null = null;
  private persistPending = false;
  private loadedCache = false;

  private reconnectTimer: NodeJS.Timeout | null = null;
  private reconnectAttempts = 0;
  /** Auth refusals in a row on fresh sessions. Two means the session is not the problem. */
  private authFailures = 0;
  private readonly timers: NodeJS.Timeout[] = [];

  constructor(private readonly opts: KotakFeedOptions) {
    this.timers.push(setInterval(() => this.flush(), FLUSH_MS));
    this.timers.push(setInterval(() => void this.persist(), PERSIST_MS));
    this.timers.push(setInterval(() => void this.watchSession(), SESSION_CHECK_MS));
    this.timers.push(setInterval(() => this.watchSilence(), SILENCE_CHECK_MS));
    for (const t of this.timers) t.unref();
  }

  /** Stops the timers and the socket for good (tests; the shadow when it is switched off). */
  dispose(): void {
    for (const t of this.timers) clearInterval(t);
    this.teardown("disposed");
  }

  state(): FeedState {
    return {
      source: "kotak",
      status: this.status,
      detail: this.detail,
      subscribed: this.keys.length,
      unresolved: this.unresolved,
      lastTickAt: this.lastTickAt,
    };
  }

  snapshot(): Quote[] {
    return [...this.quotes.values()];
  }

  subscribe(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  onTick(listener: TickListener): () => void {
    this.tickListeners.add(listener);
    return () => this.tickListeners.delete(listener);
  }

  /** Every raw Kotak tick of a desk stock, unchanged ones included. */
  onRawTick(listener: (symbol: string, tick: ScripTick, arrivedAt: number) => void): () => void {
    this.rawListeners.add(listener);
    return () => this.rawListeners.delete(listener);
  }

  /**
   * Streams one F&O contract (Kotak's nse_fo token) to `onTick` in Kite's tick shape, until the
   * returned function is called - the tick tape's call. Kotak's tokens are per segment, so an
   * option's key can never be a desk stock's (nse_cm) and unwatching it never drops one.
   */
  watch(token: number | string, onTick: TickWatcher): () => void {
    if (!String(token).trim()) return () => {};
    const stop = this.watchScrip(`nse_fo|${token}`, (tick) => onTick(wireTickFrom(tick)));
    return () => stop();
  }

  /**
   * Streams one contract's raw Kotak ticks ("nse_fo|41882") until the returned function is
   * called. With `defer`, the subscribe waits for flushSubscriptions(), so a caller watching many
   * contracts at once (the option book at the open) sends one frame per 200 keys, not one each.
   */
  watchScrip(key: string, onTick: ScripWatcher, opts?: { defer?: boolean }): Unwatch {
    let set = this.watched.get(key);
    if (!set) {
      set = new Set();
      this.watched.set(key, set);
      // Unwatched and watched again before a flush: Kotak never heard of either.
      if (!this.pendingUnsub.delete(key)) this.pendingSub.add(key);
    }
    set.add(onTick);
    if (!opts?.defer) this.flushSubscriptions();

    let done = false;
    return (stopOpts) => {
      if (done) return;
      done = true;
      const current = this.watched.get(key);
      if (!current) return;
      current.delete(onTick);
      if (current.size > 0) return;
      this.watched.delete(key);
      if (!this.pendingSub.delete(key)) this.pendingUnsub.add(key);
      if (!stopOpts?.defer) this.flushSubscriptions();
    };
  }

  /** Sends the subscription changes waiting from deferred watches and unwatches. */
  flushSubscriptions(): void {
    const unsub = [...this.pendingUnsub];
    const sub = [...this.pendingSub];
    this.pendingUnsub.clear();
    this.pendingSub.clear();
    // Not connected: nothing to send - the (re)connect subscribes everything in `watched`.
    if (unsub.length) this.sendFrames(scripFrames("unsubscribeScrips", unsub));
    if (sub.length) this.sendFrames(scripFrames("subscribeScrips", sub));
  }

  /** Instruments subscribed or about to be: desk stocks plus watched contracts. Kotak allows 3,000. */
  subscribedCount(): number {
    return this.keys.length + this.watched.size;
  }

  async ensureStarted(): Promise<FeedState> {
    if (this.socket) return this.state();
    if (this.starting) return this.starting;
    this.starting = this.start().finally(() => {
      this.starting = null;
    });
    return this.starting;
  }

  /** Closes the socket and stays down until the next ensureStarted() (outside market hours). */
  stop(reason: string): void {
    this.teardown(reason);
  }

  async restart(): Promise<FeedState> {
    this.teardown("Restarting");
    this.reconnectAttempts = 0;
    return this.ensureStarted();
  }

  // ------------------------------------------------------------------ start

  private async start(): Promise<FeedState> {
    await this.loadCache();
    if (this.opts.activeWindow && !this.opts.activeWindow(kotakFeedDeps.now())) {
      return this.setStatus("stopped", "Outside market hours - the Kotak feed runs 08:55-15:40 IST on trading days");
    }
    try {
      requireKotakConfig();
    } catch {
      return this.setStatus("unconfigured", "Kotak keys missing from .env.local");
    }

    let session: KotakSession;
    try {
      session = await kotakFeedDeps.session();
    } catch (err) {
      if (err instanceof KotakError && err.kind === "credentials") {
        return this.setStatus("no-session", `Kotak login refused - ${err.message}`);
      }
      return this.failStart(`Kotak login failed - ${message(err)}`);
    }

    try {
      const { bySymbol, unresolved } = await kotakFeedDeps.equities(session);
      this.unresolved = unresolved;
      this.keyToSymbol = new Map([...bySymbol].map(([symbol, token]) => [`nse_cm|${token}`, symbol]));
      this.keys = [...this.keyToSymbol.keys()];
    } catch (err) {
      return this.failStart(`Kotak instrument list failed - ${message(err)}`);
    }
    if (this.keys.length === 0) return this.setStatus("error", "No desk symbols found in Kotak's instrument list");

    let socket: FeedSocket;
    try {
      socket = kotakFeedDeps.socket(feedAddress(session.feedUrl));
    } catch (err) {
      return this.failStart(`Kotak feed socket failed - ${message(err)}`);
    }
    socket.binaryType = "arraybuffer";
    // A reconnect still pending from before is moot now; a later drop arms its own.
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.socket = socket;
    this.session = session;
    this.authed = false;
    this.lastFrameAt = kotakFeedDeps.now();

    socket.onopen = () => {
      if (this.socket !== socket) return;
      const config = requireKotakConfig();
      socket.send(authFrame({ ucc: config.ucc, sid: session.sid, token: session.token, now: kotakFeedDeps.now() }));
      this.authTimer = setTimeout(() => {
        if (this.socket === socket && !this.authed) this.dropped(socket, "No auth reply from Kotak");
      }, AUTH_WAIT_MS);
      this.authTimer.unref();
    };
    socket.onmessage = (ev) => {
      if (this.socket !== socket) return;
      this.lastFrameAt = kotakFeedDeps.now();
      if (typeof ev.data === "string") this.control(socket, ev.data);
      else {
        const bytes = bytesOf(ev.data);
        if (bytes) this.ingest(bytes);
      }
    };
    socket.onerror = (ev) => {
      if (this.socket !== socket) return;
      const text = (ev as { message?: string })?.message;
      this.detail = `Socket error${text ? ` - ${text}` : ""}`;
    };
    socket.onclose = (ev) => {
      this.dropped(socket, `Socket closed${ev?.code ? ` (${ev.code}${ev.reason ? ` ${ev.reason}` : ""})` : ""}`);
    };

    return this.setStatus("connecting", null);
  }

  /** A failed start that is worth another try later (network, Kotak down) - not a refusal. */
  private failStart(detail: string): FeedState {
    const state = this.setStatus("error", detail);
    this.scheduleReconnect(detail);
    return state;
  }

  private control(socket: FeedSocket, raw: string): void {
    let msg: { message_code?: number; exchanges?: Record<string, { divider?: number; value?: number }>; message?: string };
    try {
      msg = JSON.parse(raw);
    } catch {
      return;
    }
    const code = Number(msg.message_code);
    if (code === MSG_AUTH_OK || code === MSG_CONNECTED) {
      const dividers = dividersFrom(msg);
      if (dividers.size > 0) this.dividers = dividers;
      if (!this.authed) {
        this.authed = true;
        this.authFailures = 0;
        this.reconnectAttempts = 0;
        if (this.authTimer) clearTimeout(this.authTimer);
        // Everything at once; whatever was waiting for a flush is in `watched` already.
        this.pendingSub.clear();
        this.pendingUnsub.clear();
        const keys = [...this.keys, ...this.watched.keys()];
        for (const frame of scripFrames("subscribeScrips", keys)) socket.send(frame);
        this.setStatus("live", null);
      }
      return;
    }
    if (code === MSG_AUTH_FAILED) {
      this.authFailures += 1;
      this.log(`auth refused by the feed (${this.authFailures} in a row)`);
      // The session may have been ended elsewhere (a login on the Neo app). One fresh login;
      // a second refusal on a fresh session is not a session problem, and waits for the backoff.
      if (this.authFailures === 1) void kotakFeedDeps.dropSession();
      this.dropped(socket, `Kotak feed refused the session${msg.message ? ` - ${msg.message}` : ""}`);
    }
  }

  private ingest(frame: Uint8Array): void {
    const now = kotakFeedDeps.now();
    for (const packet of splitBatch(frame)) {
      const msg = decodePacket(packet, this.dividers);
      if (!msg || msg.kind !== "scrip") continue;

      const watchers = this.watched.get(msg.key);
      if (watchers) {
        for (const watcher of watchers) {
          try {
            watcher(msg, now);
          } catch {
            // one broken watcher must not cost the desk its prices
          }
        }
        continue;
      }

      const symbol = this.keyToSymbol.get(msg.key);
      if (!symbol) continue;
      for (const raw of this.rawListeners) {
        try {
          raw(symbol, msg, now);
        } catch {
          // the comparison is a measurement; it never costs the feed
        }
      }

      const quote = quoteFromTick(symbol, msg, now);
      if (!quote) continue;
      const previous = this.quotes.get(symbol);
      if (previous && previous.ltp === quote.ltp && previous.changePct === quote.changePct) continue;

      this.quotes.set(symbol, quote);
      this.dirty.add(symbol);
      for (const listener of this.tickListeners) {
        try {
          listener(quote, now);
        } catch {
          // one broken listener must not cost the desk its prices
        }
      }
    }
    this.lastTickAt = now;
    this.persistPending = true;
  }

  // -------------------------------------------------------------- lifecycle

  /** The session dies at IST midnight; a socket can outlive it. Moves onto a fresh one. */
  private async watchSession(): Promise<void> {
    if (!this.socket || !this.session) return;
    if (kotakFeedDeps.now() < this.session.expiresAt) return;
    this.log("session expired - restarting the feed on a fresh login");
    await this.restart();
  }

  /** Kotak sends no heartbeat: in market hours, 30 s with no frame at all means the socket is dead. */
  private watchSilence(): void {
    const socket = this.socket;
    if (!socket || this.status !== "live") return;
    const now = kotakFeedDeps.now();
    if (!inMarketHours(now) || now - this.lastFrameAt < SILENT_MS) return;
    this.dropped(socket, `No data for ${Math.round((now - this.lastFrameAt) / 1000)}s`);
  }

  private sendFrames(frames: string[]): void {
    const socket = this.socket;
    if (!socket || !this.authed) return; // sent on (re)connect from `watched` instead
    for (const frame of frames) {
      try {
        socket.send(frame);
      } catch {
        // the socket is going anyway; the reconnect re-sends everything
      }
    }
  }

  private dropped(socket: FeedSocket, reason: string): void {
    if (this.socket !== socket) return;
    this.socket = null;
    this.authed = false;
    if (this.authTimer) clearTimeout(this.authTimer);
    try {
      socket.close();
    } catch {
      // already closed
    }
    this.scheduleReconnect(reason);
  }

  private scheduleReconnect(reason: string): void {
    if (this.reconnectTimer) return;
    const delay = Math.min(RECONNECT_MAX_MS, RECONNECT_BASE_MS * 2 ** this.reconnectAttempts);
    this.reconnectAttempts += 1;
    this.setStatus("reconnecting", `${reason} - retrying in ${Math.round(delay / 1000)}s`);
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      void this.ensureStarted();
    }, delay);
    this.reconnectTimer.unref();
  }

  private teardown(reason: string): void {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.authTimer) clearTimeout(this.authTimer);
    const socket = this.socket;
    this.socket = null;
    this.authed = false;
    if (socket) {
      try {
        socket.close();
      } catch {
        // already down
      }
    }
    // Told to listeners (2026-12-22): the option book drops prices from the old connection on
    // any non-live state, and a restart used to go down and up without saying so.
    this.setStatus("stopped", reason);
  }

  private flush(): void {
    if (this.dirty.size === 0 || this.listeners.size === 0) {
      this.dirty.clear();
      return;
    }
    const batch: Quote[] = [];
    for (const symbol of this.dirty) {
      const quote = this.quotes.get(symbol);
      if (quote) batch.push(quote);
    }
    this.dirty.clear();
    this.emit({ type: "quotes", quotes: batch });
  }

  private emit(event: FeedEvent): void {
    for (const listener of this.listeners) {
      try {
        listener(event);
      } catch {
        // one wedged listener must not stall the others
      }
    }
  }

  private setStatus(status: FeedStatus, detail: string | null): FeedState {
    this.status = status;
    this.detail = detail;
    const state = this.state();
    this.emit({ type: "state", state });
    return state;
  }

  private async loadCache(): Promise<void> {
    if (this.loadedCache || !this.opts.quotesFile) return;
    this.loadedCache = true;
    try {
      const cached = JSON.parse(await readFile(this.opts.quotesFile, "utf8")) as Quote[];
      for (const quote of cached) if (!this.quotes.has(quote.symbol)) this.quotes.set(quote.symbol, quote);
    } catch {
      // no cache yet
    }
  }

  private async persist(): Promise<void> {
    if (!this.opts.quotesFile || !this.persistPending || this.quotes.size === 0) return;
    this.persistPending = false;
    try {
      await mkdir(path.dirname(this.opts.quotesFile), { recursive: true });
      await writeFile(this.opts.quotesFile, JSON.stringify(this.snapshot()));
    } catch {
      // a convenience; losing it costs one blank first paint
    }
  }

  private log(text: string): void {
    console.warn(`${this.opts.log} ${text}`);
  }
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** Where the Kotak feed keeps its last quotes once it is the desk's feed. */
export function kotakQuotesFile(): string {
  return path.resolve(process.cwd(), RUNTIME_DIR, "kotak", "last-quotes.json");
}
