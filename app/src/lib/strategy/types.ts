/**
 * The strategy layer's vocabulary.
 *
 * Kept free of value imports from anything node-only, because both the API
 * routes and the blotter component read these shapes.
 *
 * The central idea: a *strategy definition* is an immutable, versioned record of
 * a rule, and every *trade* carries the id and version of the definition it was
 * taken under. Rules get tuned — a threshold moves, a window shortens — and once
 * that happens a blotter that only stored "strategy 1" can no longer tell you
 * which rule produced which result. Storing the version alongside each fill is
 * what keeps a season of trades honestly comparable.
 */

import type { PivotLabel } from "@/lib/eod/pivots";

export type Side = "LONG" | "SHORT";
export type OptionType = "CE" | "PE";

/** Which leg of a multi-part strategy fired. Free-form so later rules can add legs. */
export type SetupId = string;

export interface SetupDefinition {
  id: SetupId;
  label: string;
  side: Side;
  /**
   * Which major level this leg anchors on. Data rather than a branch in the
   * engine, so a strategy only warms and watches the stocks it could actually
   * trade — the short rule has no use for a stock that has a major resistance
   * and no major support, and seeding a 21 EMA for it is a wasted history call
   * against a 3 req/sec limit.
   */
  requires: "majorResistance" | "majorSupport";
  /** The entry condition in words, as specified. Shown on the trade row. */
  description: string;
}

/**
 * The pre-trade book checks. Split out of StrategyParams so `assessBook` can be
 * handed exactly what it needs and tested without inventing a whole strategy.
 */
export interface LiquidityParams {
  /** Reject when (ask − bid) / mid exceeds this, in percent. */
  maxSpreadPct: number;
  /**
   * Reject when the spread is this large a share of the distance to the stop,
   * in percent. The economic test: the round trip is paid twice out of a fixed
   * 550 risk budget.
   */
  maxSpreadOfRiskPct: number;
  /** Reject when the ask sits this far above a *fresh* last traded price. */
  maxAskOverLastPct: number;
  /** How old the last print may be for the ask-versus-last test to mean anything. */
  staleQuoteSec: number;
  /** Reject when the strike carries less than this share of its chain's heaviest OI. */
  minStrikeOiShare: number;
  /**
   * Reject when one price step of the contract, across the lot, costs more than
   * this share of the trade's risk, in percent (long v11 / short v7: 20, i.e.
   * 110 of 550). On such a contract a single tick of slippage is a large slice
   * of the risk. Absent means no such check.
   */
  maxStepCostOfRiskPct?: number;
  /**
   * Long v12 / short v8: when a signal is decided. "minute-close" evaluates each stock once a
   * minute, on that minute's last price - the backtest's 1-minute closes - instead of on every
   * tick. The audit of 2026-12-06 found the two disagreeing on two trades in three with the same
   * levels. Absent = "tick" (every version before).
   */
  signalOn?: "tick" | "minute-close";
  /**
   * Long v12 / short v8: trade only the stocks in the backtest archive's liquid top-100 for the
   * month (the downloader's liquidity_rank, published by the backtest worker) - the universe the
   * backtest can see.
   */
  liquidUniverseOnly?: boolean;
}

export interface StrategyParams extends LiquidityParams {
  emaPeriod: number;
  /** Candle size the EMA is computed on, in minutes. */
  emaIntervalMinutes: number;
  /**
   * What the retrace legs measure their distances in.
   *
   * "pct" (absent means this) — a fixed percentage of price: `emaZonePct` and
   * `entryReboundPct`. Long v1–v8 and short v1–v4.
   * "adr" — fractions of the stock's own average daily range: `adrZoneMultiple`
   * and `adrTurnMultiple` of a `adrPeriod`-session ADR. Long v9 / short v5 on.
   *
   * Either way the distances mean the same four things: how close to the EMA
   * counts as a retrace, the minimum pullback, the turn that triggers the entry,
   * and how far a closed bar may sit through the EMA before the setup is dead.
   */
  entryBasis?: "pct" | "adr";
  /**
   * How close to the EMA price must come for the pullback to count as a proper
   * retracement, as a percentage of the EMA. Measured either side, so a wick
   * through the line still counts as having reached it. Percent rule only.
   */
  emaZonePct?: number;
  /**
   * How far price must rebound off the low of that retracement before the entry
   * is taken, as a percentage of the low. This is the confirmation leg: touching
   * the EMA is the setup, turning back up off it is the trigger. Percent rule only.
   */
  entryReboundPct?: number;
  /** ADR rule: sessions in the average daily range. */
  adrPeriod?: number;
  /** ADR rule: the EMA zone, as a fraction of the ADR in rupees. */
  adrZoneMultiple?: number;
  /** ADR rule: the entry turn (and minimum pullback), as a fraction of the ADR. */
  adrTurnMultiple?: number;
  /**
   * Minimum callOI/putOI for a resistance to count as major. Up to long v9 /
   * short v5; superseded by `pivotMinSkew` from long v10 / short v6.
   */
  resistanceSkew?: number;
  /** Minimum putOI/callOI for a support to count as major. As `resistanceSkew`. */
  supportSkew?: number;
  /**
   * Long v10 / short v6: the minimum skew per pivot rather than per side — the
   * level's own skew must reach its pivot's number to compete for major. A pivot
   * left out never qualifies. When set, `resistanceSkew` / `supportSkew` are not
   * read.
   */
  pivotMinSkew?: Partial<Record<PivotLabel, number>>;
  /**
   * Pivots this strategy never trades, whatever their skew or gap. The major
   * pick is unchanged; if an excluded pivot wins it, that side has no major
   * level and no other level is promoted. An excluded pivot is also never the
   * level a setup crosses. Absent means none.
   */
  excludedPivots?: PivotLabel[];
  /**
   * Long v13 / short v9 (2026-12-10): setups A and C enter the ATR600U way (signals.ts `stepAU` /
   * `stepCU`) instead of the ADR retrace-and-turn. B never reads these. After the break of the
   * major level L, on 1-minute closes:
   *   way 1  price closed back past L: a close within `uZonePct` of the 21 EMA (or through it),
   *          then the first 1-minute close past L again is the entry;
   *   way 2  price never closed back past L: the first 1-minute close at the EMA is the entry -
   *          with `uPullbackFirst`, only once a close since the break was on the far side of it.
   * No kill: only an entry or the entry cutoff ends the setup.
   */
  uEntry?: boolean;
  /** ATR600U: the EMA zone, percent of the EMA - 0.15 on an EMA of 1,000 is a close at 1,001.50 or under. */
  uZonePct?: number;
  /** ATR600U: way 2 needs a close above the EMA (A) / below it (C) since the break first. */
  uPullbackFirst?: boolean;
  /**
   * Long v14 / short v10: the break of the level and way 1's re-break need the whole 1-minute
   * candle past the level - close and wick. A: close above L and the candle's low above L too;
   * C: close below L and the candle's high below L too. A candle that closes past L but whose
   * wick still touches it is not a break. Way 2 (the close at the EMA) does not read it.
   */
  uWickClear?: boolean;
  /** IST HH:MM after which no new entry is taken. Open trades keep running. */
  entryCutoffIst: string;
  /** IST HH:MM at which anything still open is closed at market. */
  flattenIst: string;
  /**
   * Positions that may be open at once. Enforced **across every running
   * strategy**, not per strategy — it is a limit on the desk's exposure, and one
   * account holding three longs and three shorts is holding six positions.
   * Carried on each definition so a stored trade records the cap it ran under.
   */
  maxOpenTrades: number;
  maxTradesPerDay: number;
  maxTradesPerSymbolPerDay: number;
}

export interface StrategyRisk {
  /** Risk budget per trade, in rupees. Sets the stop distance on the premium. */
  rupeesPerTrade: number;
  lots: number;
  /** Which strike relative to spot. ATM = the ladder strike nearest the price. */
  moneyness: "ATM";
  /** First checkpoint on the ladder, as a multiple of the risk. */
  rewardMultiple: number;
  /**
   * The multiple at which the stop first moves at all. Below this the trade runs
   * on its original stop — reaching 1:2 is progress, not a reason to tighten.
   */
  trailStartMultiple: number;
  /** Where the stop goes on that first move, as a multiple of the risk. */
  trailLockMultiple: number;
  /**
   * "ladder" — past the first move the stop follows one checkpoint behind, so
   * the trade can only ever be closed by its trailing stop.
   * "single" — one ratchet, then a hard target.
   */
  trail: "ladder" | "single";

  /*
   * The ATR stop (long v13 / short v9, setups A and C - their `legRisk`). Absent everywhere else,
   * and then the stop is `rupeesPerTrade` over the lot as always. With `stopBasis: "atr"`:
   *   stop     the stock's ATR(`atrPeriod`) on `atrIntervalMinutes` bars / `atrStopDivisor`, in
   *            premium points under the fill - but never more than `atrMaxRiskRupees` for the
   *            trade: over it, the points shrink to cap / qty, rounded down to the contract's tick
   *   ladder   "fixed": the ladder steps in `rupeesPerTrade` (600) whatever the stop is
   *   cost     the stop moves to the entry once the premium is `breakevenAtR` ladder units up (+900)
   * The trade's `riskPerUnit` is the ATR stop, so the book checks, the real order's entry room and
   * its exchange stop all work off the real risk. Mirrors the backtest's atr_stop.py.
   */
  stopBasis?: "atr";
  atrPeriod?: number;
  atrIntervalMinutes?: number;
  atrStopDivisor?: number;
  atrMaxRiskRupees?: number;
  ladderBasis?: "fixed" | "own-r";
  breakevenAtR?: number;
}

export interface StrategyDefinition {
  id: string;
  /** Bumped whenever params or rules change. Trades pin to the version they ran under. */
  version: number;
  name: string;
  /**
   * The rule as it was given, verbatim, one line per clause. Never paraphrased —
   * this is what a trade is read back against months later, and a tidied-up
   * restatement is exactly how a rule quietly becomes a different rule.
   */
  spec: string[];
  setups: SetupDefinition[];
  params: StrategyParams;
  risk: StrategyRisk;
  /**
   * A setup's own changes to `risk`, on top of it (long v13: A on the ATR stop while B keeps the
   * 550). Absent means every setup trades `risk` as it is. position.ts `riskFor` applies it.
   */
  legRisk?: Partial<Record<SetupId, Partial<StrategyRisk>>>;
  /** ISO date the version was authored. */
  createdAt: string;
}

export interface TradeInstrument {
  tradingsymbol: string;
  strike: number;
  type: OptionType;
  expiry: string;
  lotSize: number;
  /** The contract's price step, from Kite's dump. Absent on trades from before 19 Nov. */
  tickSize?: number;
  /** Kite's instrument token - what the websocket subscribes by. Absent before 24 Nov. */
  token?: number;
}

/** The level that produced the signal, kept so a trade can be audited. */
export interface TriggerLevel {
  pivot: PivotLabel;
  kind: "support" | "resistance";
  /** The pivot price — the level itself. The strike only corroborated it. */
  value: number;
  strike: number;
  /** Dominant side over the other. Null where one side had no open interest. */
  skew: number | null;
  gapPct: number;
}

/** Where the pullback turned, and how far off the EMA that was. */
export interface Retracement {
  /**
   * The furthest point the pullback reached inside the EMA zone — its *low* for
   * a long, its *high* for a short. Named for what it is rather than for one
   * direction, because a field called `low` holding a high is how a sign error
   * survives code review.
   */
  extreme: number;
  /** Distance from that point to the EMA, as a percentage of the EMA. */
  emaGapPct: number;
  /** When price first entered the zone. */
  at: number;
  /** How far the turn off the extreme had gone when the entry was taken, in percent. */
  turnPct: number;
}

/**
 * The band an ADR-measured trade used, so a result can be read back against it.
 * Same keys as a backtest trade's `trigger.adr`.
 */
export interface TradeAdr {
  period: number;
  /** ADR as a percent of price. */
  pct: number;
  /** ADR in rupees — `pct` of the previous official close. */
  rupees: number;
  /** The EMA zone, in rupees. */
  zone: number;
  /** The entry turn and minimum pullback, in rupees. */
  turn: number;
  zoneMultiple: number;
  turnMultiple: number;
}

export interface TradeTrigger {
  setup: SetupId;
  /** Setup A: the resistance that was broken. Setup B: the level crossed. */
  level: TriggerLevel;
  /** Setup B only — the major support price had to be holding above. */
  basis: TriggerLevel | null;
  /** When price first crossed the level. Null when entry and cross coincide. */
  crossedAt: number | null;
  /** The 21 EMA at entry, from the last closed bar. */
  ema: number;
  /** Setup A only — the pullback the entry was taken off. Null for setup B. */
  retracement: Retracement | null;
  /** Underlying price at entry, as opposed to the option premium paid. */
  spot: number;
  /** ADR-measured rules only: the stock's ADR and the bands it set. Absent otherwise. */
  adr?: TradeAdr;
  /**
   * ATR-stop legs (backtest -ATR, -ATR600, -ATR600U; live A and C from long v13 / short v9): the
   * 5-min ATR at entry, the stop it set, and the rupees the ladder stepped in - the trade's own R,
   * or a fixed 600. With a cap (ATR600U): the cap, whether it bit, and the ATR's own points before
   * it did. Absent otherwise.
   */
  atrStop?: {
    atr: number;
    points: number;
    rupees: number;
    ladderBasis: "own-r" | "fixed";
    ladderRupees: number;
    period?: number;
    divisor?: number;
    capRupees?: number;
    capped?: boolean;
    atrPoints?: number;
  };
  /** ATR600U (live A and C): which way the entry came - the re-break (way 1) or the close at the EMA (way 2). */
  path?: "re-break" | "ema-close";
}

/** The exits every backtest trade is also replayed under (backtest/what_if.py). */
export type WhatIfKey = "liveRule" | "breakevenAt15";

export interface WhatIfExit {
  exitPrice: number;
  exitAt: number;
  reason: string;
  profit: number;
  step: number;
}

export type ExitReason =
  | "stop"
  | "trail-stop"
  | "eod-flatten"
  | "manual"
  | "no-quote"
  /**
   * Backtest only. The archive stores ATM±3 each minute, so a position that
   * runs far enough stops being in the data — the contract is still live, but
   * we can no longer see it. The trade is closed at its last known price and
   * counted, rather than discarded or guessed at. Kept countable under its own
   * name because such a trade was ended by the edge of the archive and not by
   * the rule, and a run full of them needs reading with that in mind.
   */
  | "out-of-band"
  /**
   * Backtest only, pullback-stop variant (A-PB, C-PB). Their stop is on the
   * stock; this is the 1.5R premium stop kept under it, standing in for the
   * exchange SL live would rest. Named apart so an option that collapsed while
   * the stock held is never read as the stock stop working.
   */
  | "backstop"
  /**
   * The ATR stop's move to cost (live A and C from long v13 / short v9, and the backtest's
   * ATR legs): the stop had been raised to the entry price and was hit there.
   */
  | "breakeven";

/** One ratchet of the trailing ladder. */
export interface LadderStep {
  at: number;
  /** 2 is the first ratchet — the 1:2 that moves the stop to breakeven-plus-1R. */
  step: number;
  stop: number;
  target: number;
  /** Rupee profit the new stop locks in. */
  locked: number;
}

export interface Fill {
  price: number;
  at: number;
}

/**
 * One paper trade.
 *
 * `buy`, `sell`, `profit` and the timestamps on each fill are the record that
 * was asked for; everything else is the context needed to ask *why* a losing
 * week lost, which a blotter of four columns can never answer.
 */
export interface StrategyTrade {
  _id: string;
  strategyId: string;
  strategyVersion: number;
  /** Denormalised so a trade row can name its strategy without a join. */
  strategyName: string;
  setup: SetupId;
  setupLabel: string;

  /** IST date the trade was opened on — the blotter's grouping key. */
  tradingDate: string;
  symbol: string;
  side: Side;
  instrument: TradeInstrument;
  /** lots x lotSize. The multiplier every rupee figure here is derived from. */
  qty: number;

  buy: Fill;
  sell: (Fill & { reason: ExitReason }) | null;
  /** Rupees. Null while open. */
  profit: number | null;

  /** Live premium stop and target. Both move as the ladder ratchets. */
  stop: number;
  target: number;
  /** 1 until the first ratchet, then 2, 3, … */
  step: number;
  /** Rupees of premium per unit that the configured risk buys. */
  riskPerUnit: number;
  /**
   * True when the premium was cheaper than the risk budget, so the real stop is
   * the premium going to zero rather than the rupee figure asked for. Recorded
   * rather than silently accepted — it means the trade risked less than planned.
   */
  riskCapped: boolean;

  /**
   * When the stop moved to the entry price (the ATR stop's +900 move to cost, live A and C from
   * long v13 / short v9). Absent or null otherwise.
   */
  breakevenAt?: number | null;

  /**
   * Backtest trades only (from 2026-11-25): the same trade replayed under the
   * live exit and under the 1.5R break-even, on the same option minutes. Read by
   * the analysis page's trailing what-if. Absent on live trades and older runs.
   */
  whatIf?: Partial<Record<WhatIfKey, WhatIfExit>> | null;

  /** Last seen premium while open, so the blotter can show running P&L. */
  mtm: (Fill & { profit: number }) | null;
  status: "open" | "closed";
  ladder: LadderStep[];
  trigger: TradeTrigger;

  /** Always true here — this desk has no order placement. */
  paper: boolean;
  openedAt: Date;
  closedAt: Date | null;
}

/** Aggregate for one strategy on one day, for the blotter header. */
export interface TradeDaySummary {
  tradingDate: string;
  strategyId: string;
  strategyName: string;
  trades: number;
  open: number;
  wins: number;
  losses: number;
  profit: number;
}

/* --- Engine state, kept here rather than in engine.ts ----------------------
 *
 * engine.ts reaches for node:fs, mongodb and kiteconnect. The blotter renders
 * these shapes in the browser, and a value import from that module would drag
 * the whole server graph into the client bundle — the same reason eod/types.ts
 * exists apart from eod/report.ts.
 */

export type EngineStatus =
  | "idle"
  | "starting"
  | "running"
  | "no-session"
  | "no-levels"
  | "stopped"
  | "error";

export type PhaseA = "idle" | "below" | "crossed" | "retraced" | "spent";
export type PhaseB = "idle" | "watching" | "spent";
/** Setup C, the short: above the support, broken it, pulled back to the EMA. */
export type PhaseC = "idle" | "above" | "broken" | "retraced" | "spent";

export interface SymbolStatus {
  symbol: string;
  name: string;
  phaseA: PhaseA;
  phaseB: PhaseB;
  phaseC: PhaseC;
  note: string | null;
  ltp: number | null;
  ema: number | null;
  emaReady: boolean;
  majorResistance: number | null;
  majorSupport: number | null;
}

export interface EngineSnapshot {
  strategyId: string;
  strategyName: string;
  version: number;
  status: EngineStatus;
  detail: string | null;
  tradingDate: string | null;
  /** Session the levels being traded were derived from. */
  basedOn: string | null;
  watching: number;
  emaReady: number;
  entriesOpen: boolean;
  entryCutoffIst: string;
  openTrades: number;
  /** Positions open across every strategy, and the desk-wide cap on them. */
  deskOpenTrades: number;
  deskMaxOpen: number;
  /** Signals that fired but were turned away by the book checks, by reason. */
  rejected: Record<string, number>;
  tradesToday: number;
  lastSignalAt: number | null;
  /** Most recent notes, newest last — warm-up gaps, skipped entries, write failures. */
  errors: string[];
}
