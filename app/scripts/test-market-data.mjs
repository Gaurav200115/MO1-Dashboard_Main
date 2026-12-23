// MARKET_DATA=kite|kotak (Stage 2 of the Kotak move): the switch, and each piece of the desk's
// market data on Kotak - candle history, the option contract list, option premiums from the
// websocket book, the nightly OI read, the feed window and the 08:30 start.
//
//   node scripts/test-market-data.mjs
//
// Kotak itself is stubbed (kotakMarketDeps); nothing here touches the network.
import { existsSync, mkdtempSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

process.env.KITE_RUNTIME_DIR = mkdtempSync(path.join(os.tmpdir(), "market-data-"));
delete process.env.TELEGRAM_BOT_TOKEN;
delete process.env.MARKET_DATA;
Object.assign(process.env, {
  KOTAK_CONSUMER_KEY: "consumer-key-xyz",
  KOTAK_MOBILE: "9876543210",
  KOTAK_UCC: "ABC12",
  KOTAK_MPIN: "654321",
  KOTAK_TOTP_SECRET: "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
});

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const md = await jiti.import(path.join(src, "lib/marketData.ts"));
const market = await jiti.import(path.join(src, "lib/kotak/market.ts"));
const kotakHistory = await jiti.import(path.join(src, "lib/kotak/history.ts"));
const feedMod = await jiti.import(path.join(src, "lib/kotak/feed.ts"));
const { KotakError } = await jiti.import(path.join(src, "lib/kotak/http.ts"));
const history = await jiti.import(path.join(src, "lib/kite/history.ts"));
const options = await jiti.import(path.join(src, "lib/strategy/options.ts"));
const { getFeed } = await jiti.import(path.join(src, "lib/kite/feed.ts"));
const { istDate } = await jiti.import(path.join(src, "lib/strategy/ist.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}
async function rejects(promise) {
  try {
    await promise;
    return null;
  } catch (err) {
    return err;
  }
}
const IST = 5.5 * 3_600_000;
const at = (iso) => Date.parse(iso) - IST; // an IST wall-clock time as epoch ms

// ------------------------------------------------------------ the switch

check("MARKET_DATA unset: Kite", md.marketData(), "kite");
process.env.MARKET_DATA = " Kotak ";
check("MARKET_DATA=Kotak (any case, spaces): Kotak", md.marketData(), "kotak");
process.env.MARKET_DATA = "zerodha";
check("anything else: Kite", md.marketData(), "kite");
process.env.MARKET_DATA = "kotak";

// ------------------------------------------------------------ the window and the morning

check("feed window: 08:55-15:40 IST on trading days", [
  market.kotakMarketWindow(at("2026-12-22T08:54:00Z")),
  market.kotakMarketWindow(at("2026-12-22T08:55:00Z")),
  market.kotakMarketWindow(at("2026-12-22T15:39:00Z")),
  market.kotakMarketWindow(at("2026-12-22T15:40:00Z")),
  market.kotakMarketWindow(at("2026-12-26T10:00:00Z")), // Saturday
  market.kotakMarketWindow(at("2026-12-25T10:00:00Z")), // Christmas, a Friday
], [false, true, true, false, false, false]);
check("morning: from 08:30 IST on a trading day, once", [
  market.morningDue(at("2026-12-22T08:29:00Z"), null),
  market.morningDue(at("2026-12-22T08:30:00Z"), null),
  market.morningDue(at("2026-12-22T14:00:00Z"), "2026-12-22"),
  market.morningDue(at("2026-12-23T08:31:00Z"), "2026-12-22"),
  market.morningDue(at("2026-12-25T09:00:00Z"), null),
], [null, "2026-12-22", null, "2026-12-23", null]);
check("a holiday is not market hours (no reconnect loop on a silent socket)",
  [feedMod.inMarketHours(at("2026-12-25T10:30:00Z")), feedMod.inMarketHours(at("2026-12-24T10:30:00Z"))], [false, true]);

// ------------------------------------------------------------ 5-minute bars stamped with their start

{
  const bar = (iso) => ({ t: at(iso), o: 1, h: 1, l: 1, c: 1, v: 1 });
  const endStamped = [bar("2026-12-21T09:20:00Z"), bar("2026-12-21T15:30:00Z")];
  check("Kotak end-stamped bars move back 5 min", kotakHistory.startStamped(endStamped, 5).map((c) => c.t),
    [at("2026-12-21T09:15:00Z"), at("2026-12-21T15:25:00Z")]);
  const startStampedBars = [bar("2026-12-21T09:15:00Z"), bar("2026-12-21T15:25:00Z")];
  check("start-stamped bars are left alone", kotakHistory.startStamped(startStampedBars, 5), startStampedBars);
  const today = [bar("2026-12-22T09:20:00Z"), bar("2026-12-22T10:00:00Z")];
  check("no 15:30 bar (a session in progress): left alone", kotakHistory.startStamped(today, 5), today);
}

// ------------------------------------------------------------ Kotak stubbed

const day = (offset) => new Date(Date.parse(`${istDate()}T00:00:00Z`) + offset * 86_400_000).toISOString().slice(0, 10);
const NEAR = day(14);
const FAR = day(42);
const kc = (strike, type, expiry, token) => ({ token: String(token), tradingsymbol: `RELIANCE${expiry.replaceAll("-", "")}${strike}${type}`,
  underlying: "RELIANCE", instType: "OPTSTK", type, strike, expiry, lotSize: 500, tickSize: 0.05 });
const master = {
  asOf: istDate(), files: [], unresolved: [],
  equities: { RELIANCE: { token: "2885", tradingsymbol: "RELIANCE-EQ", tickSize: 0.1 } },
  options: [
    kc(1280, "CE", NEAR, 1001), kc(1280, "PE", NEAR, 1002), kc(1300, "CE", NEAR, 1003), kc(1300, "PE", NEAR, 1004),
    kc(1320, "CE", NEAR, 1005), kc(1320, "PE", NEAR, 1006), kc(1300, "CE", FAR, 2003), kc(1300, "PE", FAR, 2004),
  ],
  stats: {},
};

class FakeFeed {
  constructor() { this.watchers = new Map(); this.frames = []; this.listeners = []; this.status = "live"; }
  onTick() { return () => {}; }
  subscribe(fn) { this.listeners.push(fn); return () => {}; }
  state() { return { status: this.status }; }
  setStatus(status) { this.status = status; for (const fn of this.listeners) fn({ type: "state", state: { status } }); }
  snapshot() { return [{ symbol: "RELIANCE", ltp: 1302 }]; }
  watchScrip(key, fn, opts) {
    this.watchers.set(key, fn);
    if (!opts?.defer) this.frames.push(key);
    return () => this.watchers.delete(key);
  }
  flushSubscriptions() {}
  subscribedCount() { return this.watchers.size; }
  tick(token, f) {
    this.watchers.get(`nse_fo|${token}`)?.({ kind: "scrip", key: `nse_fo|${token}`, exchange: "nse_fo", token: String(token), level: 4,
      ltp: f.ltp, open: null, high: null, low: null, close: null, atp: null, volume: f.volume ?? 10, oi: f.oi ?? null,
      lastTradeAt: f.ltt ?? null, updatedAt: null, lastQty: null,
      bid: [{ price: f.bid, qty: 100 }], ask: [{ price: f.ask, qty: 100 }], netChangePct: null }, Date.now());
  }
}

const session = { token: "t", sid: "s", baseUrl: "https://e22", dataCenter: "E22", feedUrl: null, mintedAt: 0, expiresAt: Date.now() + 3_600_000, configHash: "x" };
const calls = { candles: [], quotes: [] };
let loginRefused = false;
let quotesFail = false;
const fakeFeed = new FakeFeed();
Object.assign(market.kotakMarketDeps, {
  withSession: async (work) => {
    if (loginRefused) throw new KotakError("credentials", "Invalid MPIN");
    return work(session);
  },
  session: async () => {
    if (loginRefused) throw new KotakError("credentials", "Invalid MPIN");
    return session;
  },
  master: async () => master,
  candles: async (_s, key, interval, from, to) => {
    calls.candles.push([key, interval, Math.round((to - from) / 86_400_000)]);
    if (interval === "D") return [{ t: at("2026-12-21T00:00:00Z"), o: 1290, h: 1310, l: 1285, c: 1300, v: 9 }];
    return [{ t: at("2026-12-21T09:20:00Z"), o: 1, h: 1, l: 1, c: 1, v: 1 }, { t: at("2026-12-21T15:30:00Z"), o: 2, h: 2, l: 2, c: 2, v: 2 }];
  },
  quotes: async (_s, keys) => {
    calls.quotes.push(keys);
    if (quotesFail) throw new KotakError("server", "quotes down");
    return {
      quotes: new Map(keys.map((k, i) => [k, { key: k, oi: (i + 1) * 1000, ltp: 30 + i, bid: 29.9 + i, ask: 30.1 + i, volume: 7, at: 42 }])),
      failures: [{ keys: ["x"], kind: "rate", message: "slow down" }], calls: 1,
    };
  },
  feed: () => fakeFeed,
});

// History, through the desk's own functions.
{
  const daily = await history.dailyCandles("RELIANCE");
  check("daily candles from Kotak: nse_cm token, 'D', a year", [calls.candles[0], daily.map((c) => c.c)], [["nse_cm|2885", "D", 365], [1300]]);
  await history.dailyCandles("RELIANCE");
  check("...cached like Kite's (no second request)", calls.candles.length, 1);
  const intraday = await history.intradayCandles("RELIANCE");
  check("5-minute from Kotak: '5min', a week, stamped with the bar's start",
    [calls.candles[1], intraday.map((c) => c.t)], [["nse_cm|2885", "5min", 7], [at("2026-12-21T09:15:00Z"), at("2026-12-21T15:25:00Z")]]);
  const unknown = await rejects(history.dailyCandles("NOTLISTED"));
  check("a stock Kotak does not list: a plain error", unknown?.message, "NOTLISTED is not in Kotak's instrument list");
  loginRefused = true;
  const refused = await rejects(history.dailyCandles("TCS"));
  check("a refused Kotak login reads as 'no session' (the engine waits, as for no Kite sign-in)",
    [refused instanceof history.NoSessionError, refused?.message], [true, "Kotak login unavailable - Invalid MPIN"]);
  check("dataSessionReady follows the Kotak login", [await md.dataSessionReady(), md.noSessionDetail().startsWith("Kotak login unavailable")], [false, true]);
  loginRefused = false;
  check("...and is ready once it logs in", await md.dataSessionReady(), true);
}

// Option contracts: resolveAtm picks Kotak's contract.
{
  globalThis.__strategyOptionUniverse = null;
  const inst = await options.resolveAtm("RELIANCE", 1304, "CE");
  check("resolveAtm on Kotak's list: Kotak's symbol and numeric token, the near series",
    [inst.tradingsymbol, inst.token, inst.expiry, inst.lotSize, inst.tickSize], [kc(1300, "CE", NEAR).tradingsymbol, 1003, NEAR, 500, 0.05]);
  check("loadedContract maps it back", options.loadedContract(inst.tradingsymbol)?.underlying, "RELIANCE");

  // Premiums from the book: not priced yet, so the read subscribes and waits for the first tick.
  const seen = [];
  const off = options.onPremiums((q) => seen.push([...q.keys()]));
  const key = options.quoteKey(inst);
  setTimeout(() => fakeFeed.tick(1003, { ltp: 31.5, bid: 31.45, ask: 31.6, ltt: Date.now() - 2000, oi: 750000 }), 30);
  const quotes = await options.fetchPremiums([key], { urgent: true });
  const q = quotes.get(key);
  check("fetchPremiums on Kotak: the websocket price under the desk's key, with Kotak's last-trade time and OI",
    [q?.key, q?.last, q?.bid, q?.ask, q?.oi, q?.lastTradeAt != null], [key, 31.5, 31.45, 31.6, 750000, true]);
  check("the premium observers still see every read", seen, [[key]]);
  const t0 = Date.now();
  const again = await options.fetchPremiums([key, "NFO:NOT-A-CONTRACT"]);
  check("a re-read is immediate; an unknown symbol is simply absent", [again.size, Date.now() - t0 < 200], [1, true]);
  off();
}

// The nightly OI read.
{
  const near = (k, t) => `NFO:${kc(k, t, NEAR).tradingsymbol}`;
  const result = await market.kotakOpenInterest([near(1300, "CE"), near(1300, "PE"), "NFO:UNKNOWN"]);
  check("OI from Kotak's quotes: asked by nse_fo token, answered under the scan's keys",
    [calls.quotes[0], [...result.oiByKey.entries()], result.failedBatches],
    [["nse_fo|1003", "nse_fo|1004"], [[near(1300, "CE"), 1000], [near(1300, "PE"), 2000]], 1]);
}

// The Kotak dry run of the nightly scan (P2): computed on Kotak's data, nothing written.
{
  const job = await jiti.import(path.join(src, "lib/eod/job.ts"));
  calls.quotes.length = 0;
  const result = await job.computeEodReport();
  const r = result.report;
  const stock = r?.stocks.find((s) => s.symbol === "RELIANCE");
  check("computeEodReport on Kotak: the session from Kotak's candles, the one stock with Kotak options scanned",
    [r?.basedOn, r?.stats.withOptions, r?.stats.scanned, stock?.session.close, stock?.expiry, stock?.atmStrike],
    ["2026-12-21", 1, 1, 1300, NEAR, 1300]);
  check("...its chain's OI read from Kotak's quotes by nse_fo token",
    [calls.quotes[0]?.every((k) => k.startsWith("nse_fo|")), stock?.chain.some((row) => row.callOi > 0)], [true, true]);
  check("...and the desk's report is not written", existsSync(path.join(process.env.KITE_RUNTIME_DIR, "eod", "latest.json")), false);
}

// The socket down (2026-12-22): an open position's read falls back to REST quotes; an entry does not.
{
  const inst = await options.resolveAtm("RELIANCE", 1304, "CE");
  const key = options.quoteKey(inst);
  calls.quotes.length = 0;
  fakeFeed.setStatus("reconnecting");
  let t0 = Date.now();
  const entry = await options.fetchPremiums([key], { urgent: true });
  check("socket down: an entry gets no price (REST has no last-trade time) and does not sit out the 1.5 s wait",
    [entry.size, calls.quotes.length, Date.now() - t0 < 500], [0, 0, true]);
  t0 = Date.now();
  const held = await options.fetchPremiums([key]);
  const r = held.get(key);
  check("socket down: a position's read comes from REST quotes, by nse_fo token, no last-trade time",
    [calls.quotes[0], r?.key, r?.last, r?.bid, r?.ask, r?.oi, r?.lastTradeAt, Date.now() - t0 < 500],
    [["nse_fo|1003"], key, 30, 29.9, 30.1, 1000, null, true]);
  quotesFail = true;
  const none = await options.fetchPremiums([key]);
  check("REST failing too: an empty answer, not an error", none.size, 0);
  quotesFail = false;
  fakeFeed.setStatus("live");
  fakeFeed.tick(1003, { ltp: 31.7, bid: 31.65, ask: 31.8, ltt: Date.now() - 1000, oi: 760000 });
  const back = await options.fetchPremiums([key]);
  check("socket back: the book's price again, no REST call", [back.get(key)?.last, calls.quotes.length], [31.7, 2]);
}

// Warm-up failures the engine retries on Kotak (2026-12-22): passing ones only.
{
  const { transientWarmupFailure } = await jiti.import(path.join(src, "lib/strategy/engine.ts"));
  check("retried: a timeout, a server error",
    [transientWarmupFailure("Kotak history timed out"), transientWarmupFailure("Kotak server error 502")], [true, true]);
  check("not retried: no session, too little history, an EMA that cannot warm, nothing wrong",
    [transientWarmupFailure("no Kite session"), transientWarmupFailure("only 12 settled bars, need 21"),
      transientWarmupFailure("EMA did not warm"), transientWarmupFailure("fewer than 14 sessions of history"), transientWarmupFailure(null)],
    [false, false, false, false, false]);
}

// The feed: Kotak's for the desk, down outside the window.
{
  check("getFeed() is the Kotak desk feed", getFeed() === market.kotakDeskFeed(), true);
  let sockets = 0;
  Object.assign(feedMod.kotakFeedDeps, {
    socket: () => { sockets += 1; return { send() {}, close() {} }; },
    now: () => at("2026-12-26T10:00:00Z"), // Saturday
  });
  const st = await market.kotakDeskFeed().ensureStarted();
  check("outside the window: stopped, no socket, no login", [st.status, sockets], ["stopped", 0]);
  check("the Kotak feed says it is Kotak's (the page offers no Kite sign-in)", st.source, "kotak");
  const events = [];
  market.kotakDeskFeed().subscribe((e) => events.push(e.type === "state" ? e.state.status : e.type));
  market.kotakDeskFeed().stop("test");
  check("stop() tells the listeners", events, ["stopped"]);
}

market.resetKotakMarket();
if (failed.length) console.log(failed.map((f) => `FAIL ${f}`).join("\n"));
console.log(`${passed} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
