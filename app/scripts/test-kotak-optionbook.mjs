// Kotak option premiums on the websocket (Stage 2): the feed's batched subscriptions, the
// option book's ATM windows, holds and waits, and the shadow's Kite-vs-Kotak option comparison.
//
//   node scripts/test-kotak-optionbook.mjs
import { mkdtempSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

process.env.KITE_RUNTIME_DIR = mkdtempSync(path.join(os.tmpdir(), "kotak-book-"));
delete process.env.TELEGRAM_BOT_TOKEN;
Object.assign(process.env, {
  KOTAK_CONSUMER_KEY: "consumer-key-xyz",
  KOTAK_MOBILE: "9876543210",
  KOTAK_UCC: "ABC12",
  KOTAK_MPIN: "654321",
  KOTAK_TOTP_SECRET: "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
});

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const feedMod = await jiti.import(path.join(src, "lib/kotak/feed.ts"));
const bookMod = await jiti.import(path.join(src, "lib/kotak/optionBook.ts"));
const shadowMod = await jiti.import(path.join(src, "lib/kotak/feedShadow.ts"));
const { istDate } = await jiti.import(path.join(src, "lib/strategy/ist.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ------------------------------------------------------------ the feed: batched subscriptions

class FakeSocket {
  constructor(url) { this.url = url; this.sent = []; FakeSocket.all.push(this); }
  send(data) { this.sent.push(JSON.parse(data)); }
  close() { this.closed = true; }
  open() { this.onopen?.({}); }
  text(obj) { this.onmessage?.({ data: JSON.stringify(obj) }); }
  binary(bytes) { this.onmessage?.({ data: bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) }); }
  shut() { this.onclose?.({ code: 1006 }); }
}
FakeSocket.all = [];

function marketPicture(f) {
  const rows = [...(f.bids ?? []), ...(f.asks ?? [])];
  const size = 144 + rows.length * 16;
  const b = new ArrayBuffer(size);
  const v = new DataView(b);
  v.setUint16(0, size, true); v.setUint16(2, 7208, true); v.setInt8(4, f.exchange ?? 2); v.setUint8(5, 4);
  v.setUint32(9, f.token, true);
  v.setBigInt64(29, BigInt(f.volume ?? 0), true);
  v.setBigInt64(37, BigInt(f.ltt ?? 0), true);
  v.setUint32(69, f.ltp, true);
  v.setUint32(89, (f.bids ?? []).length, true);
  v.setUint32(93, (f.asks ?? []).length, true);
  v.setUint32(103, f.oi ?? 0, true);
  let o = 144;
  for (const [qty, price] of rows) { v.setBigInt64(o, BigInt(qty), true); v.setInt32(o + 8, price, true); o += 16; }
  return new Uint8Array(b);
}

let clock = Date.parse("2026-12-22T05:00:00Z"); // 10:30 IST
Object.assign(feedMod.kotakFeedDeps, {
  socket: (url) => new FakeSocket(url),
  session: async () => ({ token: "t", sid: "s", baseUrl: "https://e22", dataCenter: "E22", feedUrl: null,
    mintedAt: clock, expiresAt: clock + 3_600_000, configHash: "x" }),
  dropSession: async () => {},
  equities: async () => ({ bySymbol: new Map([["RELIANCE", "2885"]]), unresolved: [] }),
  now: () => clock,
});

{
  const feed = new feedMod.KotakFeed({ quotesFile: null, log: "[test]" });
  // Watched before the socket is up: nothing sent now, all of it in the post-auth subscribe.
  const early = [];
  feed.watchScrip("nse_fo|1", (t, at) => early.push([t.ltp, at]), { defer: true });
  feed.flushSubscriptions();
  await feed.ensureStarted();
  const sock = FakeSocket.all.at(-1);
  sock.open();
  sock.text({ message_code: 1117, exchanges: { nse_cm: { divider: 100 }, nse_fo: { divider: 100 } } });
  check("watched before auth: subscribed with the desk stocks after it", sock.sent.slice(1).map((f) => f.inputtoken), ["nse_cm|2885,nse_fo|1"]);

  const sentBefore = sock.sent.length;
  const offs = ["nse_fo|2", "nse_fo|3", "nse_fo|4"].map((k) => feed.watchScrip(k, () => {}, { defer: true }));
  check("deferred watches send nothing yet", sock.sent.length, sentBefore);
  feed.flushSubscriptions();
  check("...then one frame for all three", sock.sent.slice(sentBefore), [{ event: "subscribeScrips", inputtoken: "nse_fo|2,nse_fo|3,nse_fo|4" }]);
  check("subscribed count: desk stocks + watched contracts", feed.subscribedCount(), 5);

  const mark = sock.sent.length;
  offs[0]({ defer: true }); // unsubscribe 2
  const off5 = feed.watchScrip("nse_fo|5", () => {}, { defer: true });
  off5({ defer: true }); // watched and dropped before a flush: Kotak never hears of 5
  offs[1]({ defer: true });
  feed.watchScrip("nse_fo|3", () => {}, { defer: true }); // dropped and back before a flush: still subscribed
  feed.flushSubscriptions();
  check("a flush sends only the net change", sock.sent.slice(mark), [{ event: "unsubscribeScrips", inputtoken: "nse_fo|2" }]);

  sock.binary(marketPicture({ token: 1, ltp: 2845, ltt: 1766397601, bids: [[100, 2840]], asks: [[50, 2855]] }));
  check("a watcher gets the raw Kotak tick and its arrival time", early, [[28.45, clock]]);

  const tape = [];
  const stop = feed.watch(77, (t) => tape.push(t.last_price));
  check("the tick tape's watch() still subscribes at once", sock.sent.at(-1), { event: "subscribeScrips", inputtoken: "nse_fo|77" });
  sock.binary(marketPicture({ token: 77, ltp: 1000 }));
  stop();
  check("...and gets Kite-shaped ticks, unsubscribes at once", [tape, sock.sent.at(-1).event], [[10], "unsubscribeScrips"]);
  feed.dispose();
}

// ------------------------------------------------------------ the book against a fake feed

class FakeFeed {
  constructor() { this.frames = []; this.watchers = new Map(); this.tickL = new Set(); this.stateL = new Set(); this.sub = []; this.unsub = []; this.extra = 0; this.status = "live"; }
  onTick(l) { this.tickL.add(l); return () => this.tickL.delete(l); }
  subscribe(l) { this.stateL.add(l); return () => this.stateL.delete(l); }
  watchScrip(key, fn, opts) {
    this.watchers.set(key, fn); this.sub.push(key);
    if (!opts?.defer) this.flushSubscriptions();
    return (o) => { this.watchers.delete(key); this.unsub.push(key); if (!o?.defer) this.flushSubscriptions(); };
  }
  flushSubscriptions() {
    if (this.sub.length || this.unsub.length) this.frames.push({ sub: [...this.sub].sort(), unsub: [...this.unsub].sort() });
    this.sub = []; this.unsub = [];
  }
  subscribedCount() { return this.watchers.size + this.extra; }
  tick(token, f, at = clock) { this.watchers.get(`nse_fo|${token}`)?.(scrip(token, f), at); }
  state() { return { status: this.status }; }
  setStatus(status) { this.status = status; for (const l of this.stateL) l({ type: "state", state: { status } }); }
}

function scrip(token, f) {
  return { kind: "scrip", key: `nse_fo|${token}`, exchange: "nse_fo", token: String(token), level: 4, ltp: f.ltp,
    open: null, high: null, low: null, close: null, atp: null, volume: f.volume ?? 0, oi: f.oi ?? null,
    lastTradeAt: f.ltt ?? null, updatedAt: null, lastQty: null,
    bid: f.bid ? [{ price: f.bid, qty: 100 }] : [], ask: f.ask ? [{ price: f.ask, qty: 100 }] : [], netChangePct: null };
}

const STRIKES = [1260, 1280, 1300, 1320, 1340, 1360];
const tokenOf = (strike, type, jan = false) => strike * 10 + (type === "CE" ? 1 : 2) + (jan ? 100_000 : 0);
const contract = (strike, type, expiry, underlying = "RELIANCE", instType = "OPTSTK") => ({
  token: String(tokenOf(strike, type, expiry > "2027")), tradingsymbol: `${underlying}${expiry}${strike}${type}`, underlying,
  instType, type, strike, expiry, lotSize: 500, tickSize: 0.05,
});
const master = {
  asOf: "2026-12-22", files: [], unresolved: [],
  equities: { RELIANCE: { token: "2885", tradingsymbol: "RELIANCE-EQ", tickSize: 0.1 } },
  // Shuffled on purpose: the ladder must sort its own strikes.
  options: [
    ...[1340, 1260, 1300, 1360, 1280, 1320].flatMap((k) => [contract(k, "CE", "2026-12-29"), contract(k, "PE", "2026-12-29")]),
    ...STRIKES.flatMap((k) => [contract(k, "CE", "2027-01-26"), contract(k, "PE", "2027-01-26")]),
    contract(26000, "CE", "2026-12-29", "NIFTY", "OPTIDX"),
  ],
  stats: {},
};
const keys = (...pairs) => pairs.map(([k, t]) => `nse_fo|${tokenOf(k, t)}`).sort();

{
  const feed = new FakeFeed();
  const book = new bookMod.KotakOptionBook(feed, () => clock);
  book.load(master, "2026-12-22");
  book.start();
  const ladder = book.ladder("RELIANCE");
  check("ladder: the Dec series, strikes sorted", [ladder.expiry, ladder.CE.map((c) => c.strike)], ["2026-12-29", STRIKES]);
  check("index options are listed but get no window", [book.ladder("NIFTY"), book.find({ underlying: "NIFTY", expiry: "2026-12-29", strike: 26000, type: "CE" })?.strike], [null, 26000]);
  const rolled = new bookMod.KotakOptionBook(new FakeFeed(), () => clock);
  rolled.load(master, "2026-12-28");
  check("E-1 (28 Dec): the window is on January's series, as the desk would trade", rolled.ladder("RELIANCE").expiry, "2027-01-26");

  book.onSpot("RELIANCE", 1301);
  book.recentre();
  check("spot 1301: ATM 1300 plus a strike either side, calls and puts, in one frame", feed.frames,
    [{ sub: keys([1280, "CE"], [1280, "PE"], [1300, "CE"], [1300, "PE"], [1320, "CE"], [1320, "PE"]), unsub: [] }]);

  feed.frames = [];
  book.onSpot("RELIANCE", 1311);
  book.recentre();
  check("1311: ATM moves to 1320 - adds 1340, keeps 1280 (two away)", feed.frames, [{ sub: keys([1340, "CE"], [1340, "PE"]), unsub: [] }]);

  feed.frames = [];
  book.onSpot("RELIANCE", 1349);
  book.recentre();
  check("1349: ATM 1340 - adds 1360, lets 1280 go (three away)", feed.frames,
    [{ sub: keys([1360, "CE"], [1360, "PE"]), unsub: keys([1280, "CE"], [1280, "PE"]) }]);

  feed.frames = [];
  book.onSpot("RELIANCE", 1348);
  book.recentre();
  check("a move inside the same ATM sends nothing", feed.frames, []);
  check("stats", book.stats(), { stocks: 1, subscribed: 8, inWindow: 8, held: 0, warm: 0, ticks: 0, recentres: 3, capped: 0 });

  const c1340 = book.find({ underlying: "RELIANCE", expiry: "2026-12-29", strike: 1340, type: "CE" });
  check("no tick yet: no quote", book.quote(c1340), null);
  feed.tick(tokenOf(1340, "CE"), { ltp: 21.5, bid: 21.45, ask: 21.6, volume: 90000, oi: 1200000, ltt: clock - 3000 });
  clock += 5000;
  check("a tick: the desk's premium quote, priced as of the read", book.quote(c1340, "NFO:RELIANCE26DEC1340CE"),
    { key: "NFO:RELIANCE26DEC1340CE", last: 21.5, bid: 21.45, ask: 21.6, oi: 1200000, volume: 90000, lastTradeAt: clock - 8000, at: clock });

  feed.setStatus("reconnecting");
  check("after the socket drops, the old price is not current", book.quote(c1340), null);
  feed.setStatus("live");
  feed.tick(tokenOf(1340, "CE"), { ltp: 21.55, bid: 21.5, ask: 21.6 });
  check("...until Kotak sends it again", book.quote(c1340)?.last, 21.55);

  // Holds: an open position outside the window, and one the window leaves behind.
  feed.frames = [];
  const c1260 = book.find({ underlying: "RELIANCE", expiry: "2026-12-29", strike: 1260, type: "PE" });
  const releaseFar = book.hold(c1260);
  check("hold outside the window subscribes at once", feed.frames, [{ sub: keys([1260, "PE"]), unsub: [] }]);
  const releaseHeld = book.hold(c1340);
  feed.frames = [];
  book.onSpot("RELIANCE", 1262);
  book.recentre();
  check("window back to 1260-1280: the held 1340 call stays, its put goes", feed.frames,
    [{ sub: keys([1260, "CE"], [1280, "CE"], [1280, "PE"]), unsub: keys([1320, "CE"], [1320, "PE"], [1340, "PE"], [1360, "CE"], [1360, "PE"]) }]);
  feed.frames = [];
  releaseHeld();
  releaseHeld(); // twice is once
  check("releasing the hold lets it go", feed.frames, [{ sub: [], unsub: keys([1340, "CE"]) }]);
  feed.frames = [];
  releaseFar();
  check("a hold on a window strike: released, the window keeps it", [feed.frames, book.watching(c1260)], [[], true]);

  // premiums(): one priced within the wait, one never.
  const c1360 = book.find({ underlying: "RELIANCE", expiry: "2026-12-29", strike: 1360, type: "CE" });
  const c1360p = book.find({ underlying: "RELIANCE", expiry: "2026-12-29", strike: 1360, type: "PE" });
  feed.frames = [];
  setTimeout(() => feed.tick(tokenOf(1360, "CE"), { ltp: 9.1, bid: 9, ask: 9.2 }), 20);
  const got = await book.premiums(new Map([["NFO:A", c1360], ["NFO:B", c1360p]]), 120);
  check("premiums(): waits for a first tick, labelled with the caller's key; a silent contract is left out",
    [[...got.keys()], got.get("NFO:A")?.key, got.get("NFO:A")?.last], [["NFO:A"], "NFO:A", 9.1]);
  check("...both subscribed in one frame, and kept after the read", [book.watching(c1360), book.watching(c1360p), feed.frames, book.stats().warm],
    [true, true, [{ sub: keys([1360, "CE"], [1360, "PE"]), unsub: [] }], 2]);
  feed.frames = [];
  clock += 6 * 60_000;
  const again = await book.premiums(new Map([["NFO:A", c1360]]), 120);
  check("a re-read (an open position) is instant: no frame", [again.get("NFO:A")?.last, feed.frames], [9.1, []]);
  clock += 5 * 60_000;
  book.sweepWarm();
  check("11 min on: the put unread for 11 min goes, the call read 5 min ago stays", [feed.frames, book.watching(c1360), book.stats().warm],
    [[{ sub: [], unsub: keys([1360, "PE"]) }], true, 1]);
  feed.frames = [];
  clock += 6 * 60_000;
  book.sweepWarm();
  check("...and goes 10 min after its own last read", [feed.frames, book.stats().warm], [[{ sub: [], unsub: keys([1360, "CE"]) }], 0]);
  book.stop();
  check("stop() lets everything go", [book.stats().subscribed, feed.watchers.size], [0, 0]);
}
{
  const feed = new FakeFeed();
  feed.extra = bookMod.WINDOW_LIMIT;
  const book = new bookMod.KotakOptionBook(feed, () => clock);
  book.load(master, "2026-12-22");
  book.onSpot("RELIANCE", 1301);
  book.recentre();
  const c = book.find({ underlying: "RELIANCE", expiry: "2026-12-29", strike: 1300, type: "CE" });
  const release = book.hold(c);
  check("at 2,800 the window stops growing, but an open position is still held",
    [book.stats().capped, book.stats().subscribed, book.watching(c)], [6, 1, true]);
  release();
}
{
  // The socket down (2026-12-22): premiums() does not sit out the first-tick wait for a feed that is not live.
  const feed = new FakeFeed();
  const book = new bookMod.KotakOptionBook(feed, () => clock);
  book.load(master, "2026-12-22");
  book.start();
  const c = book.find({ underlying: "RELIANCE", expiry: "2026-12-29", strike: 1300, type: "CE" });
  feed.setStatus("reconnecting");
  const t0 = Date.now();
  const whileDown = await book.premiums(new Map([["NFO:X", c]]), 1_000);
  check("socket down: premiums() answers at once, with nothing", [whileDown.size, Date.now() - t0 < 300], [0, true]);
  feed.setStatus("live");
  setTimeout(() => feed.tick(tokenOf(1300, "CE"), { ltp: 12.5, bid: 12.45, ask: 12.55 }), 20);
  const live = await book.premiums(new Map([["NFO:X", c]]), 1_000);
  check("...and waits for the first tick again once live", live.get("NFO:X")?.last, 12.5);
  book.stop();
}
check("premium from tick: no traded price, no quote; an empty side is null",
  [bookMod.premiumFromTick("k", scrip(1, { ltp: 0 }), 1), bookMod.premiumFromTick("k", scrip(1, { ltp: 5 }), 1).bid], [null, null]);
check("nearest strike: a tie takes the lower", bookMod.nearestIndex([{ strike: 100 }, { strike: 110 }], 105), 0);

// ------------------------------------------------------------ the shadow: Kite's reads vs Kotak's book

{
  const feed = new FakeFeed();
  const book = new bookMod.KotakOptionBook(feed, () => clock);
  book.load(master, "2026-12-22");
  book.onSpot("RELIANCE", 1301);
  book.recentre();

  // The desk's Kite contract list, as options.ts caches it.
  globalThis.__strategyOptionUniverse = {
    asOf: istDate(), loadedAt: 42,
    byUnderlying: new Map([["RELIANCE", [1260, 1300, 1320].flatMap((k) => ["CE", "PE"].map((t) => ({
      tradingsymbol: `RELIANCE26DEC${k}${t}`, strike: k, type: t, expiry: "2026-12-29", lotSize: 500, tickSize: 0.05, token: 1,
    })))]]),
  };
  shadowMod.shadowReport(); // creates the shadow's state
  const s = globalThis.__kotakShadow;
  s.book = book;
  s.options = new shadowMod.OptionComparer();
  s.comparer = new shadowMod.ShadowComparer();
  s.date = "2026-12-22";

  feed.tick(tokenOf(1300, "CE"), { ltp: 30, bid: 29.95, ask: 30.05, ltt: clock - 2000, oi: 1_000_000 });
  feed.tick(tokenOf(1320, "CE"), { ltp: 21, bid: 20.9, ask: 21.1, ltt: clock - 9000, oi: 2_000 }); // OI in lots, say
  const kite = (key, last, bid, ask, ltt) => [key, { key, last, bid, ask, oi: 1_000_000, volume: 1, lastTradeAt: ltt, at: clock }];
  shadowMod.observePremiums(new Map([
    kite("NFO:RELIANCE26DEC1300CE", 30, 29.95, 30.05, clock - 2000),   // the same
    kite("NFO:RELIANCE26DEC1320CE", 21.05, 20.9, 21.15, clock - 4000), // last one tick off, ask differs
    kite("NFO:RELIANCE26DEC1300PE", 25, 24.9, 25.1, null),             // watched, no tick from Kotak
    kite("NFO:RELIANCE26DEC1260PE", 5, 4.9, 5.1, null),                // outside the window
    kite("NFO:SOMETHING26DEC10CE", 1, 0.95, 1.05, null),               // not in either list
  ]));
  const o = s.options.result;
  check("compared / not watched / no tick / not listed", [o.reads, o.compared, o.notWatched, o.noTick, o.notListed], [5, 2, 1, 1, 1]);
  check("same last / within a tick / bid / ask", [o.lastSame, o.lastWithinTick, o.bidSame, o.askSame], [1, 2, 2, 1]);
  check("trade times: Kite 2, Kotak 2, same second 1", o.tradeTime, { kite: 2, kotak: 2, within1s: 1 });
  check("OI: same units on one, off by the lot size on the other", o.oi, { both: 2, same: 1, within1pct: 1 });
  check("worst list holds the differing one", o.worst.map((w) => [w.tradingsymbol, w.kite, w.kotak]),
    [["RELIANCE26DEC1320CE", [20.9, 21.15, 21.05], [20.9, 21.1, 21]]]);
  check("the contract outside the window is held from then on", [book.watching(book.find({ underlying: "RELIANCE", expiry: "2026-12-29", strike: 1260, type: "PE" })), s.held.has("RELIANCE26DEC1260PE")], [true, true]);

  const report = shadowMod.shadowReport();
  const lines = shadowMod.describeShadow({ date: "2026-12-22", updatedAt: 0, minutes: { compared: 0, equal: 0, withinTick: 0, worst: [] },
    lead: { matched: 0, kotakFirst: 0, medianMs: null, p10Ms: null, p90Ms: null }, ticks: { kite: 0, kotak: 0 },
    missingOnKotak: [], reconnects: 0, status: "live", options: report.options }).split("\n");
  check("summary: option lines", lines.slice(4), [
    "- option prices, Kite read vs Kotak websocket: 2 compared of 5; last same 50.0% (within a tick 100.0%), bid same 100.0%, ask same 50.0%",
    "- Kotak had no price: 3 (outside the window 1, no tick 1, not in Kotak's list 1); last-trade time on Kite 2, on Kotak 2, same second 1",
    "- option OI on both: 2; same 50.0%, within 1% 50.0%",
    "- option book: 1 stocks, 7 contracts held (window 6, positions 1), 2 ticks, limit hits 0",
  ]);
  for (const held of s.held.values()) held.release();
  s.held.clear();
  s.book = null;
  s.options = null;
}

if (failed.length) console.log(failed.map((f) => `FAIL ${f}`).join("\n"));
console.log(`${passed} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
