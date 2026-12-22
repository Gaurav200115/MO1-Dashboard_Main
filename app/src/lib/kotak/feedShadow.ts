import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { RUNTIME_DIR } from "@/lib/kite/config";
import { getFeed } from "@/lib/kite/feed";
import { sendTelegram } from "@/lib/notify/telegram";
import type { Quote } from "@/lib/types";
import { KotakFeed } from "./feed";

/**
 * The Kotak feed in shadow beside Kite's (Kotak Neo move, Stage 2, 2026-12-22).
 *
 * Nothing on the desk reads it. It answers three questions before the desk is moved onto it:
 *   1. Are the prices the same? Each stock's last price in each minute (the close the engine's
 *      candles would use) from both feeds, compared.
 *   2. Who is faster? When both feeds report the same new price for a stock, the gap between
 *      the two arrivals - negative means Kotak's came first.
 *   3. Does it stay up? Reconnects, silent stocks, status.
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
  ].join("\n");
}

interface ShadowState {
  feed: KotakFeed | null;
  comparer: ShadowComparer | null;
  date: string | null;
  reconnects: number;
  summarised: string | null;
  unhook: (() => void)[];
  timer: NodeJS.Timeout | null;
  lastWrite: number;
}

const ref = globalThis as typeof globalThis & { __kotakShadow?: ShadowState };
function shadow(): ShadowState {
  return (ref.__kotakShadow ??= {
    feed: null,
    comparer: null,
    date: null,
    reconnects: 0,
    summarised: null,
    unhook: [],
    timer: null,
    lastWrite: 0,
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
  };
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
    s.date = date;
    s.reconnects = 0;
  }
  const comparer = s.comparer!;
  const feed = new KotakFeed({ quotesFile: null, log: "[kotak-shadow]" });
  s.feed = feed;
  s.unhook = [
    getFeed().onTick((quote, at) => comparer.tick("kite", quote, at)),
    feed.onTick((quote, at) => comparer.tick("kotak", quote, at)),
    feed.subscribe((event) => {
      if (event.type === "state" && event.state.status === "reconnecting") s.reconnects += 1;
    }),
  ];
  void feed.ensureStarted().then((state) => console.log(`[kotak-shadow] started - ${state.status}${state.detail ? ` (${state.detail})` : ""}`));
}

async function stopShadow(): Promise<void> {
  const s = shadow();
  for (const off of s.unhook) off();
  s.unhook = [];
  s.feed?.dispose();
  s.feed = null;
  s.comparer?.settleBefore(Date.now() + 60_000);
  const report = await writeReport();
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
  const step = () => {
    const now = Date.now();
    const inside = shadowWindow(now);
    if (inside && !s.feed) startShadow(now);
    else if (!inside && s.feed) void stopShadow();
    if (s.feed && s.comparer) {
      s.comparer.settleBefore(now);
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
