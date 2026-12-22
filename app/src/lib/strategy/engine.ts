import type { ConfirmedLevel } from "@/lib/eod/confluence";
import { adrFromCandles } from "@/lib/eod/adr";
import { readLatestReport } from "@/lib/eod/report";
import type { EodReport } from "@/lib/eod/types";
import { getFeed } from "@/lib/kite/feed";
import { dailyCandles, NoSessionError } from "@/lib/kite/history";
import { dataSessionReady, marketData } from "@/lib/marketData";
import { kotakDesk, liveDesk } from "@/lib/execution/desk";
import { mongoMessage } from "@/lib/mongo";
import { readCoverage } from "@/lib/backtest/store";
import { BarEngine } from "./bars";
import { istClock, istDate, istMinutes, parseIstTime } from "./ist";
import { buildWatchPlan, toTriggerLevel, type SymbolPlan, type WatchPlan } from "./levels";
import { fetchPremiums, fillPrice, preloadOptionUniverse, quoteKey, resolveAtm, type PremiumQuote } from "./options";
import { recordSignal } from "./signalTape";
import { atrOf } from "./atr";
import {
  breakevenStop,
  evaluateTrade,
  planAtrStop,
  profitAt,
  riskFor,
  sizeAtrTrade,
  sizeTrade,
} from "./position";
import { assessBook, describeRejection } from "./tradeable";
import { accountOf, checkCapital, describeAccount, describeCapital } from "./capital";
import { activeStrategies, MAX_OPEN_POSITIONS } from "./registry";
import { usesAdr } from "./ruler";
import { evaluateSymbol, initialState, type Signal, type SymbolState } from "./signals";
import { MinuteCloser } from "./minuteClose";
import {
  ensureIndexes,
  insertTrade,
  openTrades,
  syncStrategies,
  tradesOn,
  tradeId,
  updateTrade,
} from "./store";
import type {
  EngineSnapshot,
  EngineStatus,
  ExitReason,
  StrategyDefinition,
  StrategyTrade,
  SymbolStatus,
} from "./types";

export type { EngineSnapshot, EngineStatus, SymbolStatus } from "./types";

/**
 * The live runtime: overnight levels in, paper trades out.
 *
 * One engine per strategy, all of them sharing the tick feed and one bar
 * builder per (interval, period) they ask for. Everything it records is paper —
 * a "fill" here is a live premium read at the moment the rule fired, kept so the
 * rule can be judged on something better than memory. When live orders are
 * switched on, the live desk (lib/execution) mirrors each paper entry, trail and
 * exit as real orders at Zerodha; paper stays the record either way.
 *
 * Two clocks matter and they are not the same one. Entries close at the
 * strategy's cutoff; positions already open keep running to their stop or to the
 * flatten time. Conflating the two would have the cutoff silently close winners.
 */

/** How often open positions are re-priced. One batched quote call per tick. */
const TRACK_MS = 2_000;

/**
 * How often an engine checks whether a Kite session has appeared for symbols
 * whose EMA warm-up failed for lack of one. The check is a file read; history is
 * only fetched once a session exists.
 */
const REWARM_MS = 30_000;
const NO_SESSION = "no Kite session";
/**
 * MARKET_DATA=kotak only (2026-12-22): a warm-up that failed for a passing reason (a timeout, a
 * busy history API) is tried again this many times a day, this far apart. Kite mode is unchanged.
 */
const TRANSIENT_RETRIES = 5;
const TRANSIENT_RETRY_MS = 120_000;

/** A warm-up failure that another try might fix: not a missing session, not too little history. */
export function transientWarmupFailure(reason: string | null | undefined): boolean {
  if (!reason) return false;
  return (
    reason !== NO_SESSION &&
    reason !== "EMA did not warm" &&
    !/^only \d+ settled bars/.test(reason) &&
    !reason.startsWith("fewer than ")
  );
}

/**
 * Minute-close rules decide this long after each minute boundary (2026-12-12). Until then a
 * timer swept every second, so a minute was decided anywhere up to 1 s late - on top of the 500 ms
 * browser batch the ticks used to come in on. 50 ms leaves room for a timer that fires a touch
 * early; a tick arriving after the boundary belongs to the next minute by its arrival time anyway.
 */
const MINUTE_CLOSE_LAG_MS = 50;

/**
 * The desk's open positions, shared by every engine.
 *
 * The cap is on the account, not on the rule, so it cannot live inside an
 * engine: two engines each politely holding to three would put six positions on.
 *
 * Reservations are the load-bearing part. Opening a position means resolving a
 * contract and quoting it, which is two round trips, and the tick stream keeps
 * arriving throughout — so without counting in-flight entries against the cap,
 * the long and the short rule can both look at two open positions, both decide
 * there is room, and both open the fourth.
 */
class PositionBook {
  /** Open paper trades: trade id -> its strategy and the premium it holds (entry x qty). */
  private readonly open = new Map<string, { strategyId: string; premium: number }>();
  private readonly pending = new Set<string>();

  constructor(private readonly cap: number) {}

  size(): number {
    return this.open.size + this.pending.size;
  }

  hasRoom(): boolean {
    return this.size() < this.cap;
  }

  limit(): number {
    return this.cap;
  }

  /** Claims a slot for an entry that is about to be attempted. */
  reserve(key: string): boolean {
    if (this.pending.has(key) || !this.hasRoom()) return false;
    this.pending.add(key);
    return true;
  }

  release(key: string): void {
    this.pending.delete(key);
  }

  /** Keyed on trade id, so re-adopting the same position twice cannot double-count. */
  add(tradeId: string, strategyId: string, premium: number): void {
    this.open.set(tradeId, { strategyId, premium });
  }

  /** Premium held in open paper trades, desk-wide - what the 2x account rule counts (capital.ts). */
  heldPremium(): number {
    let sum = 0;
    for (const t of this.open.values()) sum += t.premium;
    return sum;
  }

  remove(tradeId: string): void {
    this.open.delete(tradeId);
  }
}

export class StrategyEngine {
  private status: EngineStatus = "idle";
  private detail: string | null = null;
  private tradingDate: string | null = null;
  private report: EodReport | null = null;
  private plan: WatchPlan | null = null;

  private readonly states = new Map<string, SymbolState>();
  private readonly plans = new Map<string, SymbolPlan>();
  private readonly open = new Map<string, StrategyTrade>();
  /** Symbols with an entry in flight, so one signal cannot open two positions. */
  private readonly opening = new Set<string>();

  private openedToday = 0;
  /** Signals turned away by the book checks, counted by reason. */
  private readonly rejected = new Map<string, number>();
  private lastSignalAt: number | null = null;
  private readonly errors: string[] = [];

  private unsubscribe: (() => void) | null = null;
  private tracker: NodeJS.Timeout | null = null;
  /**
   * v12 / v8 (`signalOn: "minute-close"`): each stock's open 1-minute candle - its minute and last
   * price. The signal is decided once the minute has ended, on that last price, as the backtest
   * decides on 1-minute closes. A timer closes the candles of stocks that stopped ticking.
   */
  private readonly minute = new MinuteCloser((symbol, close, start, low, high) =>
    this.decide(symbol, close, start, low, high)
  );
  private minuteTimer: NodeJS.Timeout | null = null;
  private rewarmer: NodeJS.Timeout | null = null;
  private starting: Promise<void> | null = null;
  private warming: Promise<void> | null = null;
  /** A warm-up was asked for while one was running; run one more pass after it. */
  private warmAgain = false;
  /** Kotak mode: today's retries of warm-ups that failed for a passing reason. */
  private transientRetry = { date: "", count: 0, lastAt: 0 };
  /**
   * ADR rules: symbols whose ADR is still missing after warm-up, and why. Only
   * "no Kite session" is retried — too little history does not fix itself
   * during the day.
   */
  private readonly adrMissing = new Map<string, string>();
  private trackingNow = false;

  private readonly cutoffMin: number;
  private readonly flattenMin: number;
  /** The legs this strategy runs, so one engine cannot fire another's setups. */
  private readonly setupIds: ReadonlySet<string>;

  constructor(
    private readonly strategy: StrategyDefinition,
    private readonly bars: BarEngine
  ) {
    this.cutoffMin = parseIstTime(strategy.params.entryCutoffIst);
    this.flattenMin = parseIstTime(strategy.params.flattenIst);
    this.setupIds = new Set(strategy.setups.map((setup) => setup.id));
  }

  snapshot(): EngineSnapshot {
    return {
      strategyId: this.strategy.id,
      strategyName: this.strategy.name,
      version: this.strategy.version,
      status: this.status,
      detail: this.detail,
      tradingDate: this.tradingDate,
      basedOn: this.plan?.basedOn ?? null,
      watching: this.plans.size,
      emaReady: this.bars.readyCount(),
      entriesOpen: this.entriesOpen(),
      entryCutoffIst: this.strategy.params.entryCutoffIst,
      openTrades: this.open.size,
      deskOpenTrades: book().size(),
      deskMaxOpen: book().limit(),
      rejected: Object.fromEntries(this.rejected),
      tradesToday: this.openedToday,
      lastSignalAt: this.lastSignalAt,
      errors: this.errors.slice(-5),
    };
  }

  /** Per-symbol machine state, for the status panel. */
  symbolStatuses(): SymbolStatus[] {
    const out: SymbolStatus[] = [];
    for (const [symbol, plan] of this.plans) {
      const state = this.states.get(symbol);
      const bars = this.bars.get(symbol);
      if (!state) continue;
      out.push({
        symbol,
        name: plan.name,
        phaseA: state.phaseA,
        phaseB: state.phaseB,
        phaseC: state.phaseC,
        note: state.note,
        ltp: state.lastLtp,
        ema: bars?.emaValue ?? null,
        emaReady: Boolean(bars?.seeded && bars.emaValue != null),
        majorResistance: plan.majorResistance?.pivotValue ?? null,
        majorSupport: plan.majorSupport?.pivotValue ?? null,
      });
    }
    return out;
  }

  /** Idempotent, and safe to call from a request handler as well as from boot. */
  async start(): Promise<EngineSnapshot> {
    if (this.starting) {
      await this.starting;
      return this.snapshot();
    }

    /*
     * A running engine is not necessarily a current one. The morning sign-in
     * calls this on a process that may have booted before the token existed, or
     * yesterday, and returning early here is what left a whole session with no
     * EMA ready: every warm-up had failed for lack of a session, and nothing ever
     * asked again. So a running engine is rebooted when its day or its levels
     * are out of date, and otherwise re-warmed.
     */
    if (this.status === "running") {
      const reason = await this.staleness();
      if (!reason) {
        void this.warm();
        return this.snapshot();
      }
      console.log(`[strategy:${this.strategy.id}] rebooting — ${reason}`);
      this.stop();
    }

    this.starting = this.boot().finally(() => {
      this.starting = null;
    });
    await this.starting;
    return this.snapshot();
  }

  private async boot(): Promise<void> {
    this.status = "starting";
    this.detail = null;
    // Notes describe the boot that produced them. Carrying yesterday's warm-up
    // failures into today's status panel would report problems that are no
    // longer true, which is worse than reporting none.
    this.errors.length = 0;
    this.rejected.clear();

    // A reboot of a running engine starts from the store, not from memory:
    // resume() re-adopts today's open positions and settles older ones, so
    // yesterday's positions and count must not survive into today.
    for (const id of this.open.keys()) book().remove(id);
    this.open.clear();
    this.openedToday = 0;

    const today = istDate();
    const report = await readLatestReport();

    if (!report) {
      this.status = "no-levels";
      this.detail = "No EOD report yet — the confluence scan has not run.";
      return;
    }

    /*
     * The levels must come from a session that has finished. Comparing against
     * `basedOn` rather than `computedFor` on purpose: computedFor is the next
     * weekday, which is a caption and is wrong across exchange holidays, while
     * "derived from a session before today" is the condition that actually has
     * to hold.
     */
    if (report.basedOn >= today) {
      this.status = "no-levels";
      this.detail = `Latest report is based on ${report.basedOn}, which is not a completed prior session.`;
      return;
    }
    if (!report.verifiedAt) {
      this.note(
        `levels for ${report.basedOn} are still provisional — Kite had not finalised the daily candle when they were computed`
      );
    }
    if (report.computedFor !== today) {
      this.note(`report was computed for ${report.computedFor}, trading it on ${today}`);
    }

    this.report = report;
    this.tradingDate = today;
    this.plan = buildWatchPlan(report, this.strategy.params);

    this.plans.clear();
    this.states.clear();
    this.adrMissing.clear();
    // v12 / v8: only the backtest archive's liquid top-100 for the month.
    const liquid = this.strategy.params.liquidUniverseOnly ? await this.liquidUniverse() : null;
    let outside = 0;
    for (const plan of this.plan.plans) {
      if (!this.tradeable(plan)) continue;
      if (liquid && !liquid.has(plan.symbol)) {
        outside += 1;
        continue;
      }
      this.plans.set(plan.symbol, plan);
      this.states.set(plan.symbol, initialState(plan));
      this.bars.track(plan.symbol);
    }

    if (liquid && outside > 0) {
      this.note(`${outside} stocks with levels are outside the liquid top-${liquid.size} and are not traded`);
    }

    if (this.plans.size === 0) {
      this.status = "no-levels";
      const thresholds = this.strategy.params.pivotMinSkew
        ? "per-pivot skew"
        : `${this.strategy.params.resistanceSkew}x / ${this.strategy.params.supportSkew}x`;
      this.detail = `No stock in ${report.basedOn} has a level clearing the skew thresholds (${thresholds}).`;
      return;
    }

    await this.resume();

    this.bars.start();
    if (!this.unsubscribe) {
      /*
       * Minute-close rules (v12 / v8 on) read every tick as it arrives, stamped with its arrival
       * time: all a tick does is update its stock's open 1-minute candle (O(1)), and the signal
       * is still decided once a minute per stock. Tick rules keep the 500 ms batch.
       */
      this.unsubscribe =
        this.strategy.params.signalOn === "minute-close"
          ? getFeed().onTick((quote, arrivedAt) => this.minute.tick(quote.symbol, quote.ltp, arrivedAt))
          : getFeed().subscribe((event) => {
              if (event.type !== "quotes") return;
              for (const quote of event.quotes) this.decide(quote.symbol, quote.ltp, Date.now());
            });
    }
    if (!this.tracker) {
      this.tracker = setInterval(() => void this.track(), TRACK_MS);
      this.tracker.unref();
    }
    if (this.strategy.params.signalOn === "minute-close" && !this.minuteTimer) this.scheduleMinuteClose();
    if (!this.rewarmer) {
      this.rewarmer = setInterval(() => void this.rewarmIfSignedIn(), REWARM_MS);
      this.rewarmer.unref();
    }

    this.status = "running";
    this.detail = `Watching ${this.plans.size} stocks from ${report.basedOn}.`;

    // Warming runs behind the engine rather than in front of it. Signals are
    // gated on a symbol's EMA being ready, so a stock that is still warming is
    // simply not tradeable yet — which is far better than the whole strategy
    // sitting out the open waiting on a hundred sequential history calls.
    void this.warm();
  }

  /**
   * Does this stock carry the level any of this strategy's legs anchors on? The
   * short rule has nothing to do with a stock that produced only a major
   * resistance, and warming its EMA would spend a history call for a signal that
   * can never fire.
   */
  /**
   * v12 / v8: the backtest archive's liquid top-100, as the backtest worker last published it.
   * Null - trade every stock, and say so - when no list has been published yet, so a missing list
   * never silently stops the desk.
   */
  private async liquidUniverse(): Promise<Set<string> | null> {
    try {
      const published = await readCoverage();
      const list = published?.coverage.liquidUniverse;
      if (!list || list.symbols.length === 0) {
        this.note("liquid top-100 not published yet (backtest worker) - trading every stock with levels");
        return null;
      }
      const thisMonth = `${istDate().slice(0, 7)}-01`;
      if (list.month < thisMonth) {
        this.note(`liquid top-100 for ${list.month.slice(0, 7)} used - this month's is not published yet`);
      }
      return new Set(list.symbols);
    } catch (err) {
      this.note(`liquid top-100 unavailable (${message(err)}) - trading every stock with levels`);
      return null;
    }
  }

  private tradeable(plan: SymbolPlan): boolean {
    return this.strategy.setups.some((setup) =>
      setup.requires === "majorResistance" ? plan.majorResistance != null : plan.majorSupport != null
    );
  }

  /**
   * Seeds every watched symbol's EMA. Safe to call at any time: symbols already
   * seeded today return without a fetch, and a call made while a pass is running
   * queues exactly one more pass, so a sign-in that lands halfway through a
   * failing pass still gets the symbols that pass had already given up on.
   */
  private warm(): Promise<void> {
    if (this.warming) {
      this.warmAgain = true;
      return this.warming;
    }
    this.warming = (async () => {
      do {
        this.warmAgain = false;
        await this.warmPass();
      } while (this.warmAgain);
    })().finally(() => {
      this.warming = null;
    });
    return this.warming;
  }

  private async warmPass(): Promise<void> {
    for (const [symbol, plan] of this.plans) {
      try {
        const bars = await this.bars.seed(symbol);
        if (bars.seedError) this.note(`${symbol}: ${bars.seedError}`);
        else this.clearNotes(`${symbol}: `);
      } catch (err) {
        this.note(`${symbol}: seed failed — ${message(err)}`);
      }
      await this.ensureAdr(plan);
    }
  }

  /**
   * ADR rules only: makes sure a watched stock has its ADR.
   *
   * Normally the report already carries it — the scan computes it and the
   * morning verification pass recomputes it from finalised candles. This covers
   * the report that does not: one written before the ADR existed (the first day
   * after a deploy), or one computed over a different window than this strategy
   * asks for. Same function, same candles, same answer as the scan would give.
   *
   * The window ends on the session the levels come from, never today, so a
   * mid-session restart cannot fold the day in progress into it.
   */
  private async ensureAdr(plan: SymbolPlan): Promise<void> {
    const params = this.strategy.params;
    if (!usesAdr(params) || plan.adrPct != null || params.adrPeriod == null) return;
    try {
      const candles = await dailyCandles(plan.symbol, { background: true });
      const adr = adrFromCandles(candles, plan.sessionDate, params.adrPeriod);
      if (adr) {
        plan.adrPct = adr.pct;
        this.adrMissing.delete(plan.symbol);
        this.clearNotes(`${plan.symbol}: ADR `);
      } else {
        this.adrMissing.set(plan.symbol, `fewer than ${params.adrPeriod} sessions of history`);
        // From long v13 / short v9 A and C enter the ATR600U way, which measures nothing in ADR.
        this.note(
          `${plan.symbol}: ADR unavailable — fewer than ${params.adrPeriod} sessions of history` +
            (params.uEntry ? "" : ", A/C cannot arm")
        );
      }
    } catch (err) {
      const reason = err instanceof NoSessionError ? NO_SESSION : message(err);
      this.adrMissing.set(plan.symbol, reason);
      this.note(`${plan.symbol}: ADR unavailable — ${reason}`);
    }
  }

  /**
   * The safety net under start(): if warm-up failed for lack of a session and a
   * session now exists, warm again — whatever path the session arrived by.
   */
  private async rewarmIfSignedIn(): Promise<void> {
    if (this.status !== "running" || this.warming) return;
    const waiting =
      [...this.plans.keys()].some((symbol) => {
        const bars = this.bars.get(symbol);
        return !bars?.seeded && bars?.seedError === NO_SESSION;
      }) || [...this.adrMissing.values()].includes(NO_SESSION);
    if (waiting && (await dataSessionReady())) {
      console.log(`[strategy:${this.strategy.id}] ${marketData() === "kotak" ? "Kotak login" : "Kite session"} found — retrying EMA / ADR warm-up`);
      void this.warm();
      return;
    }
    if (marketData() === "kotak") this.retryTransientWarmup();
  }

  /** Kotak mode: warm again after a passing failure, up to TRANSIENT_RETRIES a day, 2 min apart. */
  private retryTransientWarmup(): void {
    const failing =
      [...this.plans.keys()].filter((symbol) => {
        const bars = this.bars.get(symbol);
        return !bars?.seeded && transientWarmupFailure(bars?.seedError);
      }).length + [...this.adrMissing.values()].filter((reason) => transientWarmupFailure(reason)).length;
    if (failing === 0) return;
    const today = istDate();
    const retry = this.transientRetry;
    if (retry.date !== today) Object.assign(retry, { date: today, count: 0, lastAt: 0 });
    const now = Date.now();
    if (retry.count >= TRANSIENT_RETRIES || now - retry.lastAt < TRANSIENT_RETRY_MS) return;
    retry.count += 1;
    retry.lastAt = now;
    console.log(
      `[strategy:${this.strategy.id}] ${failing} EMA / ADR warm-up(s) failed for a passing reason — ` +
        `retry ${retry.count} of ${TRANSIENT_RETRIES}`
    );
    void this.warm();
  }

  /** Why a running engine can no longer trade today as booted, or null if it can. */
  private async staleness(): Promise<string | null> {
    const today = istDate();
    if (this.tradingDate !== today) return `booted for ${this.tradingDate}, today is ${today}`;
    const latest = await readLatestReport().catch(() => null);
    if (latest && this.report && latest.basedOn > this.report.basedOn) {
      return `levels from ${this.report.basedOn}, a newer report from ${latest.basedOn} exists`;
    }
    return null;
  }

  /** Re-adopts positions left open by a previous process. */
  private async resume(): Promise<void> {
    try {
      const existing = await openTrades([this.strategy.id]);
      for (const trade of existing) {
        if (trade.tradingDate !== this.tradingDate) {
          // A position from an earlier day can never be managed correctly now —
          // its contract has moved on and its stop is meaningless — so it is
          // closed at its last mark rather than left open forever.
          await this.settleStale(trade);
          continue;
        }
        this.open.set(trade._id, trade);
        book().add(trade._id, this.strategy.id, trade.buy.price * trade.qty);
        this.openedToday += 1;
        const state = this.states.get(trade.symbol);
        if (state) {
          state.tradesToday += 1;
          if (trade.setup === "A") state.phaseA = "spent";
          if (trade.setup === "B") state.phaseB = "spent";
          if (trade.setup === "C") state.phaseC = "spent";
        }
      }
      if (existing.length > 0) this.note(`resumed ${this.open.size} open trades`);

      // Trades already closed today still count against the daily cap and still
      // spend their setup. Without this a mid-session reboot would reset both and
      // could re-enter a stock the rule has already traded and exited today.
      if (this.tradingDate) {
        for (const trade of await tradesOn(this.tradingDate, this.strategy.id)) {
          if (trade.status !== "closed" || this.open.has(trade._id)) continue;
          this.openedToday += 1;
          const state = this.states.get(trade.symbol);
          if (!state) continue;
          state.tradesToday += 1;
          if (trade.setup === "A") state.phaseA = "spent";
          if (trade.setup === "B") state.phaseB = "spent";
          if (trade.setup === "C") state.phaseC = "spent";
        }
      }
    } catch (err) {
      this.note(`resume failed: ${mongoMessage(err)}`);
    }
  }

  private async settleStale(trade: StrategyTrade): Promise<void> {
    const price = trade.mtm?.price ?? trade.buy.price;
    const at = trade.mtm?.at ?? trade.buy.at;
    await updateTrade(trade, {
      sell: { price, at, reason: "eod-flatten" },
      profit: (price - trade.buy.price) * trade.qty,
      status: "closed",
      closedAt: new Date(),
    });
    this.note(`closed stale ${trade.symbol} trade from ${trade.tradingDate}`);
  }

  stop(): void {
    this.unsubscribe?.();
    this.unsubscribe = null;
    if (this.minuteTimer) clearTimeout(this.minuteTimer);
    this.minuteTimer = null;
    this.minute.clear();
    if (this.tracker) clearInterval(this.tracker);
    this.tracker = null;
    if (this.rewarmer) clearInterval(this.rewarmer);
    this.rewarmer = null;
    this.status = "stopped";
    this.detail = "Stopped by request.";
  }

  /**
   * Gates entries only. Nothing here can close a position.
   *
   * The cutoff is exclusive: "ends at 13:00" means it has stopped by 13:00, not
   * that 13:00 is the last minute it trades. Once it is shut, a position opened
   * at 12:59 carries on being managed by `track()` under the ordinary rules —
   * the two clocks are independent, and the flatten is the only one that closes
   * anything.
   */
  private entriesOpen(now = Date.now()): boolean {
    const minute = istMinutes(now);
    return (
      this.status === "running" &&
      this.tradingDate === istDate(now) &&
      minute < this.cutoffMin &&
      this.openedToday < this.strategy.params.maxTradesPerDay &&
      book().hasRoom()
    );
  }

  /**
   * Closes every stock's 1-minute candle just after the minute ends, then re-arms for the next
   * boundary. A stock that ticked into the new minute already closed its candle on that tick;
   * this catches the rest, so every stock is decided within MINUTE_CLOSE_LAG_MS of the close.
   */
  private scheduleMinuteClose(): void {
    const now = Date.now();
    const wait = Math.floor(now / 60_000) * 60_000 + 60_000 + MINUTE_CLOSE_LAG_MS - now;
    this.minuteTimer = setTimeout(() => {
      this.minuteTimer = null;
      if (this.status !== "running") return;
      try {
        this.minute.sweep(Date.now());
      } finally {
        this.scheduleMinuteClose();
      }
    }, wait);
    this.minuteTimer.unref();
  }

  /**
   * Runs the setup state machine on one price: a tick (up to v11 / v7) or a 1-minute close, with
   * that minute's low and high (long v14 / short v10 read the wick). A tick is its own low and high.
   */
  private decide(symbol: string, ltp: number, at: number, low = ltp, high = ltp): void {
    const plan = this.plans.get(symbol);
    const state = this.states.get(symbol);
    if (!plan || !state) return;

    const bars = this.bars.get(symbol);
    const ready = Boolean(bars?.seeded) && bars?.emaValue != null;
    const lastBar = bars?.closed.at(-1) ?? null;

    const signal = evaluateSymbol({
      plan,
      state,
      params: this.strategy.params,
      ltp,
      low,
      high,
      ema: ready ? (bars?.emaValue ?? null) : null,
      lastBarClose: lastBar?.c ?? null,
      at,
      entriesOpen: this.entriesOpen(),
      setups: this.setupIds,
    });

    if (signal) void this.enter(signal, plan);
  }

  /**
   * Opens a paper position on a signal.
   *
   * The two guards at the top close a real race: resolving a contract and
   * pricing it are both awaits, and the tick stream keeps arriving throughout.
   * Without them a stock ticking twice inside one quote round-trip would open
   * the position twice.
   */
  private async enter(signal: Signal, plan: SymbolPlan): Promise<void> {
    const symbol = signal.symbol;
    if (this.opening.has(symbol)) return;
    if (!this.entriesOpen()) return;

    const setup = this.strategy.setups.find((s) => s.id === signal.setup);
    const side = setup?.side ?? "LONG";
    // This setup's risk: long v13 / short v9 put A and C on the ATR stop, B keeps the 550.
    const risk = riskFor(this.strategy, signal.setup);

    /*
     * The ATR stop reads the stock's 5-min ATR at the signal, from the same closed bars the 21 EMA
     * is built on - before any await, so it is the ATR as of the
     * moment the rule fired. No ATR yet (under 14 closed bars) and the signal is turned away: the
     * setup is spent, exactly as the backtest leaves it.
     */
    let atr: number | null = null;
    if (risk.stopBasis === "atr") {
      if (risk.atrIntervalMinutes !== this.strategy.params.emaIntervalMinutes) {
        this.note(`${symbol}: ATR stop on ${risk.atrIntervalMinutes}m bars but the desk builds ${this.strategy.params.emaIntervalMinutes}m - entry skipped`);
        return;
      }
      atr = atrOf(this.bars.get(symbol)?.closed ?? [], risk.atrPeriod ?? 14);
      if (atr == null || !(atr > 0)) {
        this.rejected.set("no-atr", (this.rejected.get("no-atr") ?? 0) + 1);
        this.note(`${symbol}: no 5-min ATR yet, entry skipped`);
        return;
      }
    }

    // Claimed before the first await so the slot cannot be taken twice. Keyed by
    // strategy as well as symbol — the long and the short rule are allowed to be
    // interested in the same stock at the same moment.
    const slot = `${this.strategy.id}:${symbol}`;
    if (!book().reserve(slot)) return;
    this.opening.add(symbol);

    try {
      const expiry = this.report?.stocks.find((s) => s.symbol === symbol)?.expiry;
      /*
       * A short is expressed as a bought put, never as a sold call. The rupee
       * risk budget is the whole sizing model here and it only means anything
       * when the most that can be lost is the premium paid; writing the call
       * instead would put an unbounded loss behind a 550 stop.
       */
      const instrument = await resolveAtm(symbol, signal.spot, side === "SHORT" ? "PE" : "CE", expiry);

      const key = quoteKey(instrument);
      // The entry's own quote goes ahead of the open positions' re-quotes (gate.ts).
      const quotes = await fetchPremiums([key], { urgent: true });
      const quote = quotes.get(key);
      if (!quote) {
        this.note(`${symbol}: no premium quote for ${instrument.tradingsymbol}, entry skipped`);
        return;
      }

      /*
       * The book has to be worth trading before the signal is allowed to become
       * a position. This runs on the live quote rather than on anything decided
       * overnight, because the question is what can be bought right now.
       */
      const chain = this.report?.stocks.find((stock) => stock.symbol === symbol)?.chain;
      const oiSide = instrument.type === "CE" ? "callOi" : "putOi";
      const strikeRow = chain?.find((row) => row.strike === instrument.strike);
      const qty = instrument.lotSize * risk.lots;

      // A and C (v13 / v9): the stop is the ATR in premium points, capped at 1,000 for the lot -
      // floored to this contract's own tick now that the contract is known.
      const atrStop = atr != null ? planAtrStop(atr, qty, risk, instrument.tickSize ?? 0.05) : null;
      if (atr != null && (atrStop == null || !(atrStop.points > 0))) {
        // A lot so large that 1,000 buys less than one tick of stop.
        this.rejected.set("atr-stop-under-a-tick", (this.rejected.get("atr-stop-under-a-tick") ?? 0) + 1);
        this.note(`${symbol}: ₹${risk.atrMaxRiskRupees} over ${qty} buys less than one tick of stop, entry skipped`);
        return;
      }

      const verdict = assessBook({
        quote,
        qty,
        // The trade's real risk per unit: the ATR stop's points, or the 550 over the lot.
        riskPerUnit: atrStop ? atrStop.points : risk.rupeesPerTrade / qty,
        params: this.strategy.params,
        strikeOi: strikeRow ? strikeRow[oiSide] : null,
        chainMaxOi: chain ? Math.max(...chain.map((row) => row[oiSide])) : null,
        tickSize: instrument.tickSize ?? null,
      });

      if (!verdict.ok) {
        this.rejected.set(verdict.reason, (this.rejected.get(verdict.reason) ?? 0) + 1);
        this.note(describeRejection(symbol, verdict));
        /*
         * The setup is spent either way. Re-arming would have the engine retry
         * the same broken book on every tick for the rest of the session, and a
         * strike that has no bid at 10:03 is not a different opportunity at
         * 10:03:02.
         */
        return;
      }

      const entry = verdict.entry;

      // Re-checked after the awaits — the cutoff or a cap may have been reached
      // while the quote was in flight.
      if (!this.entriesOpen()) return;

      const sizing = atrStop
        ? sizeAtrTrade(entry, instrument.lotSize, risk, atrStop)
        : sizeTrade(entry, instrument.lotSize, risk);

      /*
       * The 2x account rule (capital.ts): the premium in open paper trades, desk-wide, plus this
       * one must fit in half the paper account - the other half is the M2M reserve. Checked here,
       * after the last await and right before the trade is taken into the book, so two engines
       * cannot both spend the same room. Skipped means skipped: the setup is spent, as for any
       * refusal, and no live order goes out (live mirrors paper trades only).
       */
      const capital = checkCapital(accountOf("paper"), book().heldPremium(), entry * sizing.qty);
      if (!capital.ok) {
        this.rejected.set("capital", (this.rejected.get("capital") ?? 0) + 1);
        this.note(`${symbol}: not taken - ${describeCapital(capital)}`);
        return;
      }

      const state = this.states.get(symbol);
      const at = Date.now();

      const trade: StrategyTrade = {
        _id: tradeId(
          {
            tradingDate: this.tradingDate ?? istDate(at),
            strategyId: this.strategy.id,
            symbol,
            setup: signal.setup,
          },
          state?.tradesToday ?? 0
        ),
        strategyId: this.strategy.id,
        strategyVersion: this.strategy.version,
        strategyName: this.strategy.name,
        setup: signal.setup,
        setupLabel: setup?.label ?? signal.setup,
        tradingDate: this.tradingDate ?? istDate(at),
        symbol,
        side,
        instrument,
        qty: sizing.qty,
        buy: { price: entry, at },
        sell: null,
        profit: null,
        stop: sizing.stop,
        target: sizing.target,
        step: 1,
        riskPerUnit: sizing.riskPerUnit,
        riskCapped: sizing.riskCapped,
        mtm: { price: quote.last, at, profit: (quote.last - entry) * sizing.qty },
        status: "open",
        ladder: [],
        trigger: {
          setup: signal.setup,
          level: toTriggerLevel(signal.level),
          basis: signal.basis ? toTriggerLevel(signal.basis) : null,
          retracement: signal.retracement,
          crossedAt: signal.crossedAt,
          ema: signal.ema,
          spot: signal.spot,
          // ADR rules: the band this entry was measured with, so the trade can
          // be read back against it - the same field a backtest trade carries.
          ...(signal.adr ? { adr: signal.adr } : {}),
          // A and C (v13 / v9): the ATR stop and which way the entry came - the same fields a
          // backtest ATR600U trade carries. The ladder reads `atrStop.ladderRupees` (600).
          ...(atrStop ? { atrStop } : {}),
          ...(signal.path ? { path: signal.path } : {}),
        },
        ...(atrStop ? { breakevenAt: null } : {}),
        paper: true,
        openedAt: new Date(at),
        closedAt: null,
      };

      /*
       * Taken into the book first, before anything is awaited: the live order
       * below may be filled within milliseconds, and the paper trade is what
       * drives its trail and its exit - it must be tracked whatever happens to
       * the write that follows.
       */
      this.open.set(trade._id, trade);
      book().add(trade._id, this.strategy.id, entry * sizing.qty);
      this.openedToday += 1;
      this.lastSignalAt = at;
      if (state) state.tradesToday += 1;

      /*
       * The real order goes out next, ahead of every piece of bookkeeping (2026-12-12): the
       * paper record, its journal and the tick tape all wait until the live desk has handed the
       * buy to Kite - or has decided not to send one (paper mode, a cap, a refusal), which
       * settles this at once. Only the sending is waited for, never the fill: the desk works the
       * fill, the stop and its alerts on its own.
       */
      await new Promise<void>((sent) => {
        void liveDesk()
          .onEntry(trade, quote, sent)
          .catch((err) => this.note(`${symbol}: live entry failed — ${message(err)}`))
          .finally(sent);
      });

      // The same signal to Kotak (Stage 1, 2026-12-21) - only once Zerodha's order is out, so
      // Kotak never costs the Zerodha order a millisecond. Not waited for: its own desk works it.
      void kotakDesk()
        .onEntry(trade, quote)
        .catch((err) => this.note(`${symbol}: Kotak entry failed — ${message(err)}`));

      // The next 60 seconds of this option, tick by tick, for choosing a TTL
      // order's cancel levels later. Read-only, on the websocket, never throws.
      recordSignal(trade, quote.ask);

      try {
        await insertTrade(trade);
      } catch (err) {
        // The disk journal failing is the only way here; the trade is still
        // tracked in memory and managed to its exit.
        this.note(`${symbol}: trade journal write failed — ${message(err)}`);
      }

      console.log(
        `[strategy] ${istClock(at)} ${this.strategy.id} ${setup?.label ?? signal.setup}: ` +
          `${side} ${instrument.tradingsymbol} @ ${entry.toFixed(2)} x${sizing.qty} ` +
          `(stop ${sizing.stop.toFixed(2)}, target ${sizing.target.toFixed(2)}) ` +
          (atrStop
            ? `ATR ${atrStop.atr.toFixed(2)} -> SL ${atrStop.points.toFixed(2)} pts = ₹${Math.round(atrStop.rupees)}` +
              `${atrStop.capped ? " (capped)" : ""}, ${signal.path ?? ""} `
            : "") +
          `on ${signal.level.kind} ${signal.level.pivot} ${signal.level.pivotValue.toFixed(2)}` +
          `${plan.name ? ` — ${plan.name}` : ""}`
      );
    } catch (err) {
      this.note(`${symbol}: entry failed — ${message(err)}`);
    } finally {
      this.opening.delete(symbol);
      // Either the trade is in the book now or the attempt failed; the
      // reservation has done its job in both cases.
      book().release(slot);
    }
  }

  /**
   * Re-prices every open position and applies stops, trails and the flatten.
   *
   * Guarded against re-entry. The interval is 2s but the quote call behind it
   * queues on a 1 req/sec gate, so a slow round-trip lets the next tick start
   * before this one has finished — and two passes holding the same position
   * would each read a stop as breached and exit it twice.
   */
  private async track(): Promise<void> {
    if (this.trackingNow) return;
    if (this.open.size === 0) return;
    this.trackingNow = true;
    try {
      await this.trackOnce();
    } finally {
      this.trackingNow = false;
    }
  }

  private async trackOnce(): Promise<void> {
    const now = Date.now();
    const flatten = istMinutes(now) >= this.flattenMin;

    let quotes: Map<string, PremiumQuote>;
    try {
      quotes = await fetchPremiums([...new Set([...this.open.values()].map(quoteKeyOf))]);
    } catch (err) {
      this.note(`tracking quote failed: ${message(err)}`);
      return;
    }

    for (const trade of [...this.open.values()]) {
      const quote = quotes.get(quoteKeyOf(trade));
      if (!quote) continue;

      // Every price read is shared with the live desk: it watches its exchange
      // stop against it, and uses it to price an exit.
      void liveDesk()
        .onQuote(trade, quote)
        .catch((err) => this.note(`${trade.symbol}: live watch failed — ${message(err)}`));
      void kotakDesk()
        .onQuote(trade, quote)
        .catch((err) => this.note(`${trade.symbol}: Kotak watch failed — ${message(err)}`));

      if (flatten) {
        await this.exit(trade, quote, "eod-flatten");
        continue;
      }

      // The risk the trade was opened under: an ATR-stop trade (A and C from v13 / v9) ladders in 600
      // with a move to cost; anything else - B, or an A opened under v12 before a mid-session
      // restart onto v13 - keeps the 550 ladder it was sized for.
      const risk = trade.trigger?.atrStop ? riskFor(this.strategy, trade.setup) : this.strategy.risk;
      const verdict = evaluateTrade(trade, quote.last, risk, quote.at);

      if (verdict.action === "exit") {
        await this.exit(trade, quote, verdict.reason);
        continue;
      }

      const patch: Partial<StrategyTrade> = {
        mtm: { price: quote.last, at: quote.at, profit: profitAt(trade, quote.last) },
      };
      let stopMoved = false;

      if (verdict.action === "trail") {
        trade.stop = verdict.advance.stop;
        trade.target = verdict.advance.target;
        trade.step = verdict.advance.step;
        trade.ladder = [...trade.ladder, ...verdict.advance.steps];
        patch.stop = trade.stop;
        patch.target = trade.target;
        patch.step = trade.step;
        patch.ladder = trade.ladder;

        const last = verdict.advance.steps.at(-1);
        console.log(
          `[strategy] ${istClock(quote.at)} ${trade.symbol} trailed to step ${trade.step} — ` +
            `stop ${trade.stop.toFixed(2)} locks ₹${Math.round(last?.locked ?? 0)}, ` +
            `target ${trade.target.toFixed(2)}`
        );
        stopMoved = true;
      }

      // The ATR legs' move to cost at +900 (1.5 ladder units), read after the ladder.
      const atCost = breakevenStop(trade, quote.last, risk);
      if (atCost != null) {
        trade.stop = atCost;
        trade.breakevenAt = quote.at;
        patch.stop = trade.stop;
        patch.breakevenAt = trade.breakevenAt;
        console.log(`[strategy] ${istClock(quote.at)} ${trade.symbol} stop to cost ${trade.stop.toFixed(2)}`);
        stopMoved = true;
      }

      // The exchange stop follows the paper stop, whichever moved it.
      if (stopMoved) {
        void liveDesk()
          .onTrail(trade)
          .catch((err) => this.note(`${trade.symbol}: live trail failed — ${message(err)}`));
        void kotakDesk()
          .onTrail(trade)
          .catch((err) => this.note(`${trade.symbol}: Kotak trail failed — ${message(err)}`));
      }

      trade.mtm = patch.mtm ?? trade.mtm;
      try {
        await updateTrade(trade, patch);
      } catch (err) {
        this.note(`${trade.symbol}: update failed — ${mongoMessage(err)}`);
      }
    }
  }

  private async exit(
    trade: StrategyTrade,
    quote: PremiumQuote,
    reason: ExitReason
  ): Promise<void> {
    const price = fillPrice(quote, "sell");
    const profit = (price - trade.buy.price) * trade.qty;

    trade.sell = { price, at: quote.at, reason };
    trade.profit = profit;
    trade.status = "closed";
    trade.closedAt = new Date();
    this.open.delete(trade._id);
    // Frees the slot immediately, so a stop-out at 10:30 lets the next signal in.
    book().remove(trade._id);

    try {
      await updateTrade(trade, {
        sell: trade.sell,
        profit,
        status: "closed",
        closedAt: trade.closedAt,
        mtm: { price: quote.last, at: quote.at, profit },
      });
    } catch (err) {
      this.note(`${trade.symbol}: exit write failed — ${mongoMessage(err)}`);
    }

    console.log(
      `[strategy] ${istClock(quote.at)} ${trade.symbol} EXIT ${reason} @ ${price.toFixed(2)} ` +
        `(in ${trade.buy.price.toFixed(2)}) → ₹${profit >= 0 ? "+" : ""}${Math.round(profit)}`
    );

    // The real position, if there is one, goes out with the paper trade.
    void liveDesk()
      .onExit(trade, quote, reason)
      .catch((err) => this.note(`${trade.symbol}: live exit failed — ${message(err)}`));
    void kotakDesk()
      .onExit(trade, quote, reason)
      .catch((err) => this.note(`${trade.symbol}: Kotak exit failed — ${message(err)}`));
  }

  private note(text: string): void {
    this.errors.push(text);
    if (this.errors.length > 50) this.errors.splice(0, this.errors.length - 50);
    console.warn(`[strategy:${this.strategy.id}] ${text}`);
  }

  /** Drops notes a later success has made untrue, so the panel shows only live problems. */
  private clearNotes(prefix: string): void {
    for (let i = this.errors.length - 1; i >= 0; i -= 1) {
      if (this.errors[i].startsWith(prefix)) this.errors.splice(i, 1);
    }
  }
}

/** The one book every engine checks before opening anything. */
function book(): PositionBook {
  return runtime().book;
}

function quoteKeyOf(trade: StrategyTrade): string {
  return quoteKey(trade.instrument);
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/* ------------------------------------------------------------------------- */

interface Runtime {
  engines: Map<string, StrategyEngine>;
  bars: Map<string, BarEngine>;
  book: PositionBook;
}

const globalRef = globalThis as typeof globalThis & { __strategyRuntime?: Runtime };

function runtime(): Runtime {
  if (!globalRef.__strategyRuntime) {
    // Once a process: the paper account the 2x account rule is read against.
    console.log(`[strategy] ${describeAccount(accountOf("paper"))}`);
  }
  globalRef.__strategyRuntime ??= {
    engines: new Map(),
    bars: new Map(),
    book: new PositionBook(MAX_OPEN_POSITIONS),
  };
  return globalRef.__strategyRuntime;
}

/**
 * Bar builders are shared across strategies asking for the same interval and
 * period. Two rules both wanting a 21 EMA on 5-minute bars are asking for the
 * same series, and building it twice would double the warm-up's history calls
 * against a 3 req/sec limit for no gain at all.
 */
function barsFor(strategy: StrategyDefinition): BarEngine {
  const key = `${strategy.params.emaIntervalMinutes}:${strategy.params.emaPeriod}`;
  const { bars } = runtime();
  let engine = bars.get(key);
  if (!engine) {
    engine = new BarEngine(strategy.params.emaIntervalMinutes, strategy.params.emaPeriod);
    bars.set(key, engine);
  }
  return engine;
}

export function engineFor(strategyId: string): StrategyEngine | null {
  return runtime().engines.get(strategyId) ?? null;
}

export function engines(): StrategyEngine[] {
  return [...runtime().engines.values()];
}

/** Starts every active strategy. Idempotent — safe on boot and on a manual call. */
export async function startStrategies(): Promise<EngineSnapshot[]> {
  const { engines: registry } = runtime();
  const snapshots: EngineSnapshot[] = [];

  /*
   * Mirror the catalogue before booting anything, and independently of whether
   * any engine can actually run.
   *
   * This used to sit inside boot(), behind the checks for a usable report — so
   * on an evening, a weekend or a day the scan had not run, the definition was
   * never written at all. That is precisely backwards: the record of what a rule
   * said on a given day is most worth having when no trade came of it, and a
   * version that exists only once it has traded cannot be compared against the
   * one that replaced it.
   */
  try {
    await ensureIndexes();
    const outcome = await syncStrategies(activeStrategies());
    if (outcome.skipped !== "not-configured") {
      console.log(`[strategy] catalogue synced — ${outcome.synced} active definition(s) written`);
    }
  } catch (err) {
    console.warn(`[strategy] catalogue sync failed: ${mongoMessage(err)}`);
  }

  for (const strategy of activeStrategies()) {
    let engine = registry.get(strategy.id);
    if (!engine) {
      engine = new StrategyEngine(strategy, barsFor(strategy));
      registry.set(strategy.id, engine);
    }
    snapshots.push(await engine.start());
  }

  // The NFO contract list, loaded now rather than on the first signal - only when an engine is
  // actually watching, and only once a day (options.ts caches it per date).
  if (snapshots.some((s) => s.status === "running")) void preloadOptionUniverse();

  // Says on the phone whether real orders are on today, once a morning, and
  // restarts the live desk's loop for any position a restart left behind.
  void liveDesk()
    .announce()
    .catch((err) => console.warn(`[live] announce failed: ${message(err)}`));
  void kotakDesk()
    .announce()
    .catch((err) => console.warn(`[kotak-live] announce failed: ${message(err)}`));

  return snapshots;
}

export function stopStrategies(): void {
  for (const engine of runtime().engines.values()) engine.stop();
  for (const bars of runtime().bars.values()) bars.stop();
}
