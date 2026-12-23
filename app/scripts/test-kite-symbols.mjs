// TEMPORARY with execution/kiteSymbols.ts (remove both at the full move to Kotak, after 7 Jan 2027):
// with MARKET_DATA=kotak the Zerodha desk's orders go out under Zerodha's symbol for the Kotak
// contract, and Zerodha's positions come back under Kotak's.
//
//   node scripts/test-kite-symbols.mjs
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

const here = path.dirname(fileURLToPath(import.meta.url));
const src = path.resolve(here, "..", "src");
const runtime = mkdtempSync(path.join(tmpdir(), "mo1-kitesym-"));
process.env.KITE_RUNTIME_DIR = runtime;
delete process.env.MONGO_CONNECTION_STRING;
delete process.env.TELEGRAM_BOT_TOKEN;
delete process.env.MARKET_DATA;

const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const sym = await jiti.import(path.join(src, "lib/execution/kiteSymbols.ts"));
const { LiveDesk } = await jiti.import(path.join(src, "lib/execution/desk.ts"));
const { BrokerError } = await jiti.import(path.join(src, "lib/execution/types.ts"));
const journal = await jiti.import(path.join(src, "lib/execution/journal.ts"));
const capitalRule = await jiti.import(path.join(src, "lib/strategy/capital.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}
async function rejects(p) { try { await p; return null; } catch (e) { return e; } }

const DAY = "2026-12-29";
const KOTAK = "TVSMOTOR26JAN26C2900"; // Kotak's name
const KITE = "TVSMOTOR26JAN2900CE"; // Zerodha's name for the same contract
const opt = (tradingsymbol, strike, type, lotSize = 250) => ({ tradingsymbol, strike, type, expiry: "2027-01-26", lotSize, tickSize: 0.05, token: 1 });
let today = DAY;
let kiteLoads = 0;
let kiteDown = false;
Object.assign(sym.kiteSymbolDeps, {
  today: () => today,
  deskContracts: async () => new Map([["TVSMOTOR", [opt(KOTAK, 2900, "CE"), opt("TVSMOTOR26JAN26P2900", 2900, "PE"), opt("TVSMOTOR26JAN26C3000", 3000, "CE"), opt("TVSMOTOR26JAN26C3100", 3100, "CE")]]]),
  kiteContracts: async () => {
    kiteLoads += 1;
    if (kiteDown) throw new BrokerError("No Kite session - sign in to Kite on the desk first", "NoSession", true);
    return new Map([["TVSMOTOR", [opt(KITE, 2900, "CE"), opt("TVSMOTOR26JAN2900PE", 2900, "PE"), opt("TVSMOTOR26JAN3000CE", 3000, "CE", 175)]]]);
  },
});

class FakeKite {
  constructor() { this.calls = []; this.book = new Map(); this.next = 1; this.ask = 30; }
  record(order, status, extra = {}) {
    const id = String(this.next++);
    this.book.set(id, { orderId: id, tag: order.tag, status, statusMessage: null, filledQty: 0, averagePrice: 0,
      orderType: order.orderType, triggerPrice: order.triggerPrice ?? 0, price: order.price,
      side: order.transactionType, tradingsymbol: order.tradingsymbol, quantity: order.quantity, ...extra });
    return id;
  }
  async placeOrder(order) {
    this.calls.push(["place", order]);
    let status = "COMPLETE";
    if (order.orderType === "SL") status = "TRIGGER PENDING";
    else if (order.transactionType === "BUY" && order.validity === "IOC" && this.ask > order.price) status = "CANCELLED";
    const filled = status === "COMPLETE" ? order.quantity : 0;
    return this.record(order, status, { filledQty: filled, averagePrice: filled ? (order.transactionType === "BUY" ? this.ask : order.price) : 0 });
  }
  async modifyOrder(id, change) {
    this.calls.push(["modify", id, change]);
    const row = this.book.get(id);
    Object.assign(row, change);
    if (change.orderType === "LIMIT") Object.assign(row, { status: "COMPLETE", filledQty: row.quantity, averagePrice: row.price });
  }
  async orderHistory(id) { return this.book.has(id) ? [{ ...this.book.get(id) }] : []; }
  async orders() { return [...this.book.values()].map((r) => ({ ...r })); }
  async positions() {
    const net = new Map();
    for (const r of this.book.values()) {
      if (r.status !== "COMPLETE") continue;
      net.set(r.tradingsymbol, (net.get(r.tradingsymbol) ?? 0) + (r.side === "BUY" ? 1 : -1) * r.filledQty);
    }
    return [...net].map(([tradingsymbol, quantity]) => ({ tradingsymbol, exchange: "NFO", product: "MIS", quantity }));
  }
}

const order = (tradingsymbol) => ({ tradingsymbol, transactionType: "BUY", quantity: 250, orderType: "LIMIT", price: 30.65, validity: "IOC", tag: "M1229E001TVSMOTOR" });

// ---- MARKET_DATA=kite: straight through
{
  const kite = new FakeKite();
  const broker = sym.kiteBrokerOnDeskSymbols(kite);
  await broker.placeOrder(order(KITE));
  check("Kite mode: the symbol goes to Zerodha untouched, no contract list loaded", [kite.calls[0][1].tradingsymbol, kiteLoads], [KITE, 0]);
  check("Kite mode: positions untouched", (await broker.positions()).map((p) => p.tradingsymbol), [KITE]);
  await sym.warmKiteSymbols();
  check("Kite mode: warm-up does nothing", kiteLoads, 0);
}

// ---- MARKET_DATA=kotak: translated both ways
process.env.MARKET_DATA = "kotak";
{
  const kite = new FakeKite();
  const broker = sym.kiteBrokerOnDeskSymbols(kite);
  await sym.warmKiteSymbols();
  check("warm-up loads Kite's list once", kiteLoads, 1);
  await broker.placeOrder(order(KOTAK));
  check("Kotak mode: sent to Zerodha under Zerodha's symbol, everything else as asked",
    [kite.calls[0][1].tradingsymbol, kite.calls[0][1].price, kite.calls[0][1].tag], [KITE, 30.65, "M1229E001TVSMOTOR"]);
  check("...no second load of Kite's list the same day", kiteLoads, 1);
  kite.record({ tradingsymbol: "INFY26JAN1500CE", transactionType: "BUY", quantity: 400, orderType: "LIMIT", price: 10 }, "COMPLETE", { filledQty: 400 });
  check("positions come back under Kotak's symbol; one not ours is left as Zerodha names it",
    (await broker.positions()).map((p) => [p.tradingsymbol, p.quantity]), [[KOTAK, 250], ["INFY26JAN1500CE", 400]]);

  const before = kite.calls.length;
  const none = await rejects(broker.placeOrder(order("TVSMOTOR26JAN26C3100")));
  check("no Zerodha contract: refused (answered - nothing placed), Zerodha not called",
    [none?.kind, none?.answered, none?.message.includes("no Zerodha contract"), kite.calls.length], ["NoKiteContract", true, true, before]);
  const lots = await rejects(broker.placeOrder(order("TVSMOTOR26JAN26C3000")));
  check("lot sizes differ: refused, not sent", [lots?.kind, lots?.answered, kite.calls.length], ["LotMismatch", true, before]);
  const unknown = await rejects(broker.placeOrder(order("NOTKOTAK")));
  check("not in Kotak's list: refused", [unknown?.kind, unknown?.answered], ["NoContract", true]);

  today = "2026-12-30";
  await broker.placeOrder(order(KOTAK));
  check("a new day: Kite's list loaded again", kiteLoads, 2);
  today = "2026-12-31";
  kiteDown = true;
  const signedOut = await rejects(broker.placeOrder(order(KOTAK)));
  check("no Kite sign-in: refused with the reason", [signedOut?.kind, signedOut?.answered], ["NoSession", true]);
  kiteDown = false;
  await broker.placeOrder(order(KOTAK));
  check("after the sign-in the next order loads it and goes", [kiteLoads, kite.calls.at(-1)[1].tradingsymbol], [4, KITE]);
  today = DAY;
}

// ---- the Zerodha desk end to end on Kotak's symbols
{
  sym.resetKiteSymbols();
  const kite = new FakeKite();
  const alerts = [];
  let clock = Date.parse("2026-12-29T04:30:00Z");
  const quote = (last, bid, ask) => ({ key: `NFO:${KOTAK}`, last, bid, ask, oi: 2_500_000, volume: 100, lastTradeAt: clock, at: clock });
  const desk = new LiveDesk({
    broker: sym.kiteBrokerOnDeskSymbols(kite),
    warmUp: sym.warmKiteSymbols,
    alert: (level, text) => alerts.push([level, text]),
    now: () => clock,
    today: () => DAY,
    quotes: async (keys) => new Map(keys.map((k) => [k, quote(30, 29.9, 30.1)])),
    sleep: async (ms) => { clock += ms; },
    load: journal.readDay,
    persist: journal.saveDay,
    entriesOn: async () => true,
    maxOpen: () => 1,
    account: () => capitalRule.accountOf("live", { LIVE_ACCOUNT_RUPEES: "10000000" }),
    schedule: () => () => {},
  });
  const trade = {
    _id: `${DAY}:breakout-retrace-21ema:TVSMOTOR:A:1`, strategyId: "breakout-retrace-21ema", setup: "A", symbol: "TVSMOTOR",
    instrument: { tradingsymbol: KOTAK, lotSize: 250, strike: 2900, type: "CE", expiry: "2027-01-26", tickSize: 0.05 },
    qty: 250, riskPerUnit: 2.2, stop: 27.8,
  };
  await desk.onEntry(trade, quote(29.95, 29.9, 30.0));
  const [p] = (await desk.status()).positions;
  const places = kite.calls.filter((c) => c[0] === "place").map((c) => [c[1].transactionType, c[1].orderType, c[1].tradingsymbol]);
  check("desk: the BUY and its exchange stop go to Zerodha under Zerodha's symbol", places, [["BUY", "LIMIT", KITE], ["SELL", "SL", KITE]]);
  check("desk: the position keeps the signal's (Kotak) symbol, open", [p.tradingsymbol, p.state], [KOTAK, "open"]);
  clock += 120_000;
  check("desk: reconciliation sees Zerodha's position under the same name - nothing wrong", await desk.reconcile(), []);
  await desk.onExit(trade, quote(33, 32.9, 33.1), "eod-flatten");
  const [after] = (await desk.status()).positions;
  check("desk: the exit goes to Zerodha under its symbol and closes the position", [kite.calls.filter((c) => c[0] === "modify").length > 0 || kite.calls.some((c) => c[0] === "place" && c[1].transactionType === "SELL" && c[1].orderType === "LIMIT"), after.state], [true, "closed"]);
  check("desk: no warnings on the way", alerts.filter(([l]) => l !== "info").map(([, t]) => t), []);
}

delete process.env.MARKET_DATA;
rmSync(runtime, { recursive: true, force: true });
if (failed.length) console.log(failed.map((f) => `FAIL ${f}`).join("\n"));
console.log(`${passed} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
