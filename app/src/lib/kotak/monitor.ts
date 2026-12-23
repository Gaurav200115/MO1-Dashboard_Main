import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import type { EodReport } from "../eod/types";
import type { FeedState } from "../kite/feed";
import { RUNTIME_DIR } from "../kite/config";
import { onKotakData } from "../marketData";
import { sendTelegram } from "../notify/telegram";
import { isTradingDay } from "../strategy/expiryRoll";
import type { EngineSnapshot } from "../strategy/types";
import type { Quote } from "../types";
import { kotakMarketParts } from "./market";
import { HOLD_LIMIT, type BookStats } from "./optionBook";

/**
 * Telegram watch over the Kotak market data (MARKET_DATA=kotak, 2026-12-22). With Kite, the
 * morning sign-in showed someone was looking; Kotak logs in by itself, so nobody would see a
 * morning that never got going. Four messages, each only when it matters:
 *
 *   - 09:10 IST on a trading day, once: "desk ready" - the feed, the option book, the levels
 *     the strategies trade, each strategy's warm-up, the Kotak live desk's switch.
 *   - The feed not live for over a minute in market hours (09:15-15:30): DOWN, then "back".
 *   - 21:30 IST: tonight's scan did not write a report for today, or found no OI levels.
 *   - The option book refused a subscription at Kotak's limit: once a day.
 *
 * Only reads; changes nothing on the desk. The once-a-day messages are remembered on disk
 * (RUNTIME_DIR/kotak/monitor.json), so a restart does not send them again.
 */

const IST_OFFSET_MS = 5.5 * 3_600_000;
const TICK_MS = 15_000;
const READY_FROM_MIN = 9 * 60 + 10;
const READY_UNTIL_MIN = 15 * 60 + 15;
const MARKET_FROM_MIN = 9 * 60 + 15;
const MARKET_UNTIL_MIN = 15 * 60 + 30;
const SCAN_CHECK_MIN = 21 * 60 + 30;
/** A scan still running by now is reported as stuck. */
const SCAN_GIVE_UP_MIN = 23 * 60;
export const FEED_DOWN_ALERT_MS = 60_000;

export interface KotakDeskSummary {
  mode: string;
  allowed: boolean;
  halted: string | null;
  maxOpen: number;
}

export interface KotakMonitorDeps {
  now: () => number;
  send: (text: string) => Promise<unknown>;
  feed: () => { state: FeedState; snapshot: Quote[] } | null;
  book: () => BookStats | null;
  engines: () => Promise<EngineSnapshot[]>;
  report: () => Promise<EodReport | null>;
  scanRunning: () => boolean;
  desk: () => Promise<KotakDeskSummary | null>;
}

interface Remembered {
  readyFor: string | null;
  scanCheckedFor: string | null;
  capAlertedFor: string | null;
}

interface MonitorState {
  timer: NodeJS.Timeout | null;
  ticking: boolean;
  remembered: Remembered | null;
  downSince: number | null;
  downAlerted: boolean;
}

const ref = globalThis as typeof globalThis & { __kotakMonitor?: MonitorState; __kotakMonitorDeps?: KotakMonitorDeps };

function state(): MonitorState {
  return (ref.__kotakMonitor ??= { timer: null, ticking: false, remembered: null, downSince: null, downAlerted: false });
}

/** Replaceable for tests. On globalThis, so every copy of this module sees the same one. */
export const kotakMonitorDeps: KotakMonitorDeps = (ref.__kotakMonitorDeps ??= {
  now: () => Date.now(),
  send: (text) => sendTelegram(text),
  feed: () => {
    const feed = kotakMarketParts().feed;
    return feed ? { state: feed.state(), snapshot: feed.snapshot() } : null;
  },
  book: () => kotakMarketParts().book?.stats() ?? null,
  engines: async () => (await import("../strategy/engine")).engines().map((engine) => engine.snapshot()),
  report: async () => (await import("../eod/report")).readLatestReport(),
  scanRunning: () => !!(globalThis as { __eodInFlight?: unknown }).__eodInFlight,
  desk: async () => {
    const { kotakDesk } = await import("../execution/desk");
    const status = await kotakDesk().status();
    return { mode: status.mode, allowed: status.allowed, halted: status.halted, maxOpen: status.maxOpen };
  },
});

/** Forgets what is held in memory and stops the clock (tests: "a fresh process"). */
export function resetKotakMonitor(): void {
  const s = state();
  if (s.timer) clearInterval(s.timer);
  ref.__kotakMonitor = undefined;
}

/** Starts the 15 s check. Idempotent. Does nothing unless MARKET_DATA=kotak. */
export function startKotakMonitor(): void {
  const s = state();
  if (s.timer || !onKotakData()) return;
  s.timer = setInterval(() => void kotakMonitorTick(), TICK_MS);
  s.timer.unref();
  console.log("[kotak-monitor] on - desk ready 09:10, feed watch 09:15-15:30, scan check 21:30 IST");
}

/** One pass of every check. Exported for tests. */
export async function kotakMonitorTick(): Promise<void> {
  const s = state();
  if (s.ticking) return;
  s.ticking = true;
  try {
    const now = kotakMonitorDeps.now();
    const { date, minutes } = istParts(now);
    const remembered = await loadRemembered();
    const trading = isTradingDay(date);

    await guard("feed watch", () => watchFeed(now, trading && minutes >= MARKET_FROM_MIN && minutes < MARKET_UNTIL_MIN));
    if (!trading) return;
    if (minutes >= READY_FROM_MIN && minutes < READY_UNTIL_MIN && remembered.readyFor !== date) {
      await guard("desk ready", async () => {
        await kotakMonitorDeps.send(await readyMessage(now, date));
        remembered.readyFor = date;
        await saveRemembered(remembered);
      });
    }
    if (remembered.capAlertedFor !== date) {
      const stats = kotakMonitorDeps.book();
      if (stats && stats.capped > 0) {
        await guard("book limit", async () => {
          await kotakMonitorDeps.send(
            `Kotak: option book at the subscription limit - ${stats.capped} subscription(s) refused today ` +
              `(${stats.subscribed} held, limit ${HOLD_LIMIT.toLocaleString("en-IN")}). Contracts left out are priced from ` +
              `REST quotes while open; a new entry on one is skipped.`
          );
          remembered.capAlertedFor = date;
          await saveRemembered(remembered);
        });
      }
    }
    if (minutes >= SCAN_CHECK_MIN && remembered.scanCheckedFor !== date) {
      await guard("scan check", async () => {
        const verdict = await scanVerdict(date, minutes);
        if (verdict === "wait") return;
        if (verdict) await kotakMonitorDeps.send(verdict);
        else console.log(`[kotak-monitor] tonight's scan is in (${date})`);
        remembered.scanCheckedFor = date;
        await saveRemembered(remembered);
      });
    }
  } finally {
    s.ticking = false;
  }
}

// ------------------------------------------------------------------ checks

async function watchFeed(now: number, marketHours: boolean): Promise<void> {
  const s = state();
  if (!marketHours) {
    s.downSince = null;
    s.downAlerted = false;
    return;
  }
  const feed = kotakMonitorDeps.feed();
  const live = feed?.state.status === "live";
  if (live) {
    if (s.downAlerted && s.downSince != null) {
      const mins = Math.max(1, Math.round((now - s.downSince) / 60_000));
      await kotakMonitorDeps.send(`Kotak feed back at ${istClock(now)} IST, after about ${mins} min down.`);
    }
    s.downSince = null;
    s.downAlerted = false;
    return;
  }
  s.downSince ??= now;
  if (s.downAlerted || now - s.downSince <= FEED_DOWN_ALERT_MS) return;
  s.downAlerted = true;
  const why = feed ? `${feed.state.status}${feed.state.detail ? ` - ${feed.state.detail}` : ""}` : "no feed in this process";
  await kotakMonitorDeps.send(
    `Kotak feed DOWN since ${istClock(s.downSince)} IST (${why}). Open positions are priced from Kotak's REST ` +
      `quotes meanwhile; new entries wait for the feed. You will get a line when it is back.`
  );
}

async function readyMessage(now: number, date: string): Promise<string> {
  const lines = [`Kotak desk ready check, ${istClock(now)} IST:`];

  const feed = kotakMonitorDeps.feed();
  if (!feed) lines.push("Feed: not made in this process.");
  else {
    const pricedToday = feed.snapshot.filter((q) => istParts(q.ts).date === date).length;
    lines.push(
      `Feed: ${feed.state.status}${feed.state.detail ? ` (${feed.state.detail})` : ""}, ` +
        `${feed.state.subscribed} stocks subscribed, ${pricedToday} priced today` +
        (feed.state.unresolved.length ? `, ${feed.state.unresolved.length} not in Kotak's list` : "")
    );
  }

  const book = kotakMonitorDeps.book();
  lines.push(
    book
      ? `Option book: ${book.stocks} stocks, ${book.subscribed} contracts subscribed` +
          (book.capped ? `, ${book.capped} REFUSED at the limit` : "")
      : "Option book: not loaded yet (it loads on the first option price)."
  );

  const report = await kotakMonitorDeps.report().catch(() => null);
  if (!report) lines.push("Levels: NO report on disk.");
  else {
    lines.push(
      `Levels: from ${report.basedOn}, for ${report.computedFor}` +
        (report.computedFor !== date ? ` - NOT today (${date})` : "") +
        `; ${report.stats.qualified} stocks qualified, ${report.stats.oiLevelsFound} OI levels`
    );
  }

  const engines = await kotakMonitorDeps.engines().catch(() => [] as EngineSnapshot[]);
  if (engines.length === 0) lines.push("Strategies: none running.");
  for (const e of engines) {
    const warm = e.watching > 0 ? `, EMA ready ${e.emaReady}/${e.watching}` : "";
    const problem = e.status === "running" && e.watching > 0 && e.emaReady < e.watching ? " - warm-up incomplete" : "";
    lines.push(`${e.strategyName}: ${e.status}${warm}${problem}${e.status !== "running" && e.detail ? ` (${e.detail})` : ""}`);
  }

  const desk = await kotakMonitorDeps.desk().catch(() => null);
  if (desk) {
    lines.push(
      `Kotak live desk: ${desk.mode === "live" ? "LIVE" : "paper"}` +
        (desk.allowed ? "" : " (KOTAK_LIVE_ALLOWED off)") +
        (desk.halted ? `, HALTED - ${desk.halted}` : "") +
        `, max ${desk.maxOpen} open`
    );
  }
  return lines.join("\n");
}

/** The alert for tonight's scan, null when it is fine, "wait" while it is still running. */
async function scanVerdict(date: string, minutes: number): Promise<string | null | "wait"> {
  if (kotakMonitorDeps.scanRunning()) {
    if (minutes < SCAN_GIVE_UP_MIN) return "wait";
    return `Kotak: tonight's scan is still running at ${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")} IST. Check the app log for [eod].`;
  }
  const report = await kotakMonitorDeps.report();
  if (!report) return "Kotak: tonight's scan check - no report on disk. Tomorrow's strategies have no levels; check the app log for [eod].";
  if (report.basedOn !== date) {
    return (
      `Kotak: tonight's scan did not write a report for ${date} - the latest is from ${report.basedOn}. ` +
      `Tomorrow's strategies would trade old levels; check the app log for [eod].`
    );
  }
  if (report.stats.oiLevelsFound === 0) {
    return (
      `Kotak: tonight's scan found 0 OI levels (${report.stats.qualified} stocks qualified, ` +
      `${report.stats.failed.length} failed). Kotak's OI quotes may have failed; check the app log for [eod].`
    );
  }
  return null;
}

// ------------------------------------------------------------------ helpers

async function guard(what: string, work: () => Promise<void>): Promise<void> {
  try {
    await work();
  } catch (err) {
    console.warn(`[kotak-monitor] ${what} failed: ${err instanceof Error ? err.message : String(err)}`);
  }
}

function rememberedFile(): string {
  return path.resolve(process.cwd(), RUNTIME_DIR, "kotak", "monitor.json");
}

async function loadRemembered(): Promise<Remembered> {
  const s = state();
  if (s.remembered) return s.remembered;
  let stored: Partial<Remembered> = {};
  try {
    stored = JSON.parse(await readFile(rememberedFile(), "utf8")) as Partial<Remembered>;
  } catch {
    // first run
  }
  s.remembered = {
    readyFor: stored.readyFor ?? null,
    scanCheckedFor: stored.scanCheckedFor ?? null,
    capAlertedFor: stored.capAlertedFor ?? null,
  };
  return s.remembered;
}

async function saveRemembered(remembered: Remembered): Promise<void> {
  try {
    await mkdir(path.dirname(rememberedFile()), { recursive: true });
    await writeFile(rememberedFile(), JSON.stringify(remembered, null, 2));
  } catch (err) {
    console.warn(`[kotak-monitor] could not save ${rememberedFile()}: ${err instanceof Error ? err.message : String(err)}`);
  }
}

function istParts(ms: number): { date: string; minutes: number } {
  const ist = new Date(ms + IST_OFFSET_MS);
  return { date: ist.toISOString().slice(0, 10), minutes: ist.getUTCHours() * 60 + ist.getUTCMinutes() };
}

function istClock(ms: number): string {
  return new Date(ms + IST_OFFSET_MS).toISOString().slice(11, 16);
}
