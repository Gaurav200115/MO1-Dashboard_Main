// The Kotak desk (Stage 1) against a fake Kotak: every order path, no real order.
//
//   node scripts/test-kotak-orders.mjs
//
// The real desk and the real Kotak order connector (lib/kotak/orders.ts) talk HTTP to a
// stand-in Kotak that answers in Kotak's documented shapes: jData form bodies, lower-case
// statuses, string numbers, "No Data" (5203) for an empty book, Not_Ok refusals. Covers the
// zero-funds days we expect until the account is funded (refused at once, or accepted and
// then rejected in the book), and what a fill sets in motion - the exchange stop, the
// trail, the exit by modify - so that path is proven before money goes in.
import { mkdtempSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

const runtime = mkdtempSync(path.join(os.tmpdir(), "kotak-orders-"));
process.env.KITE_RUNTIME_DIR = runtime;
delete process.env.MONGO_CONNECTION_STRING;
delete process.env.TELEGRAM_BOT_TOKEN;
delete process.env.TELEGRAM_CHAT_ID;
delete process.env.LIVE_ALLOWED;
delete process.env.KOTAK_LIVE_ALLOWED;
Object.assign(process.env, {
  KOTAK_CONSUMER_KEY: "consumer-key-xyz",
  KOTAK_MOBILE: "9876543210",
  KOTAK_UCC: "ABC12",
  KOTAK_MPIN: "654321",
  KOTAK_TOTP_SECRET: "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
});

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const deskMod = await jiti.import(path.join(src, "lib/execution/desk.ts"));
const journal = await jiti.import(path.join(src, "lib/execution/journal.ts"));
const mode = await jiti.import(path.join(src, "lib/execution/mode.ts"));
const capitalRule = await jiti.import(path.join(src, "lib/strategy/capital.ts"));
const http = await jiti.import(path.join(src, "lib/kotak/http.ts"));
const sess = await jiti.import(path.join(src, "lib/kotak/session.ts"));
const orders = await jiti.import(path.join(src, "lib/kotak/orders.ts"));
const { BrokerError } = await jiti.import(path.join(src, "lib/execution/types.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}

// ------------------------------------------------------------ pure pieces

check("status: complete", orders.kotakStatus("complete"), "COMPLETE");
check("status: rejected / cancelled / open", ["rejected", "cancelled", "open"].map(orders.kotakStatus), ["REJECTED", "CANCELLED", "OPEN"]);
check("status: trigger pending", orders.kotakStatus("trigger pending"), "TRIGGER PENDING");
check("status: in-flight words stay non-final",
  ["put order req received", "validation pending", "open pending", "modified", "cancel pending"].map(orders.kotakStatus),
  ["PUT ORDER REQ RECEIVED", "VALIDATION PENDING", "OPEN PENDING", "MODIFIED", "CANCEL PENDING"]);
check("status: missing", orders.kotakStatus(undefined), "UNKNOWN");
check("tag as sent", orders.tagOf("M11116E007TVSMOTOR"), "M11116E007TVSMOTOR");
check("tag found inside a decorated GuiOrdId", orders.tagOf("NEO:M11116E007TVSMOTOR"), "M11116E007TVSMOTOR");
check("no tag", orders.tagOf(""), null);
check("book row -> desk order", orders.toBrokerOrder({
  nOrdNo: 2612160000123, ordSt: "rejected", rejRsn: "RMS:Margin Exceeds", GuiOrdId: "M11116E001TVSMOTOR",
  fldQty: "0", avgPrc: "0.00", prcTp: "L", trgPrc: "0.00", prc: "30.65",
}), {
  orderId: "2612160000123", tag: "M11116E001TVSMOTOR", status: "REJECTED", statusMessage: "RMS:Margin Exceeds",
  filledQty: 0, averagePrice: 0, orderType: "LIMIT", triggerPrice: 0, price: 30.65,
});
check("'--' as a reason is no reason", orders.toBrokerOrder({ nOrdNo: "1", ordSt: "open", rejRsn: "--" }).statusMessage, null);
check("position: carried + today, bought less sold, NFO",
  orders.toBrokerPosition({ exSeg: "nse_fo", prod: "MIS", trdSym: "X", flBuyQty: "500", flSellQty: "250", cfBuyQty: "0", cfSellQty: "0" }, (k) => k),
  { tradingsymbol: "X", exchange: "NFO", product: "MIS", quantity: 250 });
{
  const { KotakError } = http;
  const b = (e, left) => { const x = orders.toBrokerError(e, left); return [x.kind, x.answered]; };
  check("refusal in words: answered", b(new KotakError("rejected", "Insufficient balance.", 200, "1004"), true), ["rejected", true]);
  check("no reply after sending: not answered", b(new KotakError("network", "Kotak unreachable"), true), ["network", false]);
  check("5xx after sending: not answered", b(new KotakError("server", "HTTP 502", 502), true), ["server", false]);
  check("no reply before sending (login): answered", b(new KotakError("network", "Kotak unreachable"), false), ["network", true]);
  check("code goes into the message", orders.toBrokerError(new KotakError("rejected", "Insufficient balance.", 200, "1004"), true).message,
    "Insufficient balance. (code 1004)");
}

// ------------------------------------------------------------ the fake Kotak

const BASE = "https://e22.kotaksecurities.com";
const DAY = "2026-11-16";
const contract = (over = {}) => ({
  token: "41882", tradingsymbol: "TVSMOTOR26NOV2900CE", underlying: "TVSMOTOR", instType: "OPTSTK",
  type: "CE", strike: 2900, expiry: "2026-11-26", lotSize: 250, tickSize: 0.05, ...over,
});

class FakeKotak {
  constructor() {
    this.calls = [];
    this.book = [];
    this.next = 2611160000001;
    this.ask = 30;
    this.onPlace = () => ({});
    this.onModify = () => {};
    this.noDataReads = 0;
    this.expireNext = false;
    this.logins = 0;
    this.contracts = [contract()];
  }
  json(body, status = 200) {
    return new Response(JSON.stringify(body), { status, headers: { date: new Date().toUTCString() } });
  }
  async fetch(url, init) {
    const headers = init.headers ?? {};
    const call = { url: url.replace(BASE, ""), method: init.method, headers };
    if (typeof init.body === "string" && init.body.startsWith("jData=")) {
      call.jData = JSON.parse(new URLSearchParams(init.body).get("jData"));
    }
    this.calls.push(call);

    if (url.includes("/login/1.0/tradeApiLogin")) return this.json({ data: { token: "view-token", sid: "view-sid" } });
    if (url.includes("/login/1.0/tradeApiValidate")) {
      this.logins += 1;
      const token = `h.${Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url")}.s`;
      return this.json({ data: { token, sid: `trade-sid-${this.logins}`, baseUrl: `${BASE}/`, dataCenter: "E22" } });
    }
    if (url.includes("/get-client-ip")) return this.json({ data: [{ ip: "203.0.113.7" }], stCode: 1000 });

    if (this.expireNext) {
      this.expireNext = false;
      return this.json({ stCode: 100008, errMsg: "Invalid session", stat: "Not_Ok" });
    }
    if (call.url === "/quick/order/rule/ms/place") return this.place(call.jData);
    if (call.url === "/quick/order/vr/modify") return this.modify(call.jData);
    if (call.url === "/quick/user/orders") {
      if (this.noDataReads > 0 || this.book.length === 0) {
        if (this.noDataReads > 0) this.noDataReads -= 1;
        return this.json({ stCode: 5203, errMsg: "No Data", desc: "data not found", stat: "Not_Ok" });
      }
      return this.json({ stat: "Ok", stCode: 200, data: this.book.map((r) => ({ ...r })) });
    }
    if (call.url === "/quick/user/positions") {
      const net = new Map();
      for (const r of this.book) {
        if (r.ordSt !== "complete") continue;
        const p = net.get(r.trdSym) ?? { flBuyQty: 0, flSellQty: 0 };
        if (r.trnsTp === "B") p.flBuyQty += Number(r.fldQty); else p.flSellQty += Number(r.fldQty);
        net.set(r.trdSym, p);
      }
      if (net.size === 0) return this.json({ stCode: 5203, errMsg: "No Data", stat: "Not_Ok" });
      return this.json({ stat: "Ok", stCode: 200, data: [...net].map(([trdSym, p]) => ({
        exSeg: "nse_fo", prod: "MIS", trdSym, flBuyQty: String(p.flBuyQty), flSellQty: String(p.flSellQty),
        cfBuyQty: "0", cfSellQty: "0",
      })) });
    }
    throw new Error(`fake Kotak: unexpected ${call.method} ${url}`);
  }
  record(j, ordSt, extra = {}) {
    const row = {
      nOrdNo: String(this.next++), ordSt, rejRsn: "--", GuiOrdId: j.ig, trdSym: j.ts, tok: "41882", exSeg: j.es,
      prod: j.pc, trnsTp: j.tt, prcTp: j.pt, vldt: j.rt, qty: Number(j.qt), fldQty: 0, avgPrc: "0.00",
      prc: j.pr, trgPrc: j.tp, ...extra,
    };
    this.book.push(row);
    return row;
  }
  place(j) {
    const b = this.onPlace(j) ?? {};
    if (b.notOk) return this.json({ stat: "Not_Ok", ...b.notOk });
    if (b.lostReply) {
      if (b.landed) this.record(j, b.ordSt ?? "rejected", b.extra);
      throw new TypeError("fetch failed");
    }
    let ordSt = b.ordSt;
    let fill = b.fill;
    if (!ordSt) {
      if (j.pt === "SL") ordSt = b.restingAs ?? "trigger pending";
      else if (j.tt === "B" && j.rt === "IOC") {
        if (this.ask <= Number(j.pr)) { ordSt = "complete"; fill = fill ?? this.ask; } else ordSt = "cancelled";
      } else ordSt = "complete";
    }
    const filled = ordSt === "complete" ? Number(j.qt) : 0;
    const row = this.record(j, ordSt, {
      fldQty: filled, avgPrc: filled ? Number(fill ?? j.pr).toFixed(2) : "0.00", ...(b.rejRsn ? { rejRsn: b.rejRsn } : {}),
    });
    return this.json({ nOrdNo: row.nOrdNo, stat: "Ok", stCode: 200 });
  }
  modify(j) {
    const row = this.book.find((r) => r.nOrdNo === j.no);
    if (!row || ["complete", "rejected", "cancelled"].includes(row.ordSt)) {
      return this.json({ stat: "Not_Ok", emsg: "Order cannot be modified as it is already executed.", stCode: 1006 });
    }
    row.prcTp = j.pt;
    row.prc = j.pr;
    row.trgPrc = j.tp;
    this.onModify(row, j);
    return this.json({ nOrdNo: row.nOrdNo, stat: "Ok", stCode: 200 });
  }
  count(pathPart) {
    return this.calls.filter((c) => c.url === pathPart).length;
  }
  jData(pathPart, n = 0) {
    return this.calls.filter((c) => c.url === pathPart)[n]?.jData;
  }
}

let clock = Date.parse("2026-11-16T04:30:00Z"); // 10:00 IST
let kotak;

async function setup() {
  kotak = new FakeKotak();
  http.kotakHttp.fetch = (url, init) => kotak.fetch(url, init);
  sess.kotakLoginTuning.minGapMs = 0;
  sess.resetKotakSessionState();
  await sess.dropKotakSession(); // the session file too: each scenario logs in to its own fake
  await sess.clearKotakLoginGuard(); // and its login pacing (2026-12-22: at most 6 logins an hour)
  orders.resetKotakOrders();
  orders.kotakOrderDeps.today = () => DAY;
  orders.kotakOrderDeps.master = async () => ({ asOf: DAY, files: [], equities: {}, unresolved: [], options: kotak.contracts, stats: {} });
}

let dayN = 0;
function makeDesk(opts = {}) {
  const alerts = [];
  const day = `2026-11-${String(16 + (dayN++ % 10)).padStart(2, "0")}`; // a fresh journal per scenario
  const desk = new deskMod.LiveDesk({
    broker: orders.kotakBroker,
    alert: (level, text) => alerts.push([level, text]),
    now: () => clock,
    today: () => opts.day ?? day,
    quotes: async (keys) => new Map(keys.map((k) => [k, quote(30, opts.bid ?? 29.9)])),
    sleep: async (ms) => { clock += ms; },
    load: journal.kotakJournal.readDay,
    persist: journal.kotakJournal.saveDay,
    entriesOn: async () => true,
    maxOpen: () => 1,
    account: () => capitalRule.accountOf("live", { LIVE_ACCOUNT_RUPEES: "10000000" }),
    schedule: () => () => {},
    venue: deskMod.KOTAK_VENUE,
    modeStore: mode.kotakModeStore,
    prepare: (t) => orders.registerKotakContract(t.instrument.tradingsymbol, {
      underlying: t.symbol, expiry: t.instrument.expiry, strike: t.instrument.strike, type: t.instrument.type,
    }),
  });
  return { desk, alerts };
}

function quote(last, bid, ask = last + 0.1, oi = 2_500_000) {
  return { key: "NFO:X", last, bid, ask, oi, volume: 100, lastTradeAt: clock, at: clock };
}

let seq = 0;
function trade(over = {}) {
  seq += 1;
  return {
    _id: `${DAY}:breakout-retrace-21ema:TVSMOTOR:A:${seq}`,
    strategyId: "breakout-retrace-21ema",
    setup: "A",
    symbol: "TVSMOTOR",
    instrument: { tradingsymbol: "TVSMOTOR26NOV2900CE", lotSize: 250, strike: 2900, type: "CE", expiry: "2026-11-26", tickSize: 0.05 },
    qty: 250,
    riskPerUnit: 2.2,
    stop: 27.8,
    ...over,
  };
}

// ------------------------------------------------ zero funds: refused at once

await setup();
{
  kotak.onPlace = (j) => (j.tt === "B" ? { notOk: { emsg: "Insufficient balance.", stCode: 1004 } } : {});
  const { desk, alerts } = makeDesk();
  await desk.onEntry(trade(), quote(29.95, 29.9, 30.0));
  const [p] = (await desk.status()).positions;
  const j = kotak.jData("/quick/order/rule/ms/place");
  check("place jData, field by field", j, {
    am: "NO", dq: "0", es: "nse_fo", mp: "0", pc: "MIS", pf: "N", pr: "30.65", pt: "L", qt: "250", rt: "IOC",
    tp: "0", ts: "TVSMOTOR26NOV2900CE", tt: "B", ig: p.entry.tag,
  });
  const h = kotak.calls.find((c) => c.url === "/quick/order/rule/ms/place").headers;
  check("place headers: session, fin key, form body",
    [h.Sid, h.Auth?.startsWith("h."), h["neo-fin-key"], h["Content-Type"], h.Authorization],
    ["trade-sid-1", true, "neotradeapi", "application/x-www-form-urlencoded", "consumer-key-xyz"]);
  check("refused at once: rejected, with Kotak's words and code", [p.state, p.entry.status, p.entry.reason],
    ["not-entered", "rejected", "rejected: Insufficient balance. (code 1004)"]);
  check("refused: not looked up by tag, not retried", [kotak.count("/quick/order/rule/ms/place"), kotak.count("/quick/user/orders")], [1, 0]);
  check("the alert names Kotak", alerts.map((a) => a[1]).join(" | ").includes("refused by Kotak - Insufficient balance."), true);
  check("no alert says Zerodha or Kite", alerts.some((a) => /Zerodha|Kite/.test(a[1])), false);
  check("journalled in the Kotak folder", (await journal.kotakJournal.readDay(p.tradingDate)).map((x) => x.entry.status), ["rejected"]);
  check("and not in the Zerodha one", (await journal.readDay(p.tradingDate)).length, 0);
}

// ------------------------------------- zero funds: accepted, then rejected in the book

await setup();
{
  kotak.onPlace = (j) => (j.tt === "B" ? { ordSt: "rejected", rejRsn: "RMS:Margin Exceeds,Required:7662.50, Available:0.00" } : {});
  kotak.noDataReads = 2; // Kotak's book says "No Data" for a moment after a place
  const { desk, alerts } = makeDesk();
  await desk.onEntry(trade(), quote(29.95, 29.9, 30.0));
  const [p] = (await desk.status()).positions;
  check("book rejection: the RMS reason is kept", [p.entry.status, p.entry.reason], ["rejected", "RMS:Margin Exceeds,Required:7662.50, Available:0.00"]);
  check("book rejection: read through the No Data moment", kotak.count("/quick/user/orders") >= 3, true);
  check("book rejection alert", alerts.some((a) => a[1].includes("REJECTED - RMS:Margin Exceeds")), true);
}

// ------------------------------------------- a fill: stop, trail, exit by modify

await setup();
{
  const { desk, alerts } = makeDesk({ bid: 33.4 });
  const t = trade();
  await desk.onEntry(t, quote(29.95, 29.9, 30.0));
  let [p] = (await desk.status()).positions;
  check("filled at the ask", [p.state, p.entry.status, p.entry.filledQty, p.entry.fillPrice], ["open", "filled", 250, 30]);
  const sl = kotak.jData("/quick/order/rule/ms/place", 1);
  check("stop jData: SL sell, DAY, trigger and limit", [sl.pt, sl.tt, sl.rt, sl.qt, sl.tp, sl.pr, sl.pc, sl.es],
    ["SL", "S", "DAY", "250", "27.80", "26.70", "MIS", "nse_fo"]);
  check("stop resting (trigger pending)", [p.stop.status, p.stop.trigger, p.stop.limit], ["open", 27.8, 26.7]);

  t.stop = 30;
  await desk.onTrail(t);
  const m = kotak.jData("/quick/order/vr/modify", 0);
  check("trail modify: the whole order back, new trigger and limit", m, {
    tk: "41882", mp: "0", pc: "MIS", dd: "NA", dq: "0", vd: "DAY", ts: "TVSMOTOR26NOV2900CE", tt: "S",
    pr: "28.90", tp: "30.00", qt: "250", no: p.stop.orderId, es: "nse_fo", pt: "SL", am: "NO",
  });
  [p] = (await desk.status()).positions;
  check("trailed", [p.stop.trigger, p.stop.limit, p.stop.modifications], [30, 28.9, 1]);

  clock += 60_000;
  check("reconcile: Kotak's position matches", await desk.reconcile(), []);

  kotak.onModify = (row, j) => { if (j.pt === "L") { row.ordSt = "complete"; row.fldQty = row.qty; row.avgPrc = j.pr; } };
  await desk.onExit(t, quote(33.5, 33.4, 33.6), "target");
  [p] = (await desk.status()).positions;
  const x = kotak.jData("/quick/order/vr/modify", 1);
  check("exit: the stop modified into a limit sell at the bid, no trigger", [x.pt, x.pr, x.tp, x.no], ["L", "33.40", "0.00", p.stop.orderId]);
  check("closed with P&L", [p.state, p.exit.fillPrice, Math.round(p.profit)], ["closed", 33.4, 850]);
  check("one sell order only", kotak.book.filter((r) => r.trnsTp === "S").length, 1);
  check("fill alert", alerts.some((a) => a[1].startsWith("SELL filled TVSMOTOR26NOV2900CE x250 @ 33.4")), true);
}

// ---------------------------------------- a stop that rests as "open", then fires

await setup();
{
  kotak.onPlace = (j) => (j.pt === "SL" ? { restingAs: "open" } : {});
  const { desk } = makeDesk();
  await desk.onEntry(trade(), quote(29.95, 29.9, 30.0));
  let [p] = (await desk.status()).positions;
  check("stop resting as 'open' is resting", [p.state, p.stop.status], ["open", "open"]);
  const row = kotak.book.find((r) => r.nOrdNo === p.stop.orderId);
  Object.assign(row, { ordSt: "complete", fldQty: 250, avgPrc: "27.60" });
  clock += 15_000;
  await desk.tick();
  [p] = (await desk.status()).positions;
  check("stop fired at the exchange", [p.state, p.stop.status, p.exit.fillPrice, Math.round(p.profit)], ["closed", "complete", 27.6, -600]);
}

// ------------------------------------------------- a lost reply, found by its tag

await setup();
{
  kotak.onPlace = (j) => (j.tt === "B" ? { lostReply: true, landed: true, ordSt: "rejected", extra: { rejRsn: "RMS:Margin Exceeds" } } : {});
  const { desk, alerts } = makeDesk();
  await desk.onEntry(trade(), quote(29.95, 29.9, 30.0));
  const [p] = (await desk.status()).positions;
  check("lost reply: found by GuiOrdId, settled as Kotak says", [p.entry.status, p.entry.reason, p.entry.orderId != null],
    ["rejected", "RMS:Margin Exceeds", true]);
  check("lost reply: never sent twice", kotak.count("/quick/order/rule/ms/place"), 1);
  check("lost reply alert names Kotak", alerts.some((a) => a[1].includes("found at Kotak by its tag")), true);
}

await setup();
{
  kotak.onPlace = () => ({ lostReply: true, landed: false });
  const { desk } = makeDesk();
  await desk.onEntry(trade(), quote(29.95, 29.9, 30.0));
  const [p] = (await desk.status()).positions;
  check("lost reply, never landed: not-placed, not retried", [p.entry.status, kotak.count("/quick/order/rule/ms/place")], ["not-placed", 1]);
  check("not-placed reason names Kotak", p.entry.reason, "no reply, and not in Kotak's order book by its tag");
}

// ------------------------------------------- refused before sending: nothing goes out

await setup();
{
  kotak.contracts = [contract({ lotSize: 500 })];
  const { desk } = makeDesk();
  await desk.onEntry(trade(), quote(29.95, 29.9, 30.0));
  const [p] = (await desk.status()).positions;
  check("lot mismatch: refused here, nothing sent", [p.entry.status, p.entry.reason, kotak.count("/quick/order/rule/ms/place")],
    ["rejected", "LotMismatch: quantity 250 is not whole lots of Kotak's 500 for TVSMOTOR26NOV2900CE", 0]);
}

await setup();
{
  kotak.contracts = [contract({ strike: 3000, tradingsymbol: "TVSMOTOR26NOV3000CE" })];
  const { desk } = makeDesk();
  await desk.onEntry(trade(), quote(29.95, 29.9, 30.0));
  const [p] = (await desk.status()).positions;
  check("contract not at Kotak: refused here, nothing sent", [p.entry.status, kotak.count("/quick/order/rule/ms/place")], ["rejected", 0]);
}

await setup();
{
  kotak.contracts = [contract({ tickSize: 0.1 })];
  const { desk } = makeDesk();
  await desk.onEntry(trade(), quote(29.95, 29.9, 30.0));
  const [p] = (await desk.status()).positions;
  check("off Kotak's tick: refused here, nothing sent", [p.entry.status, p.entry.reason.startsWith("TickMismatch"), kotak.count("/quick/order/rule/ms/place")],
    ["rejected", true, 0]);
}

// --------------------------- Kotak names the contract differently: found by its key

await setup();
{
  kotak.contracts = [contract({ tradingsymbol: "TVSMOTOR25NOV26C2900" })];
  const { desk } = makeDesk();
  await desk.onEntry(trade(), quote(29.95, 29.9, 30.0));
  const [p] = (await desk.status()).positions;
  check("different Kotak symbol: sent under Kotak's name", kotak.jData("/quick/order/rule/ms/place").ts, "TVSMOTOR25NOV26C2900");
  check("and filled", p.state, "open");
  clock += 60_000;
  check("positions map back to the desk's symbol: no mismatch", await desk.reconcile(), []);
}

// ------------------------------------- an expired session: one login, one retry

await setup();
{
  kotak.onPlace = (j) => (j.tt === "B" ? { notOk: { emsg: "Insufficient balance.", stCode: 1004 } } : {});
  await orders.warmKotakOrders(); // logged in once
  kotak.expireNext = true;
  const { desk } = makeDesk();
  await desk.onEntry(trade(), quote(29.95, 29.9, 30.0));
  const [p] = (await desk.status()).positions;
  check("session expired: logged in again and retried once", [kotak.logins, p.entry.reason], [2, "rejected: Insufficient balance. (code 1004)"]);
  const sids = kotak.calls.filter((c) => c.url === "/quick/order/rule/ms/place").map((c) => c.headers.Sid);
  check("the refused send used the old session, the one retry the new", sids, ["trade-sid-1", "trade-sid-2"]);
}

// ----------------------------------------- a modify after a restart reads the book

await setup();
{
  const { desk } = makeDesk({ day: "2026-11-27" });
  const t = trade();
  await desk.onEntry(t, quote(29.95, 29.9, 30.0));
  orders.resetKotakOrders(); // the process restarted: no memory of what was placed
  const { desk: again } = makeDesk({ day: "2026-11-27" });
  await again.status(); // a restarted desk reads its journal first (announce does this on the VPS)
  t.stop = 29;
  await again.onTrail(t);
  const m = kotak.jData("/quick/order/vr/modify", 0);
  check("after a restart: the modify is rebuilt from the book row", [m?.tk, m?.ts, m?.tt, m?.qt, m?.pt, m?.tp, m?.pr],
    ["41882", "TVSMOTOR26NOV2900CE", "S", "250", "SL", "29.00", "27.90"]);
}

// ------------------------------------------------------- the two switches

{
  globalThis.__executionMode = undefined;
  globalThis.__kotakExecutionMode = undefined;
  const { desk } = makeDesk();
  const refused = await desk.setMode("live", "LIVE");
  check("Kotak switch needs KOTAK_LIVE_ALLOWED", refused, { ok: false, error: "KOTAK_LIVE_ALLOWED is not set to true on the server." });
  process.env.KOTAK_LIVE_ALLOWED = "true";
  check("typed LIVE still needed", (await desk.setMode("live", "yes")).ok, false);
  check("Kotak switched on", (await desk.setMode("live", "LIVE")).ok, true);
  check("Kotak on, Zerodha untouched", [(await mode.kotakModeStore.read()).mode, (await mode.readMode()).mode], ["live", "paper"]);
  check("Zerodha's entries stay off", await mode.liveEntriesOn(), false);
  check("Kotak's entries on", await mode.kotakModeStore.entriesOn(), true);
  process.env.LIVE_ALLOWED = "true";
  check("LIVE_ALLOWED alone does not turn Kotak on", (() => { delete process.env.KOTAK_LIVE_ALLOWED; return mode.kotakModeStore.allowed(); })(), false);
  delete process.env.LIVE_ALLOWED;
  await desk.kill();
  check("Kotak kill switch: Kotak halted, Zerodha's state untouched",
    [(await mode.kotakModeStore.read()).halted, (await mode.readMode()).halted], ["kill switch", null]);
}

// ------------------------------------------------- the Kotak account (2026-12-22)
{
  const { accountOf, describeAccount } = capitalRule;
  const own = accountOf("kotak", { KOTAK_LIVE_ACCOUNT_RUPEES: "20,000", LIVE_ACCOUNT_RUPEES: "40000" });
  check("Kotak account: its own setting, half usable", [own.kind, own.rupees, own.usable, own.set, own.from], ["kotak", 20000, 10000, true, undefined]);
  const shared = accountOf("kotak", { LIVE_ACCOUNT_RUPEES: "60000" });
  check("Kotak account unset: the live account's number, and says so",
    [shared.rupees, shared.set, shared.from, /KOTAK_LIVE_ACCOUNT_RUPEES not set, using LIVE_ACCOUNT_RUPEES/.test(describeAccount(shared))],
    [60000, true, "LIVE_ACCOUNT_RUPEES", true]);
  const neither = accountOf("kotak", {});
  check("neither set: the live default, flagged as the default",
    [neither.rupees, neither.set, /KOTAK_LIVE_ACCOUNT_RUPEES not set, using the default/.test(describeAccount(neither))], [40000, false, true]);
  check("the Zerodha live account ignores the Kotak setting",
    accountOf("live", { KOTAK_LIVE_ACCOUNT_RUPEES: "20000", LIVE_ACCOUNT_RUPEES: "40000" }).rupees, 40000);
}

// ------------------------------------------------------------------ report

if (failed.length) {
  console.log(failed.map((f) => `FAIL ${f}`).join("\n"));
}
console.log(`${passed} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
