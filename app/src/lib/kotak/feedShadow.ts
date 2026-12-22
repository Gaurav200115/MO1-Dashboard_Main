import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { RUNTIME_DIR } from "@/lib/kite/config";
import { getKiteFeed } from "@/lib/kite/feed";
import { onKotakData } from "../marketData";
import { sendTelegram } from "@/lib/notify/telegram";
import type { Quote } from "@/lib/types";
import { loadedContract, onPremiums, type PremiumQuote } from "../strategy/options";
import { KotakFeed } from "./feed";
import { loadKotakMaster } from "./instruments";
import { KotakOptionBook, type BookStats } from "./optionBook";
import { ensureKotakSession } from "./session";

/**
 * The Kotak feed in shadow beside Kite's (Kotak Neo move, Stage 2, 2026-12-22).
 *
 * Nothing on the desk reads it. It answers three questions before the desk is moved onto it:
 *   1. Are the prices the same? Each stock's last price in each minute (the close the engine's
 *      candles would use) from both feeds, compared.
 *   2. Who is faster? When both feeds report the same new price for a stock, the gap between
 *      the two arrivals - negative means Kotak's came first.
 *   3. Does it stay up? Reconnects, silent stocks, status.
 *   4. Are the option prices the same? Kotak's option book (optionBook.ts) runs on the shadow
 *      feed, and every option price the desk reads from Kite (entries, open positions every
 *      2 s) is compared with Kotak's websocket price for the same contract at that moment.
 *
 * On while KOTAK_FEED_SHADOW=true: 09:00-15:35 IST on weekdays, so one Kotak login a day and no
 * socket overnight. The day's numbers are written to .kite/kotak/feed-shadow-{date}.json every
 * five minutes, and summed up on Telegram once, at 15:35.
 */

const IST_OFFSET_MS = 5.5 * 3_600_000;
const SCHEDULE_MS = 30_000;
const WRITE_MS = 5 * 60_000;
/** Two arrivals of the same price this far apart are not the same change. */
const MATCH_WINDOW_MS = 5_000;
const RECENT_PER_SYMBOL = 30;
/** Leads are counted in 10 ms buckets from -5 s to +5 s: fixed memory however long the day. */
const BUCKET_MS = 10;
const BUCKETS = (2 * MATCH_WINDOW_MS) / BUCKET_MS + 1;

export function shadowEnabled(): boolean {
  return process.env.KOTAK_FEED_SHADOW?.trim().toLowerCase() === "true";
}

function istParts(now: number): { date: string; minuteOfDay: number; weekday: number; minuteKey: string } {
  const ist = new Date(now + IST_OFFSET_MS);
  const iso = ist.toISOString();
  return {
    date: iso.slice(0, 10),
    minuteOfDay: ist.getUTCHours() * 60 + ist.getUTCMinutes(),
    weekday: ist.getUTCDay(),
    minuteKey: iso.slice(11, 16),
  };
}

/** Within 09:00-15:35 IST on a weekday. */
export function shadowWindow(now: number): boolean {
  const { minuteOfDay, weekday } = istParts(now);
  return weekday >= 1 && weekday <= 5 && minuteOfDay >= 9 * 60 && minuteOfDay < 15 * 60 + 35;
}

/** The same minute's closes from both feeds, and whether they agree. */
interface MinuteCompare {
  compared: number;
  equal: number;
  /** Within five paise - one tick on most desk stocks. */
  withinTick: number;
  /** The largest differences seen, for reading by eye. */
  worst: { symbol: string; minute: string; kite: number; kotak: number }[];
}

/** Kite's option price reads against Kotak's websocket book at the same moment. */
export interface OptionCompare {
  reads: number;
  /** Kite's contract has no match in Kotak's list. */
  notListed: number;
  /** Kotak lists it, but it was outside the book's window then (it is held from then on). */
  notWatched: number;
  /** Subscribed, but Kotak had sent no price for it on this connection. */
  noTick: number;
  compared: number;
  lastSame: number;
  lastWithinTick: number;
  bidSame: number;
  askSame: number;
  /** Last-trade time present on Kite / on Kotak / on both and within a second of each other. */
  tradeTime: { kite: number; kotak: number; within1s: number };
  /**
   * Open interest on both, the same, within 1%. The entry's 500-lot minimum divides OI by the lot
   * size, so Kotak's must be in the same units as Kite's (shares, not lots) before the switch.
   */
  oi: { both: number; same: number; within1pct: number };
  worst: { tradingsymbol: string; at: string; kite: [number | null, number | null, number]; kotak: [number | null, number | null, number] }[];
}

export class OptionComparer {
  readonly result: OptionCompare = {
    reads: 0,
    notListed: 0,
    notWatched: 0,
    noTick: 0,
    compared: 0,
    lastSame: 0,
    lastWithinTick: 0,
    bidSame: 0,
    askSame: 0,
    tradeTime: { kite: 0, kotak: 0, within1s: 0 },
    oi: { both: 0, same: 0, within1pct: 0 },
    worst: [],
  };

  missing(why: "notListed" | "notWatched" | "noTick"): void {
    this.result.reads += 1;
    this.result[why] += 1;
  }

  /** Bid, ask and last as [bid, ask, last]; "same" to a hundredth of a paisa. */
  compare(tradingsymbol: string, kite: PremiumQuote, kotak: PremiumQuote, tickSize: number): void {
    const r = this.result;
    r.reads += 1;
    r.compared += 1;
    const same = (a: number | null, b: number | null) => (a == null ? b == null : b != null && Math.abs(a - b) < 1e-4);
    if (same(kite.last, kotak.last)) r.lastSame += 1;
    if (Math.abs(kite.last - kotak.last) <= (tickSize > 0 ? tickSize : 0.05) + 1e-9) r.lastWithinTick += 1;
    if (same(kite.bid, kotak.bid)) r.bidSame += 1;
    if (same(kite.ask, kotak.ask)) r.askSame += 1;
    if (kite.lastTradeAt != null) r.tradeTime.kite += 1;
    if (kotak.lastTradeAt != null) r.tradeTime.kotak += 1;
    if (kite.lastTradeAt != null && kotak.lastTradeAt != null && Math.abs(kite.lastTradeAt - kotak.lastTradeAt) <= 1_000) {
      r.tradeTime.within1s += 1;
    }
    if (kite.oi != null && kotak.oi != null && kite.oi > 0) {
      r.oi.both += 1;
      if (kite.oi === kotak.oi) r.oi.same += 1;
      if (Math.abs(kite.oi - kotak.oi) <= kite.oi * 0.01) r.oi.within1pct += 1;
    }
    const gap = (a: number | null, b: number | null) => (a != null && b != null ? Math.abs(a - b) : 0);
    const worstGap = Math.max(gap(kite.bid, kotak.bid), gap(kite.ask, kotak.ask), gap(kite.last, kotak.last)) / kite.last;
    if (worstGap <= 0) return;
    r.worst.push({
      tradingsymbol,
      at: istParts(kite.at).minuteKey,
      kite: [kite.bid, kite.ask, kite.last],
      kotak: [kotak.bid, kotak.ask, kotak.last],
    });
    const size = (w: OptionCompare["worst"][number]) =>
      Math.max(gap(w.kite[0], w.kotak[0]), gap(w.kite[1], w.kotak[1]), gap(w.kite[2], w.kotak[2])) / w.kite[2];
    r.worst.sort((a, b) => size(b) - size(a));
    if (r.worst.length > 10) r.worst.length = 10;
  }
}

export interface ShadowReport {
  date: string;
  updatedAt: number;
  minutes: MinuteCompare;
  /** Same price, both feeds: Kotak's arrival minus Kite's, ms. Negative = Kotak first. */
  lead: { matched: number; kotakFirst: number; medianMs: number | null; p10Ms: number | null; p90Ms: number | null };
  ticks: { kite: number; kotak: number };
  /** Stocks Kite priced today that Kotak never did. */
  missingOnKotak: string[];
  reconnects: number;
  status: string;
  /** Absent before the option book has loaded. */
  options?: OptionCompare & { book: BookStats | null };
}

/** Pure bookkeeping, so it is tested without sockets. */
export class ShadowComparer {
  private minuteOf = new Map<string, { minute: string; kite?: number; kotak?: number }>();
  private recent = { kite: new Map<string, { ltp: number; at: number }[]>(), kotak: new Map<string, { ltp: number; at: number }[]>() };
  private leadBuckets = new Uint32Array(BUCKETS);
  private leadCount = 0;
  private kotakFirst = 0;
  private seen = { kite: new Set<string>(), kotak: new Set<string>() };
  readonly minutes: MinuteCompare = { compared: 0, equal: 0, withinTick: 0, worst: [] };
  ticks = { kite: 0, kotak: 0 };

  tick(source: "kite" | "kotak", quote: Pick<Quote, "symbol" | "ltp">, arrivedAt: number): void {
    const { symbol, ltp } = quote;
    this.ticks[source] += 1;
    this.seen[source].add(symbol);

    // 1. The minute's close: the last price that arrived in it.
    const minute = istParts(arrivedAt).minuteKey;
    let slot = this.minuteOf.get(symbol);
    if (slot && slot.minute !== minute) {
      this.settle(symbol, slot);
      slot = undefined;
    }
    if (!slot) {
      slot = { minute };
      this.minuteOf.set(symbol, slot);
    }
    slot[source] = ltp;

    // 2. The same price from the other feed, recently: the lead.
    const other = source === "kite" ? "kotak" : "kite";
    const theirs = this.recent[other].get(symbol);
    const match = theirs?.findIndex((r) => r.ltp === ltp && Math.abs(arrivedAt - r.at) <= MATCH_WINDOW_MS) ?? -1;
    if (theirs && match >= 0) {
      const [hit] = theirs.splice(match, 1);
      const kotakMinusKite = source === "kotak" ? arrivedAt - hit.at : hit.at - arrivedAt;
      const bucket = Math.round((kotakMinusKite + MATCH_WINDOW_MS) / BUCKET_MS);
      this.leadBuckets[Math.max(0, Math.min(BUCKETS - 1, bucket))] += 1;
      this.leadCount += 1;
      if (kotakMinusKite < 0) this.kotakFirst += 1;
      return;
    }
    const mine = this.recent[source].get(symbol) ?? [];
    mine.push({ ltp, at: arrivedAt });
    if (mine.length > RECENT_PER_SYMBOL) mine.shift();
    this.recent[source].set(symbol, mine);
  }

  /** Settles every minute that has ended by `now` (a minute that saw no further tick). */
  settleBefore(now: number): void {
    const current = istParts(now).minuteKey;
    for (const [symbol, slot] of this.minuteOf) {
      if (slot.minute < current) {
        this.settle(symbol, slot);
        this.minuteOf.delete(symbol);
      }
    }
  }

  private settle(symbol: string, slot: { minute: string; kite?: number; kotak?: number }): void {
    if (slot.kite == null || slot.kotak == null) return;
    const m = this.minutes;
    m.compared += 1;
    const diff = Math.abs(slot.kite - slot.kotak);
    if (diff < 1e-9) m.equal += 1;
    if (diff <= 0.05 + 1e-9) m.withinTick += 1;
    if (diff > 1e-9) {
      m.worst.push({ symbol, minute: slot.minute, kite: slot.kite, kotak: slot.kotak });
      m.worst.sort((a, b) => Math.abs(b.kite - b.kotak) / b.kite - Math.abs(a.kite - a.kotak) / a.kite);
      if (m.worst.length > 10) m.worst.length = 10;
    }
  }

  /** Percentiles to the nearest 10 ms. */
  lead(): ShadowReport["lead"] {
    const n = this.leadCount;
    const at = (q: number): number | null => {
      if (n === 0) return null;
      const rank = Math.min(n - 1, Math.floor(q * n));
      let seen = 0;
      for (let i = 0; i < BUCKETS; i += 1) {
        seen += this.leadBuckets[i];
        if (seen > rank) return i * BUCKET_MS - MATCH_WINDOW_MS;
      }
      return null;
    };
    return { matched: n, kotakFirst: this.kotakFirst, medianMs: at(0.5), p10Ms: at(0.1), p90Ms: at(0.9) };
  }

  missingOnKotak(): string[] {
    return [...this.seen.kite].filter((s) => !this.seen.kotak.has(s)).sort();
  }
}

export function describeShadow(r: ShadowReport): string {
  const pct = (a: number, b: number) => (b ? `${((a / b) * 100).toFixed(1)}%` : "-");
  const ms = (x: number | null) => (x == null ? "-" : `${x > 0 ? "+" : ""}${Math.round(x)} ms`);
  return [
    `Kotak feed shadow, ${r.date}:`,
    `- minute closes compared: ${r.minutes.compared}; same price ${pct(r.minutes.equal, r.minutes.compared)}, within 5 paise ${pct(r.minutes.withinTick, r.minutes.compared)}`,
    `- same price change seen on both: ${r.lead.matched}; Kotak first on ${pct(r.lead.kotakFirst, r.lead.matched)}; Kotak minus Kite median ${ms(r.lead.medianMs)} (10% ${ms(r.lead.p10Ms)}, 90% ${ms(r.lead.p90Ms)})`,
    `- ticks: Kite ${r.ticks.kite}, Kotak ${r.ticks.kotak}; reconnects ${r.reconnects}; stocks Kotak never priced: ${r.missingOnKotak.length ? r.missingOnKotak.slice(0, 10).join(", ") : "none"}`,
    ...(r.options ? describeOptions(r.options) : []),
  ].join("\n");
}

function describeOptions(o: NonNullable<ShadowReport["options"]>): string[] {
  const pct = (a: number, b: number) => (b ? `${((a / b) * 100).toFixed(1)}%` : "-");
  const lines = [
    `- option prices, Kite read vs Kotak websocket: ${o.compared} compared of ${o.reads}; last same ${pct(o.lastSame, o.compared)} (within a tick ${pct(o.lastWithinTick, o.compared)}), bid same ${pct(o.bidSame, o.compared)}, ask same ${pct(o.askSame, o.compared)}`,
    `- Kotak had no price: ${o.reads - o.compared} (outside the window ${o.notWatched}, no tick ${o.noTick}, not in Kotak's list ${o.notListed}); last-trade time on Kite ${o.tradeTime.kite}, on Kotak ${o.tradeTime.kotak}, same second ${o.tradeTime.within1s}`,
    `- option OI on both: ${o.oi.both}; same ${pct(o.oi.same, o.oi.both)}, within 1% ${pct(o.oi.within1pct, o.oi.both)}`,
  ];
  if (o.book) {
    lines.push(`- option book: ${o.book.stocks} stocks, ${o.book.subscribed} contracts held (window ${o.book.inWindow}, positions ${o.book.held}), ${o.book.ticks} ticks, limit hits ${o.book.capped}`);
  }
  return lines;
}

interface ShadowState {
  feed: KotakFeed | null;
  comparer: ShadowComparer | null;
  book: KotakOptionBook | null;
  options: OptionComparer | null;
  /** Contracts Kite was read for outside the window, held until unread for 10 minutes. */
  held: Map<string, { release: () => void; lastRead: number }>;
  date: string | null;
  reconnects: number;
  summarised: string | null;
  unhook: (() => void)[];
  timer: NodeJS.Timeout | null;
  lastWrite: number;
  /** The 15:35 stop is under way (it awaits a file write and Telegram). */
  stopping: boolean;
}

const ref = globalThis as typeof globalThis & { __kotakShadow?: ShadowState };
function shadow(): ShadowState {
  return (ref.__kotakShadow ??= {
    feed: null,
    comparer: null,
    book: null,
    options: null,
    held: new Map(),
    date: null,
    reconnects: 0,
    summarised: null,
    unhook: [],
    timer: null,
    lastWrite: 0,
    stopping: false,
  });
}

function reportFile(date: string): string {
  return path.resolve(process.cwd(), RUNTIME_DIR, "kotak", `feed-shadow-${date}.json`);
}

export function shadowReport(): ShadowReport | null {
  const s = shadow();
  if (!s.comparer || !s.date) return null;
  return {
    date: s.date,
    updatedAt: Date.now(),
    minutes: s.comparer.minutes,
    lead: s.comparer.lead(),
    ticks: s.comparer.ticks,
    missingOnKotak: s.comparer.missingOnKotak(),
    reconnects: s.reconnects,
    status: s.feed ? `${s.feed.state().status}${s.feed.state().detail ? ` - ${s.feed.state().detail}` : ""}` : "off",
    ...(s.options ? { options: { ...s.options.result, book: s.book?.stats() ?? null } } : {}),
  };
}

const HOLD_UNREAD_MS = 10 * 60_000;

/** Every option price the desk reads from Kite, against Kotak's book at that moment. Exported for the tests. */
export function observePremiums(quotes: Map<string, PremiumQuote>): void {
  const s = shadow();
  const book = s.book;
  const options = s.options;
  if (!book || !options) return;
  const now = Date.now();
  for (const [key, kite] of quotes) {
    const tradingsymbol = key.startsWith("NFO:") ? key.slice(4) : key;
    const known = loadedContract(tradingsymbol);
    const contract = known
      ? book.find({ underlying: known.underlying, expiry: known.expiry, strike: known.strike, type: known.type })
      : null;
    if (!contract) {
      options.missing("notListed");
      continue;
    }
    const held = s.held.get(tradingsymbol);
    if (held) held.lastRead = now;
    if (!book.watching(contract)) {
      options.missing("notWatched");
      // An open position whose strike has left the window: keep it from now on.
      if (!held) s.held.set(tradingsymbol, { release: book.hold(contract), lastRead: now });
      continue;
    }
    const kotak = book.quote(contract, key);
    if (!kotak) {
      options.missing("noTick");
      continue;
    }
    options.compare(tradingsymbol, kite, kotak, contract.tickSize);
  }
}

function releaseUnread(now: number): void {
  const s = shadow();
  for (const [symbol, held] of s.held) {
    if (now - held.lastRead < HOLD_UNREAD_MS) continue;
    held.release();
    s.held.delete(symbol);
  }
}

/** Loads Kotak's contracts and starts the option book on the shadow feed. */
async function startBook(feed: KotakFeed, date: string): Promise<void> {
  const s = shadow();
  try {
    const master = await loadKotakMaster(await ensureKotakSession());
    if (s.feed !== feed) return;
    const book = new KotakOptionBook(feed);
    book.load(master, date);
    for (const quote of feed.snapshot()) book.onSpot(quote.symbol, quote.ltp);
    book.start();
    s.book = book;
    console.log(`[kotak-shadow] option book on - ${book.stats().stocks} stocks`);
  } catch (err) {
    console.warn(`[kotak-shadow] option book not started: ${err instanceof Error ? err.message : String(err)}`);
  }
}

async function writeReport(): Promise<ShadowReport | null> {
  const report = shadowReport();
  if (!report) return null;
  try {
    await mkdir(path.dirname(reportFile(report.date)), { recursive: true });
    await writeFile(reportFile(report.date), JSON.stringify(report, null, 2));
  } catch (err) {
    console.warn(`[kotak-shadow] report write failed: ${err instanceof Error ? err.message : String(err)}`);
  }
  return report;
}

function startShadow(now: number): void {
  const s = shadow();
  const date = istParts(now).date;
  if (s.date !== date) {
    s.comparer = new ShadowComparer();
    s.options = new OptionComparer();
    s.date = date;
    s.reconnects = 0;
  }
  const comparer = s.comparer!;
  const feed = new KotakFeed({ quotesFile: null, log: "[kotak-shadow]" });
  s.feed = feed;
  s.unhook = [
    getKiteFeed().onTick((quote, at) => comparer.tick("kite", quote, at)),
    feed.onTick((quote, at) => comparer.tick("kotak", quote, at)),
    feed.subscribe((event) => {
      if (event.type === "state" && event.state.status === "reconnecting") s.reconnects += 1;
    }),
    // After the desk's own read has moved on: the comparison (and its once-a-day lookup table)
    // must never sit between an entry's quote and its order.
    onPremiums((quotes) => setImmediate(() => observePremiums(quotes))),
  ];
  void feed.ensureStarted().then((state) => {
    console.log(`[kotak-shadow] started - ${state.status}${state.detail ? ` (${state.detail})` : ""}`);
    // A refused login leaves the feed down for the day; the book would only fail the same way.
    if (state.status !== "no-session" && state.status !== "unconfigured") void startBook(feed, date);
  });
}

async function stopShadow(): Promise<void> {
  const s = shadow();
  if (s.stopping) return;
  s.stopping = true;
  try {
    await stopShadowOnce(s);
  } finally {
    s.stopping = false;
  }
}

async function stopShadowOnce(s: ShadowState): Promise<void> {
  for (const off of s.unhook) off();
  s.unhook = [];
  s.comparer?.settleBefore(Date.now() + 60_000);
  // The report first, while the book can still say what it held.
  const report = await writeReport();
  for (const held of s.held.values()) held.release();
  s.held.clear();
  s.book?.stop();
  s.book = null;
  s.feed?.dispose();
  s.feed = null;
  if (report && s.summarised !== report.date) {
    s.summarised = report.date;
    const result = await sendTelegram(describeShadow(report));
    if (!result.ok) console.warn(`[kotak-shadow] telegram failed: ${result.reason}`);
  }
}

/** Arms the shadow's daily window. Does nothing unless KOTAK_FEED_SHADOW=true. */
export function startKotakFeedShadow(): void {
  const s = shadow();
  if (s.timer || !shadowEnabled()) return;
  if (onKotakData()) {
    console.log("[kotak-shadow] not armed - the desk already runs on Kotak data (MARKET_DATA=kotak)");
    return;
  }
  const step = () => {
    const now = Date.now();
    const inside = shadowWindow(now);
    if (inside && !s.feed) startShadow(now);
    else if (!inside && s.feed) void stopShadow();
    if (s.feed && s.comparer) {
      s.comparer.settleBefore(now);
      releaseUnread(now);
      if (now - s.lastWrite >= WRITE_MS) {
        s.lastWrite = now;
        void writeReport();
      }
    }
  };
  s.timer = setInterval(step, SCHEDULE_MS);
  s.timer.unref();
  step();
  console.log("[kotak-shadow] armed - Kotak feed runs beside Kite 09:00-15:35 IST on weekdays");
}
