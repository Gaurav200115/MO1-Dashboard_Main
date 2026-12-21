import { Gate } from "@/lib/kite/gate";
import { BrokerError, type Broker, type BrokerOrder, type BrokerPosition } from "../execution/types";
import { requireKotakConfig } from "./config";
import { KotakError, kotakRequest } from "./http";
import { istDate, loadKotakMaster, type KotakContract, type KotakMaster } from "./instruments";
import { withKotakSession, type KotakSession } from "./session";

/**
 * Kotak Neo's order API, behind the same `Broker` the Zerodha desk uses - Stage 1 of the
 * Kotak move (2026-12-21). The desk logic is shared; only this translation is Kotak's.
 *
 * What it translates:
 *   - The desk speaks in Kite's trading symbols. Each is resolved to Kotak's contract
 *     (token, Kotak's trading symbol, lot, tick) from today's Kotak scrip master - by
 *     underlying / expiry / strike / type when the desk registered the trade, by the
 *     symbol itself otherwise (for monthly stock options Kotak's pTrdSymbol is Kite's
 *     symbol letter for letter: RELIANCE26DEC1780CE on both).
 *   - Orders go as one form field, `jData`, holding the order as JSON. Product MIS,
 *     segment nse_fo. Our tag rides in `ig` and comes back in the book as `GuiOrdId`.
 *   - Kotak's statuses are lower-case words ("complete", "rejected", "open pending"...);
 *     the desk's are Kite's upper-case ones. Anything not known stays non-final, so the
 *     desk keeps watching rather than deciding on a word it has not seen before.
 *
 * Whether an order may have landed. A refusal Kotak put into words means nothing was
 * placed. No reply, or a 5xx from a gateway, after the request left means it may have: the
 * desk then looks the order up by its tag before doing anything else, as with Kite.
 * Anything that fails before the request leaves (login, the scrip master, a lot or tick
 * that does not match Kotak's) is a refusal - nothing was sent.
 *
 * Orders are accepted only from the static IP registered with Kotak - the VPS. From
 * anywhere else they come back refused, which is the right outcome.
 */

const SEGMENT = "nse_fo";
const PRODUCT = "MIS";
const ORDER_TIMEOUT_MS = 10_000;

/** One order call at a time, at most 8 a second - inside Kotak's published limits. */
const ref = globalThis as typeof globalThis & {
  __kotakOrderGate?: Gate;
  __kotakOrders?: KotakOrderState;
};
const orderGate = (ref.__kotakOrderGate ??= new Gate(125));

interface ContractIndex {
  date: string;
  bySymbol: Map<string, KotakContract>;
  byKey: Map<string, KotakContract>;
}

/** The fields Kotak's modify wants back whole: everything the order was placed with. */
interface PlacedOrder {
  tk: string;
  ts: string;
  es: string;
  pc: string;
  tt: string;
  pt: string;
  vd: string;
  qt: number;
  pr: number;
  tp: number;
  /** Rupees; null when the order was read back from the book after a restart. */
  tick: number | null;
}

interface KotakOrderState {
  index: Promise<ContractIndex> | null;
  /** Kite trading symbol -> what the trade said the contract is. */
  registered: Map<string, ContractKey>;
  /** Kotak trading symbol -> Kite trading symbol, for the positions the desk reconciles. */
  kiteSymbol: Map<string, string>;
  placed: Map<string, PlacedOrder>;
  /** If a modify ever comes back with a new order number, the old one points at it. */
  alias: Map<string, string>;
}

function orderState(): KotakOrderState {
  return (ref.__kotakOrders ??= {
    index: null,
    registered: new Map(),
    kiteSymbol: new Map(),
    placed: new Map(),
    alias: new Map(),
  });
}

/** Replaceable for tests: where the scrip master comes from, and what today is. */
export const kotakOrderDeps: {
  master: (session: KotakSession) => Promise<KotakMaster>;
  today: () => string;
} = {
  master: (session) => loadKotakMaster(session),
  today: () => istDate(),
};

/** Clears the in-memory state (tests, and a new day). */
export function resetKotakOrders(): void {
  ref.__kotakOrders = undefined;
}

// --------------------------------------------------------------- contracts

export interface ContractKey {
  underlying: string;
  expiry: string;
  strike: number;
  type: "CE" | "PE";
}

function keyOf(k: ContractKey): string {
  return `${k.underlying}|${k.expiry}|${k.strike}|${k.type}`;
}

/** The desk tells us what a Kite symbol is before it sends the first order for it. */
export function registerKotakContract(kiteTradingsymbol: string, key: ContractKey): void {
  orderState().registered.set(kiteTradingsymbol, key);
}

async function contractIndex(session: KotakSession): Promise<ContractIndex> {
  const s = orderState();
  const today = kotakOrderDeps.today();
  const current = s.index ? await s.index.catch(() => null) : null;
  if (current && current.date === today) return current;
  s.index = (async () => {
    const master = await kotakOrderDeps.master(session);
    const bySymbol = new Map<string, KotakContract>();
    const byKey = new Map<string, KotakContract>();
    for (const c of master.options) {
      bySymbol.set(c.tradingsymbol, c);
      byKey.set(keyOf(c), c);
    }
    return { date: today, bySymbol, byKey };
  })();
  try {
    return await s.index;
  } catch (err) {
    s.index = null;
    throw err;
  }
}

/** Preloads today's Kotak contract list, so the first signal does not wait on a 13 MB download. */
export async function warmKotakOrders(): Promise<{ contracts: number }> {
  return withKotakSession(async (session) => ({ contracts: (await contractIndex(session)).byKey.size }));
}

async function contractFor(session: KotakSession, kiteSymbol: string): Promise<KotakContract> {
  const s = orderState();
  const index = await contractIndex(session);
  const registered = s.registered.get(kiteSymbol);
  const contract = (registered && index.byKey.get(keyOf(registered))) ?? index.bySymbol.get(kiteSymbol);
  if (!contract) throw new BrokerError(`${kiteSymbol} is not in Kotak's contract list today`, "NoContract", true);
  s.kiteSymbol.set(contract.tradingsymbol, kiteSymbol);
  return contract;
}

// ------------------------------------------------------------------ jData

type PlaceOrder = Parameters<Broker["placeOrder"]>[0];

/** Two places, as Kotak's examples send prices. */
function money(x: number): string {
  return x.toFixed(2);
}

function onTick(price: number, tick: number): boolean {
  const steps = Math.round(price / tick);
  return Math.abs(steps * tick - price) < 1e-6;
}

/**
 * Refuses an order Kotak would refuse, before it is sent: units that are not whole lots on
 * Kotak's contract, or a price off Kotak's tick. Kite's lot and tick should match; if they
 * ever do not, this says which one rather than letting a reject arrive with an RMS code.
 */
export function checkAgainstContract(order: PlaceOrder, contract: KotakContract): void {
  if (contract.lotSize > 0 && order.quantity % contract.lotSize !== 0) {
    throw new BrokerError(
      `quantity ${order.quantity} is not whole lots of Kotak's ${contract.lotSize} for ${contract.tradingsymbol}`,
      "LotMismatch",
      true
    );
  }
  const tick = contract.tickSize > 0 ? contract.tickSize : 0.05;
  for (const [what, price] of [["price", order.price], ["trigger", order.triggerPrice]] as const) {
    if (price != null && !onTick(price, tick)) {
      throw new BrokerError(`${what} ${price} is off Kotak's ${tick} tick for ${contract.tradingsymbol}`, "TickMismatch", true);
    }
  }
}

/** The place-order jData: the fields of Kotak's documentation, plus our tag in `ig`. */
export function placeJData(order: PlaceOrder, contract: KotakContract): Record<string, string> {
  return {
    am: "NO",
    dq: "0",
    es: SEGMENT,
    mp: "0",
    pc: PRODUCT,
    pf: "N",
    pr: money(order.price),
    pt: order.orderType === "SL" ? "SL" : "L",
    qt: String(order.quantity),
    rt: order.validity,
    tp: order.orderType === "SL" && order.triggerPrice != null ? money(order.triggerPrice) : "0",
    ts: contract.tradingsymbol,
    tt: order.transactionType === "BUY" ? "B" : "S",
    ig: order.tag,
  };
}

/** The modify jData: Kotak wants the whole order back, with the changed fields changed. */
export function modifyJData(
  orderId: string,
  base: PlacedOrder,
  change: Parameters<Broker["modifyOrder"]>[1]
): Record<string, string> {
  const pt = change.orderType ? (change.orderType === "SL" ? "SL" : "L") : base.pt;
  const pr = change.price ?? base.pr;
  const tp = pt === "SL" ? (change.triggerPrice ?? base.tp) : 0;
  return {
    tk: base.tk,
    mp: "0",
    pc: base.pc,
    dd: "NA",
    dq: "0",
    vd: base.vd,
    ts: base.ts,
    tt: base.tt,
    pr: money(pr),
    tp: money(tp),
    qt: String(base.qt),
    no: orderId,
    es: base.es,
    pt,
    am: "NO",
  };
}

// ---------------------------------------------------------- order book rows

/** One row of Kotak's order book, as far as the desk reads it. All optional: Kotak omits freely. */
export interface KotakOrderRow {
  nOrdNo?: string | number;
  ordSt?: string;
  stat?: string;
  rejRsn?: string;
  GuiOrdId?: string;
  fldQty?: string | number;
  qty?: string | number;
  avgPrc?: string | number;
  prc?: string | number;
  trgPrc?: string | number;
  prcTp?: string;
  trdSym?: string;
  tok?: string | number;
  exSeg?: string;
  prod?: string;
  trnsTp?: string;
  vldt?: string;
}

/**
 * Kotak's order status in Kite's words. Only the words below are final or resting; every
 * other ("put order req received", "validation pending", "open pending", "modified",
 * "cancel pending", anything new) is passed on upper-cased, which the desk treats as
 * still in flight.
 */
export function kotakStatus(raw: unknown): string {
  const s = String(raw ?? "").trim().toLowerCase().replace(/[_\s]+/g, " ");
  switch (s) {
    case "complete":
    case "completed":
    case "traded":
    case "filled":
      return "COMPLETE";
    case "rejected":
      return "REJECTED";
    case "cancelled":
    case "canceled":
      return "CANCELLED";
    case "open":
      return "OPEN";
    case "trigger pending":
      return "TRIGGER PENDING";
    default:
      return s ? s.toUpperCase() : "UNKNOWN";
  }
}

const TAG_PATTERN = /M1\d{4}[ESX]\d{3}[A-Z0-9]*/;

/** Our tag out of GuiOrdId - as sent, or found inside it if Kotak ever decorates it. */
export function tagOf(guiOrdId: unknown): string | null {
  const s = typeof guiOrdId === "string" ? guiOrdId.trim() : "";
  if (!s) return null;
  return s.match(TAG_PATTERN)?.[0] ?? s;
}

function num(value: unknown): number {
  const n = typeof value === "number" ? value : Number.parseFloat(String(value ?? ""));
  return Number.isFinite(n) ? n : 0;
}

function text(value: unknown): string | null {
  const s = typeof value === "string" ? value.trim() : "";
  return s && s !== "--" && s.toUpperCase() !== "NA" ? s : null;
}

const ORDER_TYPES: Record<string, string> = { L: "LIMIT", SL: "SL", MKT: "MARKET", "SL-M": "SL-M" };

export function toBrokerOrder(row: KotakOrderRow): BrokerOrder {
  const prcTp = String(row.prcTp ?? "").toUpperCase();
  return {
    orderId: String(row.nOrdNo ?? ""),
    tag: tagOf(row.GuiOrdId),
    status: kotakStatus(row.ordSt ?? row.stat),
    statusMessage: text(row.rejRsn),
    filledQty: num(row.fldQty),
    averagePrice: num(row.avgPrc),
    orderType: ORDER_TYPES[prcTp] ?? prcTp,
    triggerPrice: num(row.trgPrc),
    price: num(row.prc),
  };
}

/** A position row from `/quick/user/positions`. */
export interface KotakPositionRow {
  exSeg?: string;
  prod?: string;
  trdSym?: string;
  flBuyQty?: string | number;
  flSellQty?: string | number;
  cfBuyQty?: string | number;
  cfSellQty?: string | number;
}

export function toBrokerPosition(row: KotakPositionRow, kiteSymbol: (kotak: string) => string): BrokerPosition {
  const kotakSymbol = String(row.trdSym ?? "");
  return {
    tradingsymbol: kiteSymbol(kotakSymbol),
    // The desk reconciles NFO rows; Kotak's F&O segment is nse_fo.
    exchange: row.exSeg === SEGMENT ? "NFO" : String(row.exSeg ?? ""),
    product: String(row.prod ?? ""),
    quantity: num(row.cfBuyQty) + num(row.flBuyQty) - num(row.cfSellQty) - num(row.flSellQty),
  };
}

// -------------------------------------------------------------------- calls

function orderHeaders(session: KotakSession): Record<string, string> {
  return {
    Authorization: requireKotakConfig().consumerKey,
    Sid: session.sid,
    Auth: session.token,
    "neo-fin-key": "neotradeapi",
  };
}

/**
 * Runs one order call with a session (logging in once more if Kotak says the session is
 * gone), and turns every failure into a BrokerError. `sent()` marks the moment the request
 * itself leaves: before it, nothing can have been placed.
 */
async function call<T>(work: (session: KotakSession, sent: () => void) => Promise<T>): Promise<T> {
  let left = false;
  try {
    return await withKotakSession((session) => work(session, () => (left = true)));
  } catch (err) {
    throw toBrokerError(err, left);
  }
}

export function toBrokerError(err: unknown, requestLeft: boolean): BrokerError {
  if (err instanceof BrokerError) return err;
  if (err instanceof KotakError) {
    const unanswered = requestLeft && (err.kind === "network" || err.kind === "server");
    const message = err.code && !err.message.includes(err.code) ? `${err.message} (code ${err.code})` : err.message;
    return new BrokerError(message, err.kind, !unanswered);
  }
  const message = err instanceof Error ? err.message : String(err);
  return new BrokerError(message, "Unknown", !requestLeft);
}

/** Kotak answers an empty book with stCode 5203, "No Data" - also for about a second after a place. */
function isNoData(err: unknown): boolean {
  return err instanceof KotakError && (err.code === "5203" || /no data/i.test(err.message));
}

async function rawOrders(session: KotakSession): Promise<KotakOrderRow[]> {
  try {
    const reply = await orderGate.run(() =>
      kotakRequest<{ data?: KotakOrderRow[] }>({
        url: `${session.baseUrl}/quick/user/orders`,
        headers: orderHeaders(session),
        timeoutMs: ORDER_TIMEOUT_MS,
      })
    );
    return Array.isArray(reply.body?.data) ? reply.body.data : [];
  } catch (err) {
    if (isNoData(err)) return [];
    throw err;
  }
}

function current(orderId: string): string {
  return orderState().alias.get(orderId) ?? orderId;
}

function fromRow(row: KotakOrderRow): PlacedOrder {
  return {
    tk: String(row.tok ?? ""),
    ts: String(row.trdSym ?? ""),
    es: String(row.exSeg ?? SEGMENT),
    pc: String(row.prod ?? PRODUCT),
    tt: String(row.trnsTp ?? ""),
    pt: String(row.prcTp ?? "L"),
    vd: String(row.vldt ?? "DAY"),
    qt: num(row.qty),
    pr: num(row.prc),
    tp: num(row.trgPrc),
    tick: null,
  };
}

export const kotakBroker: Broker = {
  async placeOrder(order) {
    return call(async (session, sent) => {
      const contract = await contractFor(session, order.tradingsymbol);
      checkAgainstContract(order, contract);
      const jData = placeJData(order, contract);
      sent();
      const reply = await orderGate.run(() =>
        kotakRequest<{ nOrdNo?: string | number }>({
          url: `${session.baseUrl}/quick/order/rule/ms/place`,
          method: "POST",
          headers: orderHeaders(session),
          form: { jData: JSON.stringify(jData) },
          timeoutMs: ORDER_TIMEOUT_MS,
        })
      );
      const id = reply.body?.nOrdNo != null ? String(reply.body.nOrdNo) : "";
      if (!id) throw new BrokerError("Kotak returned no order number", "NoOrderId", false);
      orderState().placed.set(id, {
        tk: contract.token,
        ts: contract.tradingsymbol,
        es: SEGMENT,
        pc: PRODUCT,
        tt: jData.tt,
        pt: jData.pt,
        vd: order.validity,
        qt: order.quantity,
        pr: order.price,
        tp: order.triggerPrice ?? 0,
        tick: contract.tickSize > 0 ? contract.tickSize : null,
      });
      return id;
    });
  },

  async modifyOrder(orderId, change) {
    await call(async (session, sent) => {
      const s = orderState();
      const id = current(orderId);
      let base = s.placed.get(id);
      if (!base) {
        // After a restart: read the order back from the book.
        const row = (await rawOrders(session)).find((r) => String(r.nOrdNo) === id);
        if (!row) throw new BrokerError(`order ${id} is not in Kotak's order book`, "NoOrder", true);
        base = fromRow(row);
      }
      if (base.tick) {
        for (const price of [change.price, change.triggerPrice]) {
          if (price != null && !onTick(price, base.tick)) {
            throw new BrokerError(`price ${price} is off Kotak's ${base.tick} tick for ${base.ts}`, "TickMismatch", true);
          }
        }
      }
      const jData = modifyJData(id, base, change);
      sent();
      const reply = await orderGate.run(() =>
        kotakRequest<{ nOrdNo?: string | number }>({
          url: `${session.baseUrl}/quick/order/vr/modify`,
          method: "POST",
          headers: orderHeaders(session),
          form: { jData: JSON.stringify(jData) },
          timeoutMs: ORDER_TIMEOUT_MS,
        })
      );
      const next: PlacedOrder = { ...base, pt: jData.pt, pr: Number(jData.pr), tp: Number(jData.tp) };
      const newId = reply.body?.nOrdNo != null ? String(reply.body.nOrdNo) : id;
      s.placed.set(newId, next);
      if (newId !== id) {
        // Not expected - Kotak's modify keeps the number - but if it ever changes, follow it.
        s.alias.set(orderId, newId);
        console.warn(`[kotak-live] modify of ${id} came back as order ${newId} - following the new number`);
      }
    });
  },

  /**
   * The order's state now, from the order book. Kotak's history endpoint lists every
   * transition but does not document their order; the book row is the current one.
   */
  async orderHistory(orderId) {
    return call(async (session) => {
      const id = current(orderId);
      const row = (await rawOrders(session)).find((r) => String(r.nOrdNo) === id);
      return row ? [{ ...toBrokerOrder(row), orderId }] : [];
    });
  },

  async orders() {
    return call(async (session) => (await rawOrders(session)).map(toBrokerOrder));
  },

  async positions() {
    return call(async (session) => {
      let rows: KotakPositionRow[] = [];
      try {
        const reply = await orderGate.run(() =>
          kotakRequest<{ data?: KotakPositionRow[] }>({
            url: `${session.baseUrl}/quick/user/positions`,
            headers: orderHeaders(session),
            timeoutMs: ORDER_TIMEOUT_MS,
          })
        );
        rows = Array.isArray(reply.body?.data) ? reply.body.data : [];
      } catch (err) {
        if (!isNoData(err)) throw err;
      }
      const map = orderState().kiteSymbol;
      return rows.map((row) => toBrokerPosition(row, (k) => map.get(k) ?? k));
    });
  },
};
