import { loadOptionUniverse, type OptionContract } from "../eod/chain";
import { readSession } from "../kite/session";
import { onKotakData } from "../marketData";
import { istDate } from "../strategy/ist";
import { BrokerError, type Broker } from "./types";

/**
 * TEMPORARY - REMOVE AFTER THE FULL MOVE TO KOTAK (Gaurav, 2026-12-23).
 *
 * While the desk's prices come from Kotak (MARKET_DATA=kotak) and Zerodha still trades real
 * money (until Kite ends on 7 Jan 2027), every signal names its option by Kotak's trading
 * symbol, which Zerodha does not know. This wraps the Zerodha broker so that:
 *
 *   - an order going out is sent under Zerodha's own symbol for the same contract
 *     (underlying + expiry + strike + CE/PE, from Kite's daily contract list), and
 *   - Zerodha's positions come back under Kotak's symbol, so the desk - which prices, trails
 *     and reconciles by the signal's symbol - sees one name throughout (orders carry no symbol).
 *
 * With MARKET_DATA=kite (the default) it passes everything straight through: nothing changes.
 *
 * To remove (P6 of the Kotak move): delete this file and test-kite-symbols.mjs, and in
 * execution/desk.ts put `broker: kiteBroker` back in liveDesk() and drop its `warmUp`; in
 * notify/loginReminder.ts drop the liveAllowed() exception.
 */

type Contract = OptionContract & { underlying: string };

interface Index {
  date: string;
  byKey: Map<string, Contract>;
  bySymbol: Map<string, Contract>;
}

export interface KiteSymbolDeps {
  /** Kite's option contracts for today, by underlying (needs the day's Kite sign-in). */
  kiteContracts: () => Promise<Map<string, OptionContract[]>>;
  /** The desk's (Kotak's) option contracts for today, by underlying. */
  deskContracts: () => Promise<Map<string, OptionContract[]>>;
  today: () => string;
}

interface State {
  kite: Promise<Index> | null;
  desk: Promise<Index> | null;
}

const ref = globalThis as typeof globalThis & { __kiteSymbols?: State; __kiteSymbolDeps?: KiteSymbolDeps };

function state(): State {
  return (ref.__kiteSymbols ??= { kite: null, desk: null });
}

/** Replaceable for tests. On globalThis, so every copy of this module sees the same one. */
export const kiteSymbolDeps: KiteSymbolDeps = (ref.__kiteSymbolDeps ??= {
  kiteContracts: async () => {
    const session = await readSession();
    if (!session) throw new BrokerError("No Kite session - sign in to Kite on the desk first", "NoSession", true);
    return loadOptionUniverse(session.accessToken);
  },
  deskContracts: async () => (await import("../kotak/market")).kotakOptionUniverse(),
  today: () => istDate(),
});

export function resetKiteSymbols(): void {
  ref.__kiteSymbols = undefined;
}

function keyOf(c: { underlying: string; expiry: string; strike: number; type: string }): string {
  return `${c.underlying}|${c.expiry}|${Math.round(c.strike * 100)}|${c.type}`;
}

async function indexOf(which: "kite" | "desk"): Promise<Index> {
  const s = state();
  const today = kiteSymbolDeps.today();
  const held = s[which];
  const current = held ? await held.catch(() => null) : null;
  if (current && current.date === today) return current;
  const load = (async (): Promise<Index> => {
    const universe = await (which === "kite" ? kiteSymbolDeps.kiteContracts() : kiteSymbolDeps.deskContracts());
    const byKey = new Map<string, Contract>();
    const bySymbol = new Map<string, Contract>();
    for (const [underlying, contracts] of universe) {
      for (const c of contracts) {
        const contract = { ...c, underlying };
        byKey.set(keyOf(contract), contract);
        bySymbol.set(c.tradingsymbol, contract);
      }
    }
    return { date: today, byKey, bySymbol };
  })();
  s[which] = load;
  load.catch(() => {
    if (s[which] === load) s[which] = null;
  });
  return load;
}

/** Zerodha's symbol for the desk's (Kotak) contract. Refused - nothing sent - when there is none. */
export async function kiteSymbolFor(deskSymbol: string): Promise<string> {
  const [desk, kite] = await Promise.all([indexOf("desk"), indexOf("kite")]);
  const contract = desk.bySymbol.get(deskSymbol);
  if (!contract) throw new BrokerError(`${deskSymbol} is not in Kotak's contract list today`, "NoContract", true);
  const match = kite.byKey.get(keyOf(contract));
  if (!match) {
    throw new BrokerError(
      `no Zerodha contract for ${deskSymbol} (${contract.underlying} ${contract.expiry} ${contract.strike} ${contract.type})`,
      "NoKiteContract",
      true
    );
  }
  if (match.lotSize !== contract.lotSize) {
    throw new BrokerError(
      `${deskSymbol}: lot size differs - Kotak ${contract.lotSize}, Zerodha ${match.lotSize} (${match.tradingsymbol}); not sent`,
      "LotMismatch",
      true
    );
  }
  return match.tradingsymbol;
}

/** The desk's (Kotak) symbol for a Zerodha symbol; the Zerodha symbol itself when it is not one of ours. */
async function deskSymbolFor(kiteSymbol: string): Promise<string> {
  const [desk, kite] = await Promise.all([indexOf("desk"), indexOf("kite")]);
  const contract = kite.bySymbol.get(kiteSymbol);
  return (contract && desk.byKey.get(keyOf(contract))?.tradingsymbol) ?? kiteSymbol;
}

/** Loads both contract lists before the first order, so an entry never waits for Kite's dump. */
export async function warmKiteSymbols(): Promise<void> {
  if (!onKotakData()) return;
  await Promise.all([indexOf("desk"), indexOf("kite")]);
}

/** The Zerodha broker, speaking Kotak's symbols while MARKET_DATA=kotak. See the note at the top. */
export function kiteBrokerOnDeskSymbols(base: Broker): Broker {
  return {
    async placeOrder(order) {
      if (!onKotakData()) return base.placeOrder(order);
      return base.placeOrder({ ...order, tradingsymbol: await kiteSymbolFor(order.tradingsymbol) });
    },
    // Orders are found by id and tag, never by symbol: nothing to translate.
    modifyOrder: (orderId, change) => base.modifyOrder(orderId, change),
    orderHistory: (orderId) => base.orderHistory(orderId),
    orders: () => base.orders(),
    async positions() {
      const rows = await base.positions();
      return onKotakData() ? Promise.all(rows.map(async (r) => ({ ...r, tradingsymbol: await deskSymbolFor(r.tradingsymbol) }))) : rows;
    },
  };
}
