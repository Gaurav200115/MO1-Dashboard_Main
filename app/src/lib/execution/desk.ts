import { sendTelegram } from "@/lib/notify/telegram";
import { istClock, istDate } from "@/lib/strategy/ist";
import { fetchPremiums, quoteKey, type PremiumQuote } from "@/lib/strategy/options";
import type { ExitReason, StrategyTrade } from "@/lib/strategy/types";
import { kiteBroker } from "./broker";
import { kiteBrokerOnDeskSymbols, warmKiteSymbols } from "./kiteSymbols";
import { kotakJournal, readDay, saveDay } from "./journal";
import { kotakBroker, registerKotakContract, warmKotakOrders } from "@/lib/kotak/orders";
import { kiteModeStore, kotakModeStore, LIVE_SETUPS, liveEntriesOn, liveMaxOpen, type ExecutionMode, type ModeStore } from "./mode";
import { DEFAULT_TICK, entryLimit, exitPrice, limitUnder, orderTag, stopPrices, tickDown } from "./orderMath";
import { accountOf, checkCapital, describeAccount, describeCapital, type Account } from "@/lib/strategy/capital";
import {
  BrokerError,
  type AlertLevel,
  type Broker,
  type BrokerOrder,
  type LivePosition,
} from "./types";

/** Zerodha's floor for MIS limit orders on an option: open interest of 500 lots. */
export const MIN_OI_LOTS = 500;

/** Open interest in lots, or null when it is not known (the order is then sent as before). */
export function oiLots(oi: number | null | undefined, lotSize: number | null | undefined): number | null {
  if (oi == null || !Number.isFinite(oi) || !lotSize || lotSize <= 0) return null;
  return oi / lotSize;
}

/**
 * The live desk: real orders at Zerodha, following the paper engine.
 *
 * The engine decides; this executes. It is told three things - a paper entry
 * opened, a paper stop trailed, a paper trade closed - and turns each into the
 * matching real order. It never decides to trade on its own, so a fault here
 * can cost a live trade but cannot invent one.
 *
 * The rules it keeps, all from the design doc:
 *
 *   - Entry: a LIMIT at the ask the paper entry was priced at, IOC - it fills
 *     now or is cancelled, and never rests. Sent once and never retried: a
 *     missed entry is a missed trade, and paper keeps the record of it.
 *   - No reply is not a refusal. An order that got no answer is looked up by its
 *     tag before anything else happens, because sending it again could buy twice.
 *   - On a fill, a stop-limit SELL is rested at the exchange at once - fill less
 *     R, limit half an R under that - so the position is protected even if this
 *     server dies. If it cannot be placed, the position is exited instead.
 *   - One sell order per position, ever. The trail modifies the stop; the exit
 *     modifies it again into a sell at the bid. A second sell beside a resting
 *     stop would, if both filled, leave the account short an option.
 *   - Zerodha's positions are the truth. Every minute they are compared with
 *     this record; a mismatch halts live entries and pages the phone.
 */

const TERMINAL = new Set(["COMPLETE", "REJECTED", "CANCELLED"]);
/** Statuses an exchange order settles into once Kite has finished validating it. */
const SETTLED = new Set(["COMPLETE", "REJECTED", "CANCELLED", "OPEN", "TRIGGER PENDING"]);

const ENTRY_WAIT_MS = 10_000;
const STOP_WAIT_MS = 3_000;
const EXIT_WAIT_MS = 3_000;
const POLL_MS = 500;
/**
 * The first 2 s of any wait on an order poll every 150 ms (2026-12-12): an IOC or a stop settles
 * in well under a second, and 500 ms between looks was up to half a second of not knowing. After
 * that it falls back to POLL_MS. 150 ms stays under Kite's 10 a second with the order gate.
 */
const FAST_POLL_MS = 150;
const FAST_POLL_FOR_MS = 2_000;
const LOOKUP_TRIES = 3;
const LOOKUP_GAP_MS = 2_000;
const LOOP_MS = 5_000;
const STOP_REFRESH_MS = 10_000;
const RECONCILE_MS = 60_000;
/** A position this fresh is skipped by reconciliation - Kite's positions lag a fill by a moment. */
const RECONCILE_SETTLE_MS = 30_000;
const QUOTE_FRESH_MS = 10_000;
const MAX_EXIT_ATTEMPTS = 5;

const ACTIVE: ReadonlySet<LivePosition["state"]> = new Set(["entering", "open", "closing"]);

export interface DeskDeps {
  broker: Broker;
  alert: (level: AlertLevel, text: string) => void;
  now: () => number;
  today: () => string;
  quotes: (keys: string[]) => Promise<Map<string, PremiumQuote>>;
  sleep: (ms: number) => Promise<void>;
  load: (tradingDate: string) => Promise<LivePosition[]>;
  persist: (tradingDate: string, positions: LivePosition[], changed?: LivePosition) => Promise<void>;
  entriesOn: () => Promise<boolean>;
  maxOpen: () => number;
  /** The real account the 2x account rule is read against (capital.ts) - LIVE_ACCOUNT_RUPEES. */
  account: () => Account;
  /** Starts the background loop. Tests pass a no-op and call `tick()` themselves. */
  schedule: (fn: () => void, ms: number) => (() => void) | null;
  /** Which broker this desk sends to, for its messages. Zerodha when absent. */
  venue?: Venue;
  /** This desk's switch. The Zerodha one (LIVE_ALLOWED, .kite/live/mode.json) when absent. */
  modeStore?: ModeStore;
  /** Told about a trade just before its entry is sent - the Kotak desk maps the contract here. */
  prepare?: (trade: StrategyTrade) => void;
  /** Run when the desk is live for the day, ahead of the first signal (the Kotak login and contract list). */
  warmUp?: () => Promise<void>;
}

/** The words a desk's messages use for its broker. */
export interface Venue {
  /** The broker: "refused by Zerodha", "Zerodha holds 250". */
  broker: string;
  /** Its API: "no reply from Kite". */
  api: string;
  /** Where to square off by hand. */
  app: string;
  /** Console prefix. */
  log: string;
}

export const ZERODHA_VENUE: Venue = { broker: "Zerodha", api: "Kite", app: "Kite app", log: "[live]" };
export const KOTAK_VENUE: Venue = { broker: "Kotak", api: "Kotak", app: "Kotak Neo app", log: "[kotak-live]" };

export interface DeskStatus {
  allowed: boolean;
  mode: ExecutionMode;
  halted: string | null;
  maxOpen: number;
  tradingDate: string;
  positions: LivePosition[];
}

export class LiveDesk {
  private positions: LivePosition[] = [];
  private loadedFor: string | null = null;
  private seq = 0;
  private readonly quotes = new Map<string, PremiumQuote>();
  private readonly stopCheckedAt = new Map<string, number>();
  /** Paper exits that arrived while the live entry was still in flight. */
  private readonly pendingExit = new Map<string, ExitReason>();
  private readonly busy = new Set<string>();
  private lastReconcile = 0;
  private stopLoop: (() => void) | null = null;
  private ticking = false;
  private announcedFor: string | null = null;

  constructor(private readonly deps: DeskDeps) {}

  private get v(): Venue {
    return this.deps.venue ?? ZERODHA_VENUE;
  }

  private get mode(): ModeStore {
    return this.deps.modeStore ?? kiteModeStore;
  }

  // ---------------------------------------------------------------- events

  /**
   * A paper entry just opened. Mirrors it with a real IOC buy if live entries are on.
   *
   * `onSent` is called the moment the buy has been handed to Kite, so the engine can hold its
   * own bookkeeping (paper record, journal, tick tape) until the order is out. It is not called
   * when no order goes out - the caller treats this promise settling as the same signal.
   */
  async onEntry(trade: StrategyTrade, quote: PremiumQuote, onSent?: () => void): Promise<void> {
    await this.ensureDay();
    this.remember(trade.instrument.tradingsymbol, quote);
    if (!(await this.deps.entriesOn())) return;
    if (this.find(trade._id)) return;
    // B only for real orders (mode.ts LIVE_SETUPS, 2026-12-30); A and C stay on paper.
    if (!LIVE_SETUPS.has(trade.setup)) {
      this.log(`${trade.symbol}: setup ${trade.setup} is paper only - live sends ${[...LIVE_SETUPS].join(", ")}`);
      return;
    }
    if (this.activeCount() >= this.deps.maxOpen()) {
      this.log(`${trade.symbol}: live cap of ${this.deps.maxOpen()} reached - paper only`);
      return;
    }
    if (quote.ask == null || !(quote.ask > 0)) return;

    // Zerodha refuses MIS limit orders on a contract with open interest under
    // 500 lots (MFSL, COLPAL, HAL, MUTHOOTFIN, PIIND so far). Checked on the
    // quote the entry is priced from - no extra request - and never sent.
    // Kite's OI is in units, like the exchange's, so lots = OI / lot size. Paper
    // keeps the trade, as it does for any refusal.
    const lots = oiLots(quote.oi, trade.instrument.lotSize);
    if (lots != null && lots < MIN_OI_LOTS) {
      this.log(
        `${trade.symbol}: OI ${Math.round(lots)} lots < ${MIN_OI_LOTS} - ` +
          (this.v === ZERODHA_VENUE ? "Zerodha blocks MIS limit orders, not sent" : "Zerodha's rule, kept on this desk too - not sent")
      );
      this.deps.alert(
        "info",
        `BUY ${trade.instrument.tradingsymbol} not sent: open interest ${Math.round(lots)} lots (${quote.oi} units), under Zerodha's ${MIN_OI_LOTS}-lot minimum for MIS. Paper keeps the trade.`
      );
      return;
    }

    const tick = trade.instrument.tickSize ?? DEFAULT_TICK;
    const limit = entryLimit(quote.ask, trade.riskPerUnit, tick);

    // The 2x account rule (capital.ts): the most this buy can cost, plus what live positions
    // already hold, must fit in half the account - the other half is the M2M reserve. Not sent
    // otherwise; paper keeps the trade, as it does for any refusal.
    const capital = checkCapital(this.deps.account(), this.heldPremium(), limit * trade.qty);
    if (!capital.ok) {
      this.log(`${trade.symbol}: not sent - ${describeCapital(capital)}`);
      this.deps.alert(
        "info",
        `BUY ${trade.instrument.tradingsymbol} not sent: ${describeCapital(capital)}. Paper keeps the trade.`
      );
      return;
    }

    this.deps.prepare?.(trade);
    const now = this.deps.now();
    const position: LivePosition = {
      tradeId: trade._id,
      tradingDate: this.loadedFor ?? this.deps.today(),
      strategyId: trade.strategyId,
      setup: trade.setup,
      symbol: trade.symbol,
      tradingsymbol: trade.instrument.tradingsymbol,
      qty: trade.qty,
      riskPerUnit: trade.riskPerUnit,
      tick,
      state: "entering",
      entry: {
        tag: this.nextTag("E", trade.symbol),
        orderId: null,
        ask: quote.ask,
        price: limit,
        status: "sending",
        reason: null,
        filledQty: 0,
        fillPrice: null,
        quoteAt: quote.at,
        sentAt: now,
        placedAt: null,
        ackAt: null,
        doneAt: null,
      },
      stop: null,
      exit: null,
      profit: null,
      updatedAt: now,
    };
    // In memory first - the tag a lost reply is looked up by lives here - then the order, then
    // the disk journal (2026-12-12: it used to be written before the order was sent). The
    // journal write starts in the same moment, so the gap is a few milliseconds.
    this.positions.push(position);
    this.ensureLoop();
    await this.sendEntry(position, onSent);
  }

  /** Sends the entry IOC held in `position.entry` and settles it. The only buy an entry sends. */
  private async sendEntry(position: LivePosition, onSent?: () => void): Promise<void> {
    try {
      position.entry.placedAt = this.deps.now();
      const placing = this.deps.broker.placeOrder({
        tradingsymbol: position.tradingsymbol,
        transactionType: "BUY",
        quantity: position.qty,
        orderType: "LIMIT",
        price: position.entry.price,
        validity: "IOC",
        tag: position.entry.tag,
      });
      onSent?.();
      // Bookkeeping after the order is out, never in front of it.
      const journalled = this.saveAfterSend(position);
      try {
        position.entry.orderId = await placing;
      } finally {
        await journalled;
      }
      position.entry.ackAt = this.deps.now();
      await this.save(position);
    } catch (err) {
      const e = asBrokerError(err);
      if (e.answered) {
        this.endEntry(position, "rejected", `${e.kind}: ${e.message}`);
        await this.save(position);
        this.deps.alert(
          "warning",
          `BUY ${position.tradingsymbol} x${position.qty} @ ${position.entry.price} refused by ${this.v.broker} - ${e.message}`
        );
        return;
      }
      position.entry.status = "unknown";
      position.entry.reason = `no reply: ${e.message}`;
      await this.save(position);
      this.deps.alert(
        "warning",
        `BUY ${position.tradingsymbol}: no reply from ${this.v.api} (${e.message}). Looking it up by tag ${position.entry.tag} before anything else.`
      );
      await this.resolveUnknownEntry(position);
      return;
    }

    const final = await this.waitFor(position.entry.orderId, ENTRY_WAIT_MS, TERMINAL);
    if (!final) {
      position.entry.status = "unknown";
      position.entry.reason = "no final status inside 10s";
      await this.save(position);
      this.deps.alert("warning", `BUY ${position.tradingsymbol}: still not final after 10s - watching it`);
      return;
    }
    await this.applyEntry(position, final);
  }

  /** The paper trade's stop moved up. Moves the exchange stop to match. */
  async onTrail(trade: StrategyTrade): Promise<void> {
    const position = this.find(trade._id);
    if (!position || position.state !== "open" || !position.stop?.orderId) return;
    if (position.stop.status !== "open") return;
    const tick = position.tick ?? DEFAULT_TICK;
    const trigger = tickDown(trade.stop, tick);
    if (trigger <= position.stop.trigger) return;
    const limit = limitUnder(trigger, position.riskPerUnit, tick);

    await this.withLock(position, async () => {
      try {
        await this.deps.broker.modifyOrder(position.stop!.orderId!, { triggerPrice: trigger, price: limit });
        position.stop!.trigger = trigger;
        position.stop!.limit = limit;
        position.stop!.modifications += 1;
        await this.save(position);
        this.deps.alert("info", `${position.tradingsymbol}: stop trailed to ${trigger} (limit ${limit})`);
      } catch (err) {
        // Most often the stop has just fired. Find out rather than guess.
        await this.refreshStop(position, true);
        if (position.state === "open") {
          this.deps.alert(
            "warning",
            `${position.tradingsymbol}: could not trail the stop to ${trigger} - ${asBrokerError(err).message}. The old stop at ${position.stop?.trigger} still stands.`
          );
        }
      }
    });
  }

  /** The paper trade closed. Takes the real position out with it. */
  async onExit(trade: StrategyTrade, quote: PremiumQuote | null, reason: ExitReason): Promise<void> {
    if (quote) this.remember(trade.instrument.tradingsymbol, quote);
    const position = this.find(trade._id);
    if (!position) return;
    if (position.state === "entering") {
      this.pendingExit.set(position.tradeId, reason);
      return;
    }
    if (position.state !== "open") return;
    await this.requestExit(position, reason);
  }

  /** Every price the engine reads for an open trade - cached, and checked against the stop. */
  async onQuote(trade: StrategyTrade, quote: PremiumQuote): Promise<void> {
    this.remember(trade.instrument.tradingsymbol, quote);
    const position = this.find(trade._id);
    if (!position || position.state !== "open" || position.stop?.status !== "open") return;
    if (quote.last >= position.stop.limit) return;
    // Traded below the stop's own limit: the stop may have triggered and not
    // filled. Settle what actually happened, then get out if still in.
    await this.refreshStop(position, true);
    if (position.state === "open") await this.requestExit(position, "gap-past-limit");
  }

  // ------------------------------------------------------------- controls

  async status(): Promise<DeskStatus> {
    await this.ensureDay();
    const state = await this.mode.read();
    return {
      allowed: this.mode.allowed(),
      mode: state.mode,
      halted: state.halted,
      maxOpen: this.deps.maxOpen(),
      tradingDate: this.loadedFor ?? this.deps.today(),
      positions: [...this.positions],
    };
  }

  /** The desk's switch. Live needs the server's permission and a typed confirmation. */
  async setMode(mode: ExecutionMode, confirm?: string): Promise<{ ok: true } | { ok: false; error: string }> {
    await this.ensureDay();
    if (mode === "live") {
      if (!this.mode.allowed()) return { ok: false, error: `${this.mode.allowedVar} is not set to true on the server.` };
      if (confirm !== "LIVE") return { ok: false, error: 'Type LIVE to confirm real orders.' };
    }
    const active = this.positions.filter((p) => ACTIVE.has(p.state));
    if (active.length > 0) {
      return {
        ok: false,
        error: `${active.length} live position(s) still open - let them close, or use the kill switch, before switching.`,
      };
    }
    const before = await this.mode.read();
    await this.mode.write({ mode, changedAt: this.deps.now(), halted: null });
    this.deps.alert(
      mode === "live" ? "warning" : "info",
      mode === "live"
        ? `Live orders switched ON from the desk (max ${this.deps.maxOpen()} open).`
        : `Live orders switched OFF from the desk${before.halted ? ` (was halted: ${before.halted})` : ""}. Paper continues.`
    );
    if (mode === "live") {
      this.ensureLoop();
      this.warm();
    }
    return { ok: true };
  }

  /** Off, and out: no new live entries, and every live position exited. */
  async kill(): Promise<{ exiting: number }> {
    await this.ensureDay();
    const state = await this.mode.read();
    await this.mode.write({ ...state, mode: "paper", changedAt: this.deps.now(), halted: "kill switch" });
    const active = this.positions.filter((p) => p.state === "open" || p.state === "closing");
    for (const p of this.positions) if (p.state === "entering") this.pendingExit.set(p.tradeId, "manual");
    this.deps.alert(
      "critical",
      `KILL SWITCH: live orders off, exiting ${active.length} live position(s). Paper continues.`
    );
    for (const position of active) {
      if (position.state === "open") await this.requestExit(position, "kill");
    }
    this.ensureLoop();
    return { exiting: active.length };
  }

  /** Once a morning: says out loud whether real orders are on today. */
  async announce(): Promise<void> {
    await this.ensureDay();
    // After a restart, positions still open or being exited need the loop
    // whatever the switch says - the kill switch turns it off mid-exit.
    if (this.positions.some((p) => ACTIVE.has(p.state))) this.ensureLoop();
    if (this.announcedFor === this.loadedFor) return;
    this.announcedFor = this.loadedFor;
    const state = await this.mode.read();
    if (state.mode !== "live") return;
    if (!this.mode.allowed()) {
      this.deps.alert("warning", `Live orders are switched on at the desk but ${this.mode.allowedVar} is not set - paper only today.`);
      return;
    }
    this.deps.alert(
      state.halted ? "warning" : "info",
      state.halted
        ? `Live orders are HALTED (${state.halted}). Switch them off and on again at the desk to resume.`
        : `Live orders ON today: max ${this.deps.maxOpen()} open, entries one IOC at the ask + 0.3R (no chase), contracts under 500 lots of OI skipped, MIS, exchange stop on every fill; ${describeAccount(this.deps.account())}.`
    );
    this.ensureLoop();
    if (!state.halted) this.warm();
  }

  /** The desk's warm-up, if it has one. Never throws: a failure here is said, and the first order tries again. */
  private warm(): void {
    if (!this.deps.warmUp) return;
    this.deps.warmUp().catch((err) => {
      const text = err instanceof Error ? err.message : String(err);
      this.log(`warm-up failed - ${text}`);
      this.deps.alert("warning", `${this.v.broker}: could not get ready for live orders (${text}). The first order will try again.`);
    });
  }

  // ---------------------------------------------------------------- loop

  /**
   * The background pass: settles entries left unknown, notices a stop that
   * fired at the exchange, retries exits that have not filled, and reconciles.
   */
  async tick(): Promise<void> {
    if (this.ticking) return;
    this.ticking = true;
    try {
      await this.ensureDay();
      for (const position of this.positions) {
        try {
          if (position.state === "entering" && position.entry.status === "unknown" && position.entry.orderId) {
            const last = await this.lastOrder(position.entry.orderId);
            if (last && TERMINAL.has(last.status)) await this.applyEntry(position, last);
          } else if (position.state === "open") {
            await this.refreshStop(position, false);
          } else if (position.state === "closing") {
            await this.workExit(position);
          }
        } catch (err) {
          this.log(`${position.tradingsymbol}: loop step failed - ${asBrokerError(err).message}`);
        }
      }
      if (this.deps.now() - this.lastReconcile >= RECONCILE_MS) await this.reconcile();
    } finally {
      this.ticking = false;
    }
  }

  /**
   * Zerodha's net positions against this record, for every contract the desk
   * has touched today. Anything else in the account is the person's own and is
   * left alone. A mismatch halts live entries; open positions keep their stops.
   */
  async reconcile(): Promise<string[]> {
    this.lastReconcile = this.deps.now();
    if (this.positions.length === 0) return [];

    const symbols = new Set(this.positions.map((p) => p.tradingsymbol));
    // A contract with anything in flight - an entry or exit being worked, or a
    // change too recent for Kite's positions to show - waits for the next pass.
    for (const p of this.positions) {
      const inFlight = p.state === "entering" || p.state === "closing";
      const recent = this.deps.now() - p.updatedAt < RECONCILE_SETTLE_MS;
      if (inFlight || recent) symbols.delete(p.tradingsymbol);
    }
    if (symbols.size === 0) return [];

    let net: Map<string, number>;
    try {
      net = new Map();
      for (const row of await this.deps.broker.positions()) {
        if (row.exchange !== "NFO") continue;
        net.set(row.tradingsymbol, (net.get(row.tradingsymbol) ?? 0) + row.quantity);
      }
    } catch (err) {
      this.log(`reconcile: positions call failed - ${asBrokerError(err).message}`);
      return [];
    }

    const problems: string[] = [];
    for (const symbol of symbols) {
      const expected = this.positions
        .filter((p) => p.tradingsymbol === symbol && p.state === "open")
        .reduce((sum, p) => sum + p.entry.filledQty, 0);
      const actual = net.get(symbol) ?? 0;
      if (actual !== expected) problems.push(`${symbol}: ${this.v.broker} holds ${actual}, desk expects ${expected}`);
    }

    if (problems.length > 0) {
      const state = await this.mode.read();
      const reason = `position mismatch - ${problems.join("; ")}`;
      if (state.halted !== reason) {
        await this.mode.write({ ...state, halted: reason });
        this.deps.alert(
          "critical",
          `${reason}. Live entries HALTED; stops already resting stay in place. Check ${this.v.api} positions, then use the kill switch or square off by hand.`
        );
      }
    }
    return problems;
  }

  // --------------------------------------------------------------- entry

  private async applyEntry(position: LivePosition, order: BrokerOrder): Promise<void> {
    if (position.state !== "entering") return;
    const filled = order.filledQty > 0;
    if (order.status === "COMPLETE" || filled) {
      position.entry.status = "filled";
      position.entry.filledQty = order.filledQty || position.qty;
      position.entry.fillPrice = order.averagePrice || position.entry.price;
      position.entry.doneAt = this.deps.now();
      position.entry.reason = order.status === "COMPLETE" ? null : `partly filled, then ${order.status}`;
      position.state = "open";
      // The fill is journalled by placeStop, right after the stop order goes out (2026-12-12:
      // nothing is written in front of the stop). The alert does not wait on Telegram.
      this.deps.alert(
        "info",
        `BUY filled ${position.tradingsymbol} x${position.entry.filledQty} @ ${position.entry.fillPrice} (ask ${position.entry.ask}, limit ${position.entry.price}). Placing the exchange stop.`
      );
      await this.placeStop(position);
      const wanted = this.pendingExit.get(position.tradeId);
      if (wanted && position.state === "open") {
        this.pendingExit.delete(position.tradeId);
        await this.requestExit(position, wanted);
      }
      return;
    }

    if (order.status === "REJECTED") {
      this.endEntry(position, "rejected", order.statusMessage ?? "rejected");
      await this.save(position);
      this.deps.alert(
        "warning",
        `BUY ${position.tradingsymbol} x${position.qty} @ ${position.entry.price} REJECTED - ${order.statusMessage ?? "no reason given"}`
      );
      return;
    }

    if (order.status === "CANCELLED") {
      // No seller at or under ask + 0.3R. There is no second order: the room a
      // chase used to add is already in this one.
      this.endEntry(position, "cancelled", order.statusMessage ?? "IOC: nothing at our price");
      await this.save(position);
      this.deps.alert(
        "info",
        `BUY ${position.tradingsymbol} not filled: no seller at or under ${position.entry.price} (ask ${position.entry.ask} + 0.3R). Paper keeps the trade.`
      );
    }
  }

  private endEntry(position: LivePosition, status: "rejected" | "cancelled" | "not-placed", reason: string) {
    position.entry.status = status;
    position.entry.reason = reason;
    position.entry.doneAt = this.deps.now();
    position.state = "not-entered";
    this.pendingExit.delete(position.tradeId);
  }

  private async resolveUnknownEntry(position: LivePosition): Promise<void> {
    for (let i = 0; i < LOOKUP_TRIES; i += 1) {
      await this.deps.sleep(LOOKUP_GAP_MS);
      let found: BrokerOrder | null = null;
      try {
        found = await this.findByTag(position.entry.tag);
      } catch (err) {
        this.log(`${position.tradingsymbol}: lookup by tag failed - ${asBrokerError(err).message}`);
        continue;
      }
      if (!found) continue;
      position.entry.orderId = found.orderId;
      await this.save(position);
      this.deps.alert("info", `BUY ${position.tradingsymbol}: found at ${this.v.broker} by its tag (order ${found.orderId}).`);
      const final = TERMINAL.has(found.status) ? found : await this.waitFor(found.orderId, ENTRY_WAIT_MS, TERMINAL);
      if (final) await this.applyEntry(position, final);
      return;
    }
    this.endEntry(position, "not-placed", `no reply, and not in ${this.v.broker}'s order book by its tag`);
    await this.save(position);
    this.deps.alert(
      "warning",
      `BUY ${position.tradingsymbol}: never reached ${this.v.broker} (not found by tag). Not retried - paper keeps the trade.`
    );
  }

  // ---------------------------------------------------------------- stop

  private async placeStop(position: LivePosition): Promise<void> {
    const { trigger, limit } = stopPrices(position.entry.fillPrice!, position.riskPerUnit, position.tick ?? DEFAULT_TICK);
    let lastError = "unknown";

    for (let attempt = 1; attempt <= 2; attempt += 1) {
      const tag = this.nextTag("S", position.symbol);
      position.stop = {
        tag,
        orderId: null,
        trigger,
        limit,
        status: "placing",
        reason: null,
        placedAt: this.deps.now(),
        modifications: 0,
      };

      let orderId: string | null = null;
      try {
        // The stop order first, its journal line straight after (2026-12-12).
        const placing = this.deps.broker.placeOrder({
          tradingsymbol: position.tradingsymbol,
          transactionType: "SELL",
          quantity: position.entry.filledQty,
          orderType: "SL",
          price: limit,
          triggerPrice: trigger,
          validity: "DAY",
          tag,
        });
        const journalled = this.saveAfterSend(position);
        try {
          orderId = await placing;
        } finally {
          await journalled;
        }
      } catch (err) {
        const e = asBrokerError(err);
        lastError = `${e.kind}: ${e.message}`;
        if (!e.answered) orderId = (await this.findByTag(tag).catch(() => null))?.orderId ?? null;
      }
      if (!orderId) continue;

      position.stop.orderId = orderId;
      const settled = await this.waitFor(orderId, STOP_WAIT_MS, SETTLED);
      if (settled && (settled.status === "REJECTED" || settled.status === "CANCELLED")) {
        lastError = settled.statusMessage ?? settled.status;
        continue;
      }
      if (settled?.status === "COMPLETE") {
        await this.close(position, settled.averagePrice, "stop");
        return;
      }
      position.stop.status = "open";
      await this.save(position);
      this.deps.alert(
        "info",
        `${position.tradingsymbol}: exchange stop resting - trigger ${trigger}, limit ${limit}.`
      );
      return;
    }

    if (position.stop) {
      position.stop.status = "failed";
      position.stop.reason = lastError;
    }
    await this.save(position);
    this.deps.alert(
      "critical",
      `${position.tradingsymbol}: NO STOP at the exchange (${lastError}). Exiting the position now.`
    );
    await this.requestExit(position, "stop-failed");
  }

  /** Asks Kite what became of the stop - throttled unless `force`. */
  private async refreshStop(position: LivePosition, force: boolean): Promise<void> {
    const stop = position.stop;
    if (!stop?.orderId || stop.status !== "open") return;
    const now = this.deps.now();
    if (!force && now - (this.stopCheckedAt.get(position.tradeId) ?? 0) < STOP_REFRESH_MS) return;
    this.stopCheckedAt.set(position.tradeId, now);

    const last = await this.lastOrder(stop.orderId);
    if (!last) return;
    if (last.status === "COMPLETE") {
      await this.close(position, last.averagePrice, "stop");
      this.deps.alert(
        "info",
        `${position.tradingsymbol}: stopped out at the exchange @ ${last.averagePrice} - P&L ₹${Math.round(position.profit ?? 0)}.`
      );
    } else if (last.status === "REJECTED" || last.status === "CANCELLED") {
      stop.status = "failed";
      stop.reason = last.statusMessage ?? last.status;
      await this.save(position);
      this.deps.alert(
        "critical",
        `${position.tradingsymbol}: exchange stop ${last.status} (${stop.reason}). Exiting the position now.`
      );
      await this.requestExit(position, "stop-failed");
    }
  }

  // ---------------------------------------------------------------- exit

  private async requestExit(position: LivePosition, reason: NonNullable<LivePosition["exit"]>["reason"]) {
    if (position.state === "closed" || position.state === "not-entered") return;
    if (!position.exit) {
      position.exit = {
        tag: position.stop?.tag ?? "",
        orderId: null,
        reason,
        requestedAt: this.deps.now(),
        price: null,
        fillPrice: null,
        attempts: 0,
        doneAt: null,
      };
    }
    position.state = "closing";
    await this.save(position);
    this.ensureLoop();
    await this.workExit(position);
  }

  /**
   * One attempt to get out. While a stop is resting, the exit is that same
   * order modified into a sell at the bid; only with no stop to modify is a
   * fresh sell placed. Each further attempt gives up a little more on price.
   */
  private async workExit(position: LivePosition): Promise<void> {
    if (position.state !== "closing" || !position.exit) return;
    await this.withLock(position, async () => {
      const exit = position.exit!;
      const stop = position.stop;

      // The stop may have filled on its own since the exit was asked for.
      if (stop?.orderId && (stop.status === "open" || stop.status === "exiting")) {
        const last = await this.lastOrder(stop.orderId).catch(() => null);
        if (last?.status === "COMPLETE") {
          await this.close(position, last.averagePrice, stop.status === "open" ? "stop" : "exit");
          return;
        }
      }

      const quote = await this.quoteFor(position.tradingsymbol);
      const fallback = position.entry.fillPrice ?? position.entry.price;
      const price = exitPrice(quote?.bid ?? null, quote?.last ?? fallback, exit.attempts, position.tick ?? DEFAULT_TICK);

      let orderId: string | null = null;
      try {
        if (stop?.orderId && (stop.status === "open" || stop.status === "exiting")) {
          await this.deps.broker.modifyOrder(stop.orderId, { orderType: "LIMIT", price });
          stop.status = "exiting";
          stop.modifications += 1;
          orderId = stop.orderId;
          exit.tag = stop.tag;
        } else if (exit.orderId) {
          await this.deps.broker.modifyOrder(exit.orderId, { price });
          orderId = exit.orderId;
        } else {
          exit.tag = this.nextTag("X", position.symbol);
          orderId = await this.deps.broker.placeOrder({
            tradingsymbol: position.tradingsymbol,
            transactionType: "SELL",
            quantity: position.entry.filledQty,
            orderType: "LIMIT",
            price,
            validity: "DAY",
            tag: exit.tag,
          });
        }
      } catch (err) {
        const e = asBrokerError(err);
        exit.attempts += 1;
        await this.save(position);
        // A stop that filled between our check and the modify refuses the modify.
        if (stop?.orderId) {
          const last = await this.lastOrder(stop.orderId).catch(() => null);
          if (last?.status === "COMPLETE") {
            await this.close(position, last.averagePrice, "stop");
            return;
          }
        }
        if (!e.answered && !exit.orderId && exit.tag) {
          const found = await this.findByTag(exit.tag).catch(() => null);
          if (found) exit.orderId = found.orderId;
        }
        if (exit.attempts >= MAX_EXIT_ATTEMPTS) {
          this.deps.alert(
            "critical",
            `${position.tradingsymbol}: exit not going through after ${exit.attempts} tries (${e.message}). Square it off in the ${this.v.app}.`
          );
        }
        return;
      }

      exit.orderId = orderId;
      exit.price = price;
      exit.attempts += 1;
      await this.save(position);

      const done = orderId ? await this.waitFor(orderId, EXIT_WAIT_MS, TERMINAL) : null;
      if (done?.status === "COMPLETE") {
        await this.close(position, done.averagePrice, "exit");
      } else if (exit.attempts === MAX_EXIT_ATTEMPTS) {
        this.deps.alert(
          "critical",
          `${position.tradingsymbol}: exit still not filled after ${exit.attempts} tries at down to ${price}. Square it off in the ${this.v.app}.`
        );
      }
    });
  }

  private async close(position: LivePosition, fillPrice: number, how: "stop" | "exit"): Promise<void> {
    if (position.state === "closed") return;
    const now = this.deps.now();
    if (!position.exit) {
      position.exit = {
        tag: position.stop?.tag ?? "",
        orderId: position.stop?.orderId ?? null,
        reason: "stop",
        requestedAt: now,
        price: position.stop?.limit ?? null,
        fillPrice: null,
        attempts: 0,
        doneAt: null,
      };
    }
    position.exit.fillPrice = fillPrice;
    position.exit.doneAt = now;
    if (position.stop && how === "stop") position.stop.status = "complete";
    position.state = "closed";
    position.profit = (fillPrice - (position.entry.fillPrice ?? position.entry.price)) * position.entry.filledQty;
    await this.save(position);
    if (how === "exit") {
      this.deps.alert(
        "info",
        `SELL filled ${position.tradingsymbol} x${position.entry.filledQty} @ ${fillPrice} (${position.exit.reason}) - P&L ₹${Math.round(position.profit)}.`
      );
    }
  }

  // ------------------------------------------------------------- helpers

  private async ensureDay(): Promise<void> {
    const today = this.deps.today();
    if (this.loadedFor === today) return;
    this.positions = await this.deps.load(today);
    this.loadedFor = today;
    this.seq = 0;
    for (const p of this.positions) {
      for (const tag of [p.entry.tag, p.stop?.tag, p.exit?.tag]) {
        const n = tag ? Number.parseInt(tag.slice(7, 10), 10) : NaN;
        if (Number.isFinite(n)) this.seq = Math.max(this.seq, n);
      }
    }
  }

  private ensureLoop(): void {
    if (this.stopLoop) return;
    this.stopLoop = this.deps.schedule(() => void this.tick(), LOOP_MS);
  }

  private nextTag(kind: "E" | "S" | "X", symbol: string): string {
    this.seq += 1;
    return orderTag(this.loadedFor ?? this.deps.today(), kind, this.seq, symbol);
  }

  private find(tradeId: string): LivePosition | undefined {
    return this.positions.find((p) => p.tradeId === tradeId);
  }

  private activeCount(): number {
    return this.positions.filter((p) => ACTIVE.has(p.state)).length;
  }

  /**
   * Premium the live positions hold: a filled entry at its fill, one still in flight at its limit
   * (the most it can cost) - the 2x account rule's "already open".
   */
  private heldPremium(): number {
    let sum = 0;
    for (const p of this.positions) {
      if (!ACTIVE.has(p.state)) continue;
      const qty = p.entry.filledQty > 0 ? p.entry.filledQty : p.qty;
      sum += (p.entry.fillPrice ?? p.entry.price) * qty;
    }
    return sum;
  }

  private remember(tradingsymbol: string, quote: PremiumQuote): void {
    this.quotes.set(tradingsymbol, quote);
  }

  private async quoteFor(tradingsymbol: string): Promise<PremiumQuote | null> {
    const cached = this.quotes.get(tradingsymbol);
    if (cached && this.deps.now() - cached.at <= QUOTE_FRESH_MS) return cached;
    try {
      const key = quoteKey({ tradingsymbol });
      const fresh = (await this.deps.quotes([key])).get(key) ?? null;
      if (fresh) this.remember(tradingsymbol, fresh);
      return fresh ?? cached ?? null;
    } catch {
      return cached ?? null;
    }
  }

  private async save(position: LivePosition): Promise<void> {
    position.updatedAt = this.deps.now();
    await this.deps.persist(position.tradingDate, this.positions, position);
  }

  /**
   * The journal write that follows an order already sent. A failure is logged, never thrown:
   * the order is at Zerodha whatever the disk did, and the fill must still be handled.
   */
  private async saveAfterSend(position: LivePosition): Promise<void> {
    try {
      await this.save(position);
    } catch (err) {
      this.log(`${position.tradingsymbol}: journal write failed after sending - ${err instanceof Error ? err.message : String(err)}`);
    }
  }

  private async withLock(position: LivePosition, work: () => Promise<void>): Promise<void> {
    if (this.busy.has(position.tradeId)) return;
    this.busy.add(position.tradeId);
    try {
      await work();
    } finally {
      this.busy.delete(position.tradeId);
    }
  }

  private async lastOrder(orderId: string): Promise<BrokerOrder | null> {
    const history = await this.deps.broker.orderHistory(orderId);
    return history.at(-1) ?? null;
  }

  private async findByTag(tag: string): Promise<BrokerOrder | null> {
    const book = await this.deps.broker.orders();
    return book.filter((o) => o.tag === tag).at(-1) ?? null;
  }

  /** Polls an order until its status is one of `until`, or the time runs out (null). */
  private async waitFor(orderId: string, timeoutMs: number, until: ReadonlySet<string>): Promise<BrokerOrder | null> {
    const started = this.deps.now();
    const deadline = started + timeoutMs;
    for (;;) {
      const last = await this.lastOrder(orderId).catch(() => null);
      if (last && until.has(last.status)) return last;
      const now = this.deps.now();
      if (now >= deadline) return null;
      await this.deps.sleep(now - started < FAST_POLL_FOR_MS ? FAST_POLL_MS : POLL_MS);
    }
  }

  private log(text: string): void {
    console.warn(`${this.v.log} ${text}`);
  }
}

function asBrokerError(err: unknown): BrokerError {
  if (err instanceof BrokerError) return err;
  return new BrokerError(err instanceof Error ? err.message : String(err), "Unknown", false);
}

// ------------------------------------------------------------- the singleton

const LEVEL_MARK: Record<AlertLevel, string> = { critical: "🔴 CRITICAL", warning: "🟠 WARNING", info: "🟢" };

function alert(level: AlertLevel, text: string): void {
  const line = `MO1 LIVE ${LEVEL_MARK[level]} ${istClock(Date.now())}\n${text}`;
  (level === "info" ? console.log : console.warn)(`[live] ${level}: ${text}`);
  void sendTelegram(line).then((result) => {
    if (!result.ok) console.warn(`[live] telegram failed: ${result.reason}`);
  });
}

/** The Kotak desk's alerts: the same levels, under their own header so the two never read alike. */
function kotakAlert(level: AlertLevel, text: string): void {
  const line = `MO1 KOTAK LIVE ${LEVEL_MARK[level]} ${istClock(Date.now())}\n${text}`;
  (level === "info" ? console.log : console.warn)(`[kotak-live] ${level}: ${text}`);
  void sendTelegram(line).then((result) => {
    if (!result.ok) console.warn(`[kotak-live] telegram failed: ${result.reason}`);
  });
}

const globalRef = globalThis as typeof globalThis & { __liveDesk?: LiveDesk; __kotakDesk?: LiveDesk };

function everyMs(fn: () => void, ms: number): () => void {
  const timer = setInterval(fn, ms);
  timer.unref();
  return () => clearInterval(timer);
}

/** The one live desk for this process. */
export function liveDesk(): LiveDesk {
  globalRef.__liveDesk ??= new LiveDesk({
    // TEMPORARY until Kite ends (7 Jan 2027): with MARKET_DATA=kotak, orders go to Zerodha under
    // Zerodha's own symbol for the Kotak contract (execution/kiteSymbols.ts). Remove at the full move.
    broker: kiteBrokerOnDeskSymbols(kiteBroker),
    warmUp: warmKiteSymbols,
    alert,
    now: () => Date.now(),
    today: () => istDate(),
    quotes: fetchPremiums,
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    load: readDay,
    persist: saveDay,
    entriesOn: liveEntriesOn,
    maxOpen: liveMaxOpen,
    account: () => accountOf("live"),
    schedule: (fn, ms) => {
      const timer = setInterval(fn, ms);
      timer.unref();
      return () => clearInterval(timer);
    },
  });
  return globalRef.__liveDesk;
}

/**
 * The Kotak desk (Stage 1 of the Kotak move, 2026-12-21): the same rules as the Zerodha
 * desk, the same signals, sent to Kotak Neo instead. Everything that could let one broker
 * act for the other is its own - the switch (KOTAK_LIVE_ALLOWED, .kite/live-kotak/mode.json),
 * the cap, the kill switch, the journal (.kite/live-kotak/, Mongo kotak_live_orders) and the
 * alerts. Prices are Zerodha's until the switch-over (Gaurav, 2026-12-21): one NSE book, and
 * the paper engine already reads it. The 500-lot open-interest floor and the 2x account rule
 * apply here as on Zerodha, so both desks see exactly the same signals.
 */
export function kotakDesk(): LiveDesk {
  globalRef.__kotakDesk ??= new LiveDesk({
    broker: kotakBroker,
    alert: kotakAlert,
    now: () => Date.now(),
    today: () => istDate(),
    quotes: fetchPremiums,
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    load: kotakJournal.readDay,
    persist: kotakJournal.saveDay,
    entriesOn: kotakModeStore.entriesOn,
    maxOpen: kotakModeStore.maxOpen,
    // KOTAK_LIVE_ACCOUNT_RUPEES, or LIVE_ACCOUNT_RUPEES while that is unset (2026-12-22).
    account: () => accountOf("kotak"),
    schedule: everyMs,
    venue: KOTAK_VENUE,
    modeStore: kotakModeStore,
    prepare: (trade) =>
      registerKotakContract(trade.instrument.tradingsymbol, {
        underlying: trade.symbol,
        expiry: trade.instrument.expiry,
        strike: trade.instrument.strike,
        type: trade.instrument.type,
      }),
    warmUp: async () => {
      await warmKotakOrders();
    },
  });
  return globalRef.__kotakDesk;
}
