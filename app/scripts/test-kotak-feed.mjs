// Kotak's market-data websocket (Stage 2): the binary decoder, the feed against a fake
// socket, and the shadow comparison with Kite.
//
//   node scripts/test-kotak-feed.mjs
//
// The decoder is checked on the worked example in Kotak's own websocket guide (the 54-byte
// mini touch line) and on market-picture packets built here to the guide's byte layout.
import { mkdtempSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

process.env.KITE_RUNTIME_DIR = mkdtempSync(path.join(os.tmpdir(), "kotak-feed-"));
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
const sf = await jiti.import(path.join(src, "lib/kotak/sfeed.ts"));
const feedMod = await jiti.import(path.join(src, "lib/kotak/feed.ts"));
const shadowMod = await jiti.import(path.join(src, "lib/kotak/feedShadow.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}
const near = (a, b) => Math.abs(a - b) < 1e-9;

// ------------------------------------------------------------ the guide's worked example

const hex = (s) => Uint8Array.from(s.trim().split(/\s+/).map((b) => parseInt(b, 16)));
const mini = hex(`36 00 28 1c 01 01 00 07 00 10 2d 00 00 80 26 b4
68 00 00 00 00 40 e2 01 00 32 00 00 00 00 00 00
00 90 dc 01 00 77 00 00 00 b0 05 00 00 01 00 00
00 02 01 00 00 00`);
check("worked example is 54 bytes", mini.byteLength, 54);
{
  const m = sf.decodePacket(mini, new Map([[1, 100]]));
  check("mini: key, level", [m.kind, m.key, m.level], ["scrip", "nse_cm|11536", 1]);
  check("mini: LTP 123456 / 100 = 1234.56", m.ltp, 1234.56);
  check("mini: close used as sent (the guide's quirk)", m.close, 122000);
  check("mini: net change % 119 / 100", m.netChangePct, 1.19);
  check("mini: last trade time, seconds -> ms", m.lastTradeAt, 0x68b42680 * 1000);
  check("mini: last qty", m.lastQty, 50);
}

// ------------------------------------------------------------ market picture, built to the layout

function marketPicture(f) {
  const rows = [...(f.bids ?? []), ...(f.asks ?? [])];
  const size = 144 + rows.length * 16;
  const b = new ArrayBuffer(size);
  const v = new DataView(b);
  v.setUint16(0, size, true);
  v.setUint16(2, 7208, true);
  v.setInt8(4, f.exchange ?? 2);
  v.setUint8(5, f.level ?? 4);
  v.setUint32(9, f.token, true);
  v.setBigInt64(13, 1000n, true);
  v.setBigInt64(21, 2000n, true);
  v.setBigInt64(29, BigInt(f.volume ?? 0), true);
  v.setBigInt64(37, BigInt(f.ltt ?? 0), true);
  v.setBigInt64(45, BigInt(f.lut ?? 0), true);
  v.setUint32(53, f.open ?? 0, true);
  v.setUint32(57, f.close ?? 0, true);
  v.setUint32(61, f.high ?? 0, true);
  v.setUint32(65, f.low ?? 0, true);
  v.setUint32(69, f.ltp, true);
  v.setBigInt64(73, 25n, true);
  v.setUint32(81, f.atp ?? 0, true);
  v.setUint32(89, (f.bids ?? []).length, true);
  v.setUint32(93, (f.asks ?? []).length, true);
  v.setInt32(99, f.pct ?? 0, true);
  v.setUint32(103, f.oi ?? 0, true);
  let o = 144;
  for (const [qty, price] of rows) {
    v.setBigInt64(o, BigInt(qty), true);
    v.setInt32(o + 8, price, true);
    v.setInt32(o + 12, 3, true);
    o += 16;
  }
  return new Uint8Array(b);
}

{
  const p = marketPicture({ token: 41882, level: 4, ltp: 2845, open: 3000, close: 2990, high: 3310, low: 2600, atp: 2900,
    volume: 125000, oi: 4512500, ltt: 1766386800, lut: 1766386801, pct: -485, bids: [[1000, 2840]], asks: [[500, 2855]] });
  const m = sf.decodePacket(p, new Map([[2, 100]]));
  check("picture: key and level", [m.key, m.level], ["nse_fo|41882", 4]);
  check("picture: prices over the divider", [m.ltp, m.open, m.close, m.high, m.low, m.atp], [28.45, 30, 29.9, 33.1, 26, 29]);
  check("picture: volume, OI, times", [m.volume, m.oi, m.lastTradeAt, m.updatedAt], [125000, 4512500, 1766386800000, 1766386801000]);
  check("picture: best bid and offer", [m.bid, m.ask], [[{ qty: 1000, price: 28.4 }], [{ qty: 500, price: 28.55 }]]);
  check("picture: net change %", m.netChangePct, -4.85);

  const depth = marketPicture({ token: 7, level: 8, ltp: 100, bids: [[1, 99], [2, 98]], asks: [[3, 101], [4, 102], [5, 103]] });
  const d = sf.decodePacket(depth, new Map());
  check("depth: rows split into bids then asks", [d.bid.length, d.ask.length, d.ask[2].price], [2, 3, 1.03]);

  const touchWithTwoRows = marketPicture({ token: 8, level: 4, ltp: 100, bids: [[1, 99], [2, 98]], asks: [[3, 101]] });
  const t = sf.decodePacket(touchWithTwoRows, new Map());
  check("touch line: exactly 1 bid + 1 ask whatever the counts say", [t.bid.length, t.ask.length, t.ask[0].price], [1, 1, 0.98]);

  const empty = sf.decodePacket(marketPicture({ token: 9, level: 4, ltp: 0, bids: [[0, 0]], asks: [[0, 0]] }), new Map());
  check("an empty side is no side; untraded times are null", [empty.bid, empty.ask, empty.lastTradeAt], [[], [], null]);
  check("1900 placeholder time is null", sf.epochMs(-2209008600), null);
  check("a value already in ms stays ms", sf.epochMs(1766386800123), 1766386800123);

  const batch = new Uint8Array([...mini, ...p, ...p.subarray(0, 50)]);
  check("batch: two whole packets, truncated tail dropped", sf.splitBatch(batch).map((x) => x.byteLength), [54, 176]);
  check("batch: zero length stops", sf.splitBatch(new Uint8Array([0, 0, 1, 2])).length, 0);
}
{
  const idx = new ArrayBuffer(87);
  const v = new DataView(idx);
  v.setUint16(0, 87, true); v.setUint16(2, 7207, true); v.setInt8(4, 1);
  v.setUint32(9, 26000, true); v.setInt32(13, 2580000, true); v.setInt32(17, 2575050, true);
  v.setInt32(21, 2601000, true); v.setInt32(25, 2570000, true); v.setInt32(29, 2590025, true);
  new Uint8Array(idx).set(new TextEncoder().encode("Nifty 50"), 66);
  const m = sf.decodePacket(new Uint8Array(idx), new Map([[1, 100]]));
  check("index packet", [m.kind, m.name, m.value, m.close, m.key], ["index", "Nifty 50", 25900.25, 25750.5, "nse_cm|Nifty 50"]);
}
{
  const st = new ArrayBuffer(16);
  const v = new DataView(st);
  v.setUint16(0, 16, true); v.setUint16(2, 105, true); v.setInt8(4, 2); v.setUint16(9, 2, true);
  new Uint8Array(st).set(new TextEncoder().encode("CLOSE"), 11);
  check("market status", sf.decodePacket(new Uint8Array(st), new Map()), { kind: "status", exchange: "nse_fo", code: 2, status: "CLOSE" });
}

check("dividers from the auth reply, by exchange id",
  [...sf.dividersFrom({ exchanges: { nse_cm: { divider: 100 }, cde_fo: { divider: 10000000 }, odd: { divider: 5, value: 42 } } })],
  [[1, 100], [3, 10000000], [42, 5]]);
{
  const frame = JSON.parse(sf.authFrame({ ucc: "ABC12", sid: "trade-sid", token: "trade-token", now: 1 }));
  check("auth frame: UCC, sid, token, native_batch", [frame.user, frame.auth, frame.token, frame.format, frame.source],
    ["ABC12", "trade-sid", "trade-token", "native_batch", "NEOTRADEAPI"]);
  check("auth frame carries no MPIN, TOTP or consumer key", /654321|GEZDGNBV|consumer-key/.test(JSON.stringify(frame)), false);
}
check("subscribe frames chunked at 200", sf.scripFrames("subscribeScrips", Array.from({ length: 450 }, (_, i) => `nse_cm|${i}`))
  .map((f) => JSON.parse(f).inputtoken.split(",").length), [200, 200, 50]);
check("feed address: https -> wss", sf.feedAddress("https://lhsi.kotaksecurities.com/apifeed"), "wss://lhsi.kotaksecurities.com/apifeed");
check("feed address: none -> Kotak's default", sf.feedAddress(null), "wss://sfeed.kotaksecurities.com/apifeed");

// ------------------------------------------------------------ the feed against a fake socket

class FakeSocket {
  constructor(url) { this.url = url; this.sent = []; this.readyState = 0; this.closed = false; FakeSocket.all.push(this); }
  send(data) { this.sent.push(JSON.parse(data)); }
  close() { this.closed = true; }
  open() { this.readyState = 1; this.onopen?.({}); }
  text(obj) { this.onmessage?.({ data: JSON.stringify(obj) }); }
  binary(bytes) { this.onmessage?.({ data: bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) }); }
  shut(code = 1006) { this.onclose?.({ code }); }
}
FakeSocket.all = [];

let clock = Date.parse("2026-12-22T05:00:00Z"); // 10:30 IST, a Tuesday
let drops = 0;
Object.assign(feedMod.kotakFeedDeps, {
  socket: (url) => new FakeSocket(url),
  session: async () => ({ token: "trade-token", sid: "trade-sid", baseUrl: "https://e22", dataCenter: "E22",
    feedUrl: "https://lhsi.kotaksecurities.com/apifeed", mintedAt: clock, expiresAt: clock + 3_600_000, configHash: "x" }),
  dropSession: async () => { drops += 1; },
  equities: async () => ({ bySymbol: new Map([["RELIANCE", "2885"], ["TCS", "11536"]]), unresolved: ["NEWCO"] }),
  now: () => clock,
});

{
  const feed = new feedMod.KotakFeed({ quotesFile: null, log: "[test]" });
  const state = await feed.ensureStarted();
  const sock = FakeSocket.all.at(-1);
  check("connects to the session's feed address, status connecting", [sock.url, state.status, state.subscribed, state.unresolved],
    ["wss://lhsi.kotaksecurities.com/apifeed", "connecting", 2, ["NEWCO"]]);
  sock.open();
  check("auth frame first, with UCC, sid and token", [sock.sent.length, sock.sent[0].user, sock.sent[0].auth, sock.sent[0].token],
    [1, "ABC12", "trade-sid", "trade-token"]);
  sock.text({ message_code: 1119, exchanges: { nse_cm: { divider: 100 }, nse_fo: { divider: 100 } } });
  check("auth reply: subscribes the desk stocks at touch line", sock.sent[1], { event: "subscribeScrips", inputtoken: "nse_cm|2885,nse_cm|11536" });
  check("live", feed.state().status, "live");

  const ticks = [];
  feed.onTick((q, at) => ticks.push([q.symbol, q.ltp, at]));
  const events = [];
  feed.subscribe((e) => events.push(e));
  const rel = marketPicture({ exchange: 1, token: 2885, ltp: 130050, open: 129000, close: 128000, high: 131000, low: 128500,
    atp: 129900, volume: 5000000, lut: 1766397600 });
  sock.binary(rel);
  sock.binary(rel); // unchanged: not passed on
  check("a desk tick: one Quote, unchanged repeat dropped", ticks, [["RELIANCE", 1300.5, clock]]);
  const q = feed.snapshot()[0];
  check("the Quote: change from the previous close, OHLC, volume, ATP, time",
    [q.symbol, q.ltp, Math.round(q.change * 100) / 100, Math.round(q.changePct * 1000) / 1000, q.ohlc, q.volume, q.atp, q.ts],
    ["RELIANCE", 1300.5, 20.5, 1.602, { open: 1290, high: 1310, low: 1285, close: 1280 }, 5000000, 1299, 1766397600000]);
  await new Promise((r) => setTimeout(r, 600)); // one flush
  check("browser batch flushed", events.filter((e) => e.type === "quotes").map((e) => e.quotes.map((x) => x.symbol)), [["RELIANCE"]]);

  // The tick tape: watch an option.
  const tape = [];
  const stop = feed.watch(41882, (t) => tape.push(t));
  check("watch subscribes the option on nse_fo", sock.sent.at(-1), { event: "subscribeScrips", inputtoken: "nse_fo|41882" });
  sock.binary(marketPicture({ token: 41882, ltp: 2845, volume: 9, ltt: 1766397601, bids: [[1000, 2840]], asks: [[500, 2855]] }));
  check("watched tick reaches the tape in Kite's shape",
    [tape.length, tape[0].last_price, tape[0].depth.buy[0].price, tape[0].depth.sell[0].price, tape[0].volume_traded, ticks.length],
    [1, 28.45, 28.4, 28.55, 9, 1]);
  stop();
  check("unwatch unsubscribes", sock.sent.at(-1), { event: "unsubscribeScrips", inputtoken: "nse_fo|41882" });

  // Reconnect: re-auth and re-subscribe, including a live watch.
  feed.watch(55555, () => {});
  sock.shut();
  check("a dropped socket is reconnecting", feed.state().status, "reconnecting");
  await feed.ensureStarted();
  const sock2 = FakeSocket.all.at(-1);
  sock2.open();
  sock2.text({ message_code: 1117, exchanges: { nse_cm: { divider: 100 } } });
  check("after a reconnect: auth again, then every subscription in one go",
    [sock2.sent[0].auth, sock2.sent[1].inputtoken], ["trade-sid", "nse_cm|2885,nse_cm|11536,nse_fo|55555"]);

  // Auth refused: the session is dropped once, never in a loop.
  sock2.text({ message_code: 1120, message: "Auth failed" });
  check("auth refused: session dropped once, socket closed", [drops, sock2.closed, feed.state().status], [1, true, "reconnecting"]);
  await feed.ensureStarted();
  const sock3 = FakeSocket.all.at(-1);
  sock3.open();
  sock3.text({ message_code: 1120 });
  check("a second refusal in a row does not drop the session again", drops, 1);

  // Silence in market hours = dead socket.
  await feed.ensureStarted();
  const sock4 = FakeSocket.all.at(-1);
  sock4.open();
  sock4.text({ message_code: 1117 });
  clock += 31_000;
  feed["watchSilence"]();
  check("31 s of nothing at 10:30 IST: reconnecting", [sock4.closed, feed.state().status], [true, "reconnecting"]);

  // A restart goes down and up and says so (2026-12-22): the option book drops the old connection's prices on it.
  const states = [];
  feed.subscribe((e) => { if (e.type === "state") states.push(e.state.status); });
  await feed.restart();
  check("restart() tells the listeners it went down, then connecting", states.slice(0, 2), ["stopped", "connecting"]);
  feed.dispose();
}
check("market hours", [
  feedMod.inMarketHours(Date.parse("2026-12-22T03:44:00Z")), // 09:14 IST
  feedMod.inMarketHours(Date.parse("2026-12-22T03:45:00Z")), // 09:15
  feedMod.inMarketHours(Date.parse("2026-12-22T10:00:00Z")), // 15:30
  feedMod.inMarketHours(Date.parse("2026-12-26T05:00:00Z")), // Saturday
], [false, true, false, false]);
{
  // A refused login: no-session with the reason, and no reconnect loop.
  const saved = feedMod.kotakFeedDeps.session;
  const { KotakError } = await jiti.import(path.join(src, "lib/kotak/http.ts"));
  feedMod.kotakFeedDeps.session = async () => { throw new KotakError("credentials", "Invalid MPIN"); };
  const feed = new feedMod.KotakFeed({ quotesFile: null, log: "[test]" });
  const st = await feed.ensureStarted();
  check("refused login: no-session, the reason, no retry", [st.status, st.detail, feed["reconnectTimer"]], ["no-session", "Kotak login refused - Invalid MPIN", null]);
  feed.dispose();
  feedMod.kotakFeedDeps.session = saved;
}

// ------------------------------------------------------------ the shadow comparison

{
  const c = new shadowMod.ShadowComparer();
  const t0 = Date.parse("2026-12-22T05:00:10Z"); // 10:30:10 IST
  c.tick("kite", { symbol: "RELIANCE", ltp: 1300 }, t0);
  c.tick("kotak", { symbol: "RELIANCE", ltp: 1300 }, t0 - 40); // Kotak 40 ms earlier
  c.tick("kotak", { symbol: "RELIANCE", ltp: 1300.5 }, t0 + 1000);
  c.tick("kite", { symbol: "RELIANCE", ltp: 1300.5 }, t0 + 1100); // Kite 100 ms later
  c.tick("kite", { symbol: "TCS", ltp: 3500 }, t0);
  c.tick("kotak", { symbol: "TCS", ltp: 3500.3 }, t0);
  c.tick("kite", { symbol: "INFY", ltp: 1900 }, t0);
  c.settleBefore(t0 + 60_000);
  check("closes: RELIANCE equal, TCS 0.30 apart, INFY only on Kite",
    [c.minutes.compared, c.minutes.equal, c.minutes.withinTick, c.minutes.worst.map((w) => w.symbol)], [2, 1, 1, ["TCS"]]);
  check("leads: two matched, both Kotak first", c.lead(), { matched: 2, kotakFirst: 2, medianMs: -40, p10Ms: -100, p90Ms: -40 });
  check("missing on Kotak", c.missingOnKotak(), ["INFY"]);
  check("ticks counted", c.ticks, { kite: 4, kotak: 3 });
  check("window: 09:00-15:35 IST weekdays", [
    shadowMod.shadowWindow(Date.parse("2026-12-22T03:29:00Z")),
    shadowMod.shadowWindow(Date.parse("2026-12-22T03:30:00Z")),
    shadowMod.shadowWindow(Date.parse("2026-12-22T10:04:00Z")),
    shadowMod.shadowWindow(Date.parse("2026-12-22T10:05:00Z")),
    shadowMod.shadowWindow(Date.parse("2026-12-27T05:00:00Z")),
  ], [false, true, true, false, false]);
  const text = shadowMod.describeShadow({ date: "2026-12-22", updatedAt: 0, minutes: c.minutes, lead: c.lead(), ticks: c.ticks,
    missingOnKotak: c.missingOnKotak(), reconnects: 0, status: "live" });
  check("summary reads", text.split("\n")[1], "- minute closes compared: 2; same price 50.0%, within 5 paise 50.0%");
}

if (failed.length) console.log(failed.map((f) => `FAIL ${f}`).join("\n"));
console.log(`${passed} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
