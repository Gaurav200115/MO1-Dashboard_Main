import { readFile } from "node:fs/promises";
import path from "node:path";
import { dailyCandles, minuteCandles, quarterHourCandles, type Candle } from "@/lib/kite/history";
import { liveStartBusy } from "@/lib/liveStart";
import { dataSessionReady, noSessionDetail } from "@/lib/marketData";
import { readSeries } from "@/lib/sector/store";
import type { SectorSeries } from "@/lib/sector/types";
import { effectiveSector } from "@/lib/sectors";
import { isTradingDay } from "@/lib/strategy/expiryRoll";
import { istClock, istDate, istMinutes } from "@/lib/strategy/ist";
import type { CompanySummary, DeskIndex } from "@/lib/types";
import { fetchNews } from "./news";
import { follow, newPick, nextStart } from "./record";
import { chooseSectors } from "./sectors";
import { monthReturn, mostTradedPrice, readSetup, stopUnder, weeklyPivots, type PivotsFor, type Setup } from "./setup";
import { loadDay, loadPicks, saveDay, savePicks } from "./store";
import { SWING_RULE, type SwingDay, type SwingList, type SwingNews, type SwingPick, type SwingReply, type SwingSector, type SwingStock } from "./types";

/**
 * Keeps the Swing list current: one pass over the week's sectors' stocks after each 15-minute close
 * in market hours, and one after a start or when the sector index gets a new session. The same
 * pass brings the record of every stock that has been on it up to date (record.ts).
 *
 * Reads only. It takes one candle request at a time at background priority, waits while the live
 * desk is starting its day, and nothing on the desk reads its result.
 */

const CANDLE_MS = SWING_RULE.candleMinutes * 60_000;
const TICK_MS = 20_000;
/** The broker needs a moment to finish a candle. */
const SETTLE_MS = 45_000;
const RETRY_MS = 5 * 60_000;
const NEWS_TTL_MS = 60 * 60_000;
const FIRST_CLOSE_MIN = 9 * 60 + 30;
/** One pass past 15:30, for closing-auction trades printed after it. */
const LAST_CLOSE_MIN = 15 * 60 + 45;

export interface SwingDeps {
  now: () => number;
  ready: () => Promise<boolean>;
  busy: () => boolean;
  sleep: (ms: number) => Promise<void>;
  companies: () => Promise<CompanySummary[]>;
  series: () => Promise<SectorSeries | null>;
  candles: (symbol: string) => Promise<Candle[]>;
  daily: (symbol: string) => Promise<Candle[]>;
  minutes: (symbol: string) => Promise<Candle[]>;
  news: (symbol: string, name: string) => Promise<SwingNews[]>;
  save: (day: SwingDay) => Promise<void>;
  load: () => Promise<SwingDay | null>;
  savePicks: (picks: SwingPick[]) => Promise<void>;
  loadPicks: () => Promise<SwingPick[]>;
}

interface State {
  day: SwingDay | null;
  /** The record; null until it has been read from the database. */
  picks: SwingPick[] | null;
  /** What the shown list was made from: the 15-minute close and the sector index's last session. */
  key: string | null;
  restored: boolean;
  scanning: boolean;
  detail: string | null;
  retryAt: number;
  pivots: Map<string, { date: string; pivotsFor: PivotsFor }>;
  mostTraded: Map<string, number>;
  news: Map<string, { at: number; stories: SwingNews[] }>;
  timer: NodeJS.Timeout | null;
}

const ref = globalThis as typeof globalThis & { __swing?: State; __swingDeps?: SwingDeps };

function state(): State {
  return (ref.__swing ??= {
    day: null,
    picks: null,
    key: null,
    restored: false,
    scanning: false,
    detail: null,
    retryAt: 0,
    pivots: new Map(),
    mostTraded: new Map(),
    news: new Map(),
    timer: null,
  });
}

/** Replaceable for tests. */
export const swingDeps: SwingDeps = (ref.__swingDeps ??= {
  now: () => Date.now(),
  ready: dataSessionReady,
  busy: () => liveStartBusy(),
  sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  companies: async () => {
    const file = path.join(process.cwd(), "public", "data", "index.json");
    return (JSON.parse(await readFile(file, "utf8")) as DeskIndex).companies;
  },
  series: readSeries,
  candles: (symbol) => quarterHourCandles(symbol, { background: true }),
  daily: (symbol) => dailyCandles(symbol, { background: true }),
  minutes: (symbol) => minuteCandles(symbol, { background: true }),
  news: fetchNews,
  save: saveDay,
  load: () => loadDay(),
  savePicks,
  loadPicks,
});

/** Forgets everything (tests). */
export function resetSwing(): void {
  if (ref.__swing?.timer) clearInterval(ref.__swing.timer);
  ref.__swing = undefined;
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** The latest 15-minute close to read up to: today's from 09:30, else the last trading day's final one. */
export function latestClose(now: number): number {
  const settled = now - SETTLE_MS;
  const midnight = (day: string) => Date.parse(`${day}T00:00:00+05:30`);
  let day = istDate(settled);
  if (isTradingDay(day) && istMinutes(settled) >= FIRST_CLOSE_MIN) {
    const minutes = Math.min(LAST_CLOSE_MIN, Math.floor(istMinutes(settled) / 15) * 15);
    return midnight(day) + minutes * 60_000;
  }
  do {
    day = new Date(Date.parse(`${day}T00:00:00Z`) - 86_400_000).toISOString().slice(0, 10);
  } while (!isTradingDay(day));
  return midnight(day) + LAST_CLOSE_MIN * 60_000;
}

async function pivotsOf(symbol: string, today: string): Promise<PivotsFor> {
  const { pivots } = state();
  const hit = pivots.get(symbol);
  if (hit?.date === today) return hit.pivotsFor;
  const pivotsFor = weeklyPivots(await swingDeps.daily(symbol));
  pivots.set(symbol, { date: today, pivotsFor });
  return pivotsFor;
}

/** Measured once per cross, over 1-minute candles from the range's start to the crossing close. */
async function mostTradedOf(symbol: string, candles: Candle[], setup: Setup): Promise<number | null> {
  const cross = setup.fresh;
  if (!cross) return null;
  const { mostTraded } = state();
  const at = candles[cross.index];
  const key = `${symbol}:${at.t}`;
  const hit = mostTraded.get(key);
  if (hit != null) return hit;
  const from = candles[cross.profileFrom].t;
  const minutes = (await swingDeps.minutes(symbol)).filter((m) => m.t >= from && m.t < at.t + CANDLE_MS);
  const price = mostTradedPrice(minutes, at.c);
  if (price != null) mostTraded.set(key, price);
  return price;
}

async function newsOf(symbol: string, name: string): Promise<{ news: SwingNews[]; newsFailed: boolean }> {
  const { news } = state();
  const hit = news.get(symbol);
  if (hit && swingDeps.now() - hit.at < NEWS_TTL_MS) return { news: hit.stories, newsFailed: false };
  try {
    const stories = await swingDeps.news(symbol, name);
    news.set(symbol, { at: swingDeps.now(), stories });
    return { news: stories, newsFailed: false };
  } catch (err) {
    console.warn(`[swing] news for ${symbol}: ${message(err)}`);
    return { news: hit?.stories ?? [], newsFailed: !hit };
  }
}

/** A stock's finished 15-minute candles, read once a pass. */
type Read = Map<string, Candle[]>;

async function candlesOf(symbol: string, asOf: number, read: Read): Promise<Candle[]> {
  let candles = read.get(symbol);
  if (!candles) {
    candles = (await swingDeps.candles(symbol)).filter((c) => c.t + CANDLE_MS <= asOf);
    if (candles.length === 0) throw new Error("no 15-minute candles");
    read.set(symbol, candles);
  }
  return candles;
}

async function readStock(company: CompanySummary, asOf: number, today: string, read: Read) {
  const { symbol, name } = company;
  const candles = await candlesOf(symbol, asOf, read);
  const pivotsFor = await pivotsOf(symbol, today);
  const setup = readSetup(candles, pivotsFor);
  const session = setup.sessions[setup.sessions.length - 1];
  const pivots = pivotsFor(session);
  const cross = setup.fresh;
  if (!cross || !pivots) return { session, inRange: setup.inRange, stock: null };

  let mostTraded: number | null = null;
  try {
    mostTraded = await mostTradedOf(symbol, candles, setup);
  } catch (err) {
    console.warn(`[swing] 1-minute candles for ${symbol}: ${message(err)}`);
  }
  const close = candles[candles.length - 1].c;
  // The stop of the record it is on, so the card and the record never show two.
  const held = state().picks?.filter((p) => p.symbol === symbol && !p.sold).sort((a, b) => a.startedAt - b.startedAt).pop();
  const stock: SwingStock = {
    symbol,
    name,
    close,
    crossedAt: candles[cross.index].t + CANDLE_MS,
    crossedSessionsAgo: setup.sessions.length - 1 - cross.session,
    rangeFrom: istDate(candles[setup.rangeFrom].t),
    rangeSessions: setup.rangeSessions,
    low: pivots.s1,
    high: pivots.r2,
    mostTraded,
    stop: held?.stop ?? stopUnder(pivots, close),
    monthReturnPct: monthReturn(candles, setup),
    ...(await newsOf(symbol, name)),
  };
  return { session, inRange: setup.inRange, stock };
}

/** One pass. Throws when there is nothing to rank or most stocks could not be read. */
async function scan(series: SectorSeries | null, asOf: number, candles: Read): Promise<SwingList> {
  const choice = series && chooseSectors(series, istDate(asOf));
  if (!choice) throw new Error("the sector ranking is not built yet");
  const companies = await swingDeps.companies();
  const today = istDate(swingDeps.now());

  const sectors: SwingSector[] = [];
  const unread: string[] = [];
  let session = "";
  let read = 0;
  for (const chosen of choice.sectors) {
    const sector: SwingSector = { ...chosen, read: 0, inRange: 0, stocks: [] };
    for (const company of companies.filter((c) => effectiveSector(c) === chosen.sector)) {
      while (swingDeps.busy()) await swingDeps.sleep(5_000);
      try {
        const result = await readStock(company, asOf, today, candles);
        sector.read += 1;
        if (result.inRange) sector.inRange += 1;
        if (result.stock) sector.stocks.push(result.stock);
        if (result.session > session) session = result.session;
      } catch (err) {
        unread.push(company.symbol);
        if (unread.length <= 3) console.warn(`[swing] ${company.symbol}: ${message(err)}`);
      }
    }
    sector.stocks.sort((a, b) => b.crossedAt - a.crossedAt || a.symbol.localeCompare(b.symbol));
    read += sector.read;
    sectors.push(sector);
  }
  if (read <= unread.length) throw new Error(`only ${read} of ${read + unread.length} stocks could be read`);
  const { chosenOn, checkedOn, rankedOn } = choice;
  return { session, asOf, scannedAt: swingDeps.now(), sectorsAsOf: chosenOn, checkedOn, rankedOn, sectors, unread };
}

/** The day's record with a new list: a stock already on it keeps the time and price it came in at. */
export function withList(before: SwingDay | null, day: string, list: SwingList): SwingDay {
  const seen = new Map((before?.day === day ? before.seen : []).map((s) => [s.symbol, s]));
  for (const { sector, place, stocks } of list.sectors) {
    for (const { symbol, close } of stocks) {
      const was = seen.get(symbol);
      seen.set(symbol, {
        symbol,
        sector,
        place,
        firstSeenAt: was?.firstSeenAt ?? list.asOf,
        firstClose: was?.firstClose ?? close,
        lastSeenAt: list.asOf,
        lastClose: close,
      });
    }
  }
  return { day, list, seen: [...seen.values()] };
}

/**
 * Starts a record for each stock that is new on the day's list and follows the ones on record. Never
 * throws: the list does not depend on it, and the next pass reads the same candles again.
 */
async function updatePicks(day: SwingDay, candles: Read, startNew: boolean): Promise<void> {
  const s = state();
  try {
    const picks = (s.picks ??= await swingDeps.loadPicks());
    const { asOf, sectors } = day.list;
    const names = new Map((await swingDeps.companies()).map((c) => [c.symbol, c.name]));
    const changed: SwingPick[] = [];

    for (const seen of startNew ? day.seen : []) {
      const { symbol, sector, place } = seen;
      // Seen before the sectors were chosen anew, in one that is no longer among them.
      const from = sectors.find((x) => x.sector === sector);
      if (!from) continue;
      const stock = from.stocks.find((x) => x.symbol === symbol) ?? null;
      const noTrade = from.noTrade ?? false;
      const begin = nextStart(seen, stock, noTrade, picks, asOf);
      if (!begin) continue;
      try {
        const stop = stopUnder((await pivotsOf(symbol, istDate(swingDeps.now())))(istDate(begin.at)), begin.price);
        if (!stop) throw new Error("no second pivot under the start price");
        const facts = stock && { ...stock, stop };
        const name = names.get(symbol) ?? symbol;
        const weekPct = from.weekPct ?? null;
        picks.push(newPick({ symbol, name, sector, place, weekPct, noTrade, startedAt: begin.at, start: begin.price, stop, facts }));
      } catch (err) {
        console.warn(`[swing] no record started for ${symbol}: ${message(err)}`);
      }
    }
    for (const [i, pick] of picks.entries()) {
      if (pick.done) continue;
      while (swingDeps.busy()) await swingDeps.sleep(5_000);
      try {
        picks[i] = follow(pick, await candlesOf(pick.symbol, asOf, candles), asOf);
        changed.push(picks[i]);
      } catch (err) {
        console.warn(`[swing] record of ${pick.symbol}: ${message(err)}`);
      }
    }
    await swingDeps.savePicks(changed);
  } catch (err) {
    console.warn(`[swing] record not updated: ${message(err)}`);
  }
}

/** Scans when there is something new to read. Never throws. */
export async function swingTick(): Promise<void> {
  const s = state();
  if (s.scanning || swingDeps.now() < s.retryAt || swingDeps.busy()) return;
  s.scanning = true;
  try {
    if (!s.restored) {
      s.restored = true;
      // The last stored list shows until the first pass of this process is done.
      s.day = await swingDeps.load().catch((err) => {
        console.warn(`[swing] stored lists: ${message(err)}`);
        return null;
      });
      // Not read: `updatePicks` tries again, and starts nothing until it has.
      s.picks = await swingDeps.loadPicks().catch(() => null);
    }
    const asOf = latestClose(swingDeps.now());
    const series = await swingDeps.series();
    const key = `${asOf}|${series?.meta.to ?? ""}`;
    if (key === s.key) return;
    if (!(await swingDeps.ready())) {
      s.detail = noSessionDetail();
      s.retryAt = swingDeps.now() + RETRY_MS;
      return;
    }

    const started = swingDeps.now();
    const candles: Read = new Map();
    const list = await scan(series, asOf, candles);
    const day = istDate(asOf);
    const next = withList(s.day, day, list);
    s.day = next;
    s.key = key;
    s.detail = null;
    const stocks = list.sectors.reduce((n, sector) => n + sector.stocks.length, 0);
    const read = list.sectors.reduce((n, sector) => n + sector.read, 0);
    console.log(
      `[swing] ${day} ${istClock(asOf).slice(0, 5)}: ${stocks} on the list, ${read} stocks read in ` +
        `${Math.round((swingDeps.now() - started) / 1000)} s${list.unread.length ? `, ${list.unread.length} unread` : ""}`
    );
    // A day's record is what the page showed in its market hours. Once the sectors are checked on
    // that day's own close (the night after, the next morning) the list is the next day's.
    const own = day === istDate(swingDeps.now()) && list.checkedOn! < day;
    if (own) await swingDeps.save(next).catch((err) => console.warn(`[swing] not stored: ${message(err)}`));
    await updatePicks(next, candles, own);
  } catch (err) {
    s.detail = `Last scan failed: ${message(err)}`;
    s.retryAt = swingDeps.now() + RETRY_MS;
    console.warn(`[swing] scan failed: ${message(err)}`);
  } finally {
    s.scanning = false;
  }
}

export function startSwing(): void {
  const s = state();
  if (s.timer) return;
  s.timer = setInterval(() => void swingTick(), TICK_MS);
  s.timer.unref();
}

export function swingReply(): SwingReply {
  const s = state();
  return { day: s.day, scanning: s.scanning, detail: s.detail };
}
