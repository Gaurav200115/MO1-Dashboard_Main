import type { OptionContract } from "../eod/chain";
import type { Candle } from "../kite/history";
import { isTradingDay } from "../strategy/expiryRoll";
import type { PremiumQuote } from "../strategy/options";
import { missingKotakKeys } from "./config";
import { KotakFeed, kotakQuotesFile } from "./feed";
import { KotakError } from "./http";
import { kotakCandles, startStamped, type KotakInterval } from "./history";
import { istDate, loadKotakMaster, type KotakContract, type KotakMaster } from "./instruments";
import { KotakOptionBook, type BookFeed } from "./optionBook";
import { fetchKotakQuotes } from "./quotes";
import { ensureKotakSession, withKotakSession, type KotakSession } from "./session";

/**
 * Kotak as the desk's market data, when MARKET_DATA=kotak (lib/marketData.ts). Stage 2 of the
 * Kotak Neo move, 2026-12-22.
 *
 *   - The live feed: one Kotak websocket for the desk stocks (the same calls as Kite's feed),
 *     up 08:55-15:40 IST on trading days only - so no login at midnight and no socket at night.
 *   - Option contracts from Kotak's daily contract list; option premiums from the option book on
 *     that same websocket (optionBook.ts), with Kotak's last-trade time for the entry gate.
 *   - Candle history from Kotak's history API; nightly OI from Kotak's quotes (50 a call).
 *   - The morning chain (scan check, then the strategies) at 08:30 IST: Kotak's login needs no
 *     one, so a clock starts the day instead of the Kite sign-in.
 */

const IST_OFFSET_MS = 5.5 * 3_600_000;
const DAY_MS = 86_400_000;
const SCHEDULE_MS = 30_000;
const FEED_FROM_MIN = 8 * 60 + 55;
const FEED_UNTIL_MIN = 15 * 60 + 40;
/** Early enough that the morning check of yesterday's report (~200 history calls) ends before 09:15. */
export const MORNING_MIN = 8 * 60 + 30;
/** How long an entry's first read waits for a contract Kotak has not priced yet. */
const FIRST_TICK_WAIT_MS = 1_500;

export interface KotakMarketDeps {
  withSession: <T>(work: (session: KotakSession) => Promise<T>) => Promise<T>;
  session: () => Promise<KotakSession>;
  master: (session: KotakSession) => Promise<KotakMaster>;
  candles: typeof kotakCandles;
  quotes: typeof fetchKotakQuotes;
  /** The feed the option book listens to: the desk's Kotak feed. */
  feed: () => BookFeed;
  now: () => number;
}

interface MarketState {
  deskFeed: KotakFeed | null;
  master: { date: string; load: Promise<KotakMaster> } | null;
  book: KotakOptionBook | null;
  bookDate: string | null;
  bookLoading: Promise<KotakOptionBook> | null;
  timer: NodeJS.Timeout | null;
  morningDone: string | null;
}

const ref = globalThis as typeof globalThis & { __kotakMarket?: MarketState; __kotakMarketDeps?: KotakMarketDeps };

function state(): MarketState {
  return (ref.__kotakMarket ??= {
    deskFeed: null,
    master: null,
    book: null,
    bookDate: null,
    bookLoading: null,
    timer: null,
    morningDone: null,
  });
}

/** Replaceable for tests. On globalThis, so every copy of this module sees the same one. */
export const kotakMarketDeps: KotakMarketDeps = (ref.__kotakMarketDeps ??= {
  // Market data is authorised by the consumer key; the session only supplies the account's host.
  // A 401/403 there is not a dead session, so it must not trigger a new login (2026-12-22).
  withSession: (work) => withKotakSession(work, { relogin: false }),
  session: () => ensureKotakSession(),
  master: (session) => loadKotakMaster(session),
  candles: kotakCandles,
  quotes: fetchKotakQuotes,
  feed: () => kotakDeskFeed(),
  now: () => Date.now(),
});

/** Forgets the cached contract list, the book and the schedule (tests). */
export function resetKotakMarket(): void {
  const s = state();
  if (s.timer) clearInterval(s.timer);
  s.book?.stop();
  s.deskFeed?.dispose();
  ref.__kotakMarket = undefined;
}

function istParts(now: number): { date: string; minutes: number } {
  const ist = new Date(now + IST_OFFSET_MS);
  return { date: ist.toISOString().slice(0, 10), minutes: ist.getUTCHours() * 60 + ist.getUTCMinutes() };
}

/** The date to start the day for now, or null: a trading day, from 08:30 IST, once a day. */
export function morningDue(now: number, doneDate: string | null): string | null {
  const { date, minutes } = istParts(now);
  return isTradingDay(date) && minutes >= MORNING_MIN && doneDate !== date ? date : null;
}

/** 08:55-15:40 IST on an NSE trading day: when the desk's Kotak socket is up. */
export function kotakMarketWindow(now: number): boolean {
  const { date, minutes } = istParts(now);
  return isTradingDay(date) && minutes >= FEED_FROM_MIN && minutes < FEED_UNTIL_MIN;
}

// ------------------------------------------------------------------- login

/** A refused login or missing keys: no Kotak data until he fixes it, so not worth retrying. */
export function kotakLoginUnavailable(err: unknown): boolean {
  if (err instanceof KotakError) return err.kind === "credentials";
  return missingKotakKeys().length > 0;
}

export async function kotakLoginReady(): Promise<boolean> {
  try {
    await kotakMarketDeps.session();
    return true;
  } catch {
    return false;
  }
}

// ------------------------------------------------------------- the desk feed

/** The desk feed and today's option book if they exist, without making either (the monitor's read). */
export function kotakMarketParts(): { feed: KotakFeed | null; book: KotakOptionBook | null } {
  const s = state();
  const today = istDate(kotakMarketDeps.now());
  return { feed: s.deskFeed, book: s.book && s.bookDate === today ? s.book : null };
}

/** The desk's Kotak feed (MARKET_DATA=kotak). One per process; up only inside the window. */
export function kotakDeskFeed(): KotakFeed {
  const s = state();
  s.deskFeed ??= new KotakFeed({ quotesFile: kotakQuotesFile(), log: "[kotak-feed]", activeWindow: kotakMarketWindow });
  return s.deskFeed;
}

/**
 * Keeps the desk's Kotak feed and option book to the market window, and starts the day's chain
 * once each trading morning. `onMorning` is the daily startup (lib/startup.ts).
 */
export function startKotakMarket(onMorning: () => void): void {
  const s = state();
  if (s.timer) return;
  const booted = istParts(kotakMarketDeps.now());
  // A boot after 08:30 has just run the chain itself (instrumentation's boot kick).
  if (booted.minutes >= MORNING_MIN) s.morningDone = booted.date;

  const step = () => {
    const now = kotakMarketDeps.now();
    const feed = kotakDeskFeed();
    if (kotakMarketWindow(now)) {
      if (feed.state().status === "stopped") {
        void feed.ensureStarted().then((st) => {
          console.log(`[kotak-feed] ${st.status}${st.detail ? ` - ${st.detail}` : ""}`);
          if (st.status !== "no-session" && st.status !== "unconfigured") {
            void kotakBook().catch((err) => console.warn(`[kotak-feed] option book: ${message(err)}`));
          }
        });
      }
    } else if (feed.state().status !== "stopped") {
      feed.stop("Outside market hours - the Kotak feed runs 08:55-15:40 IST on trading days");
    }

    const due = morningDue(now, s.morningDone);
    if (due) {
      s.morningDone = due;
      console.log("[kotak-market] 08:30 IST - starting the day (Kotak login, report check, strategies)");
      onMorning();
    }
  };
  s.timer = setInterval(step, SCHEDULE_MS);
  s.timer.unref();
  step();
  console.log("[kotak-market] market data from Kotak - feed 08:55-15:40 IST, day starts 08:30 IST on trading days");
}

// ---------------------------------------------------------- contract list

/** Today's Kotak contract list, held in memory (the cached file is ~13 MB of JSON). */
export async function todaysKotakMaster(session: KotakSession): Promise<KotakMaster> {
  const s = state();
  const today = istDate(kotakMarketDeps.now());
  if (s.master && s.master.date === today) return s.master.load;
  const load = kotakMarketDeps.master(session);
  s.master = { date: today, load };
  load.catch(() => {
    if (s.master?.load === load) s.master = null;
  });
  return load;
}

/** The desk's option contracts from Kotak, in the shape Kite's dump is read into (eod/chain.ts). */
export async function kotakOptionUniverse(): Promise<Map<string, OptionContract[]>> {
  const master = await kotakMarketDeps.withSession((session) => todaysKotakMaster(session));
  const byUnderlying = new Map<string, OptionContract[]>();
  for (const c of master.options) {
    const contract: OptionContract = {
      tradingsymbol: c.tradingsymbol,
      strike: c.strike,
      type: c.type,
      expiry: c.expiry,
      lotSize: c.lotSize,
      tickSize: c.tickSize,
      token: Number(c.token),
    };
    const list = byUnderlying.get(c.underlying);
    if (list) list.push(contract);
    else byUnderlying.set(c.underlying, [contract]);
  }
  return byUnderlying;
}

// --------------------------------------------------------------- premiums

/** The option book on the desk's Kotak feed, rebuilt each trading day on that day's contracts. */
export async function kotakBook(): Promise<KotakOptionBook> {
  const s = state();
  const today = istDate(kotakMarketDeps.now());
  if (s.book && s.bookDate === today) return s.book;
  if (s.bookLoading) return s.bookLoading;
  s.bookLoading = (async () => {
    const master = await kotakMarketDeps.withSession((session) => todaysKotakMaster(session));
    s.book?.stop();
    const feed = kotakMarketDeps.feed();
    const book = new KotakOptionBook(feed, kotakMarketDeps.now);
    book.load(master, today);
    for (const quote of feed.snapshot?.() ?? []) book.onSpot(quote.symbol, quote.ltp);
    book.start();
    s.book = book;
    s.bookDate = today;
    console.log(`[kotak-feed] option book on - ${book.stats().stocks} stocks`);
    return book;
  })().finally(() => {
    s.bookLoading = null;
  });
  return s.bookLoading;
}

/**
 * Premiums for the desk's quote keys ("NFO:<Kotak trading symbol>"), from the option book.
 * A contract the book is not holding yet is subscribed and given 1.5 s for its first price;
 * one still unpriced is left out, as Kite's /quote leaves out what it cannot price.
 *
 * Anything the book cannot price (the socket down or reconnecting, a contract past the
 * subscription limit) is read from Kotak's REST quotes instead (2026-12-22), so an open
 * position's stop and target keep being checked. Not for an entry (`entry`): REST quotes carry
 * no last-trade time, which the entry's book check needs - an entry the socket cannot price is
 * skipped, as before.
 */
export async function kotakPremiums(keys: string[], opts?: { entry?: boolean }): Promise<Map<string, PremiumQuote>> {
  const book = await kotakBook();
  const wanted = new Map<string, KotakContract>();
  for (const key of new Set(keys)) {
    const contract = book.findBySymbol(key.startsWith("NFO:") ? key.slice(4) : key);
    if (contract) wanted.set(key, contract);
  }
  const out = await book.premiums(wanted, FIRST_TICK_WAIT_MS);
  if (opts?.entry) return out;
  const missing = [...wanted].filter(([key]) => !out.has(key));
  if (missing.length === 0) return out;
  try {
    const restKeyOf = new Map<string, string>(missing.map(([key, c]) => [`nse_fo|${c.token}`, key]));
    const result = await kotakMarketDeps.withSession((session) => kotakMarketDeps.quotes(session, [...restKeyOf.keys()]));
    for (const [restKey, quote] of result.quotes) {
      const key = restKeyOf.get(restKey);
      if (!key || quote.ltp == null || !(quote.ltp > 0)) continue;
      out.set(key, {
        key,
        last: quote.ltp,
        bid: quote.bid != null && quote.bid > 0 ? quote.bid : null,
        ask: quote.ask != null && quote.ask > 0 ? quote.ask : null,
        oi: quote.oi,
        volume: quote.volume,
        lastTradeAt: null,
        at: quote.at,
      });
    }
  } catch (err) {
    // What the book had still goes back; the next read tries again.
    console.warn(`[kotak-feed] REST quotes for ${missing.length} unpriced contract(s) failed: ${message(err)}`);
  }
  return out;
}

// ------------------------------------------------------- open interest (EOD)

/** Nightly OI for the scan's keys ("NFO:<symbol>"), from Kotak's quotes - 50 contracts a call. */
export async function kotakOpenInterest(keys: string[]): Promise<{ oiByKey: Map<string, number>; failedBatches: number }> {
  return kotakMarketDeps.withSession(async (session) => {
    const master = await todaysKotakMaster(session);
    const bySymbol = new Map(master.options.map((c) => [c.tradingsymbol, c] as const));
    const deskKeyOf = new Map<string, string>();
    for (const key of keys) {
      const contract = bySymbol.get(key.startsWith("NFO:") ? key.slice(4) : key);
      if (contract) deskKeyOf.set(`nse_fo|${contract.token}`, key);
    }
    const result = await kotakMarketDeps.quotes(session, [...deskKeyOf.keys()]);
    const oiByKey = new Map<string, number>();
    for (const [feedKey, quote] of result.quotes) {
      const key = deskKeyOf.get(feedKey);
      if (key) oiByKey.set(key, quote.oi ?? 0);
    }
    return { oiByKey, failedBatches: result.failures.length };
  });
}

// ----------------------------------------------------------------- history

/** Kite's names for the series the desk reads: Kotak's name, days back, and a bar's minutes. */
const SERIES: Record<"day" | "minute" | "5minute" | "15minute", { interval: KotakInterval; days: number; minutes: number | null }> = {
  day: { interval: "D", days: 365, minutes: null },
  minute: { interval: "1min", days: 25, minutes: 1 },
  "5minute": { interval: "5min", days: 7, minutes: 5 },
  "15minute": { interval: "15min", days: 59, minutes: 15 },
};

/**
 * A desk stock's candles from Kotak: a year of daily or a week of 5-minute, oldest first - what
 * Kite's loadSeries returns - and the Swing scan's 15-minute and 1-minute. Intraday bars are
 * stamped with their start, as Kite's are.
 */
export async function kotakSeries(
  symbol: string,
  interval: keyof typeof SERIES,
  opts?: { background?: boolean }
): Promise<Candle[]> {
  return kotakMarketDeps.withSession(async (session) => {
    const master = await todaysKotakMaster(session);
    const equity = master.equities[symbol];
    if (!equity) throw new Error(`${symbol} is not in Kotak's instrument list`);
    const now = kotakMarketDeps.now();
    const series = SERIES[interval];
    const candles = await kotakMarketDeps.candles(
      session,
      `nse_cm|${equity.token}`,
      series.interval,
      now - series.days * DAY_MS,
      now,
      { background: opts?.background }
    );
    return series.minutes == null ? candles : startStamped(candles, series.minutes);
  });
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}
