import type {
  ExitReason,
  LadderStep,
  SetupId,
  StrategyDefinition,
  StrategyRisk,
  StrategyTrade,
  TradeTrigger,
} from "./types";

/**
 * Turning a rupee risk budget into premium levels, and walking the trailing
 * ladder.
 *
 * All of it is arithmetic on one number: the risk unit, R, expressed per unit of
 * the option rather than per trade. A 550 rupee budget on a 250-unit lot is
 * 2.20 of premium, so the stop sits 2.20 below the fill and every rung of the
 * ladder is another 2.20. Working in per-unit terms keeps the ladder identical
 * across stocks whose lot sizes differ by two orders of magnitude.
 */

/**
 * NSE quotes options in five-paise ticks, but nothing here is rounded to them.
 * These levels are thresholds a live premium is compared against, not orders
 * being placed — this desk has no order placement — so snapping them to a tick
 * would add error rather than remove it.
 */

export interface Sizing {
  qty: number;
  /** Rupees of premium per unit that the risk budget buys. */
  riskPerUnit: number;
  stop: number;
  target: number;
  /** True where the premium could not absorb a full R without going negative. */
  riskCapped: boolean;
}

/** A premium cannot trade below five paise, so that is the floor a stop can sit at. */
const PREMIUM_FLOOR = 0.05;

export function sizeTrade(entry: number, lotSize: number, risk: StrategyRisk): Sizing {
  const qty = lotSize * risk.lots;
  if (qty <= 0) throw new Error(`Cannot size a trade with qty ${qty}`);

  const riskPerUnit = risk.rupeesPerTrade / qty;
  const raw = entry - riskPerUnit;

  /*
   * A cheap premium can be worth less than the risk budget: 550 of risk on a
   * 1,250-unit lot is 0.44 per unit, which is fine, but 550 on a 100-unit lot is
   * 5.50, and an ATM premium of 4 cannot fall that far. The trade is still
   * taken — it simply risks the whole premium instead of the planned figure —
   * and the shortfall is recorded rather than quietly rounded away, because it
   * means that trade contributed less than a full R to the sample.
   */
  const riskCapped = raw <= PREMIUM_FLOOR;

  return {
    qty,
    riskPerUnit,
    stop: riskCapped ? PREMIUM_FLOOR : raw,
    target: entry + risk.rewardMultiple * riskPerUnit,
    riskCapped,
  };
}

/** The risk a setup trades under: the strategy's, with that setup's own `legRisk` on top. */
export function riskFor(strategy: Pick<StrategyDefinition, "risk" | "legRisk">, setup: SetupId): StrategyRisk {
  const over = strategy.legRisk?.[setup];
  return over ? { ...strategy.risk, ...over } : strategy.risk;
}

export type AtrStop = NonNullable<TradeTrigger["atrStop"]>;

/**
 * The ATR stop for one trade (long v13 / short v9, A and C), from the stock's 5-min ATR at the
 * entry - the backtest's atr_stop.plan, number for number.
 *
 *   points  ATR / divisor (divisor 1: the full ATR), in option premium points
 *   cap     over `atrMaxRiskRupees` for the trade, the points shrink to cap / qty, rounded DOWN to
 *           the contract's tick so it never costs more: lot 300 -> 3.333 -> 3.30. Qty unchanged.
 *
 * Null with no ATR (fewer than 14 closed bars) - the trade is skipped, never given a made-up stop.
 */
export function planAtrStop(
  atr: number | null,
  qty: number,
  risk: StrategyRisk,
  tick = 0.05
): AtrStop | null {
  if (atr == null || !(atr > 0) || qty <= 0) return null;
  const divisor = risk.atrStopDivisor ?? 1;
  const atrPoints = atr / divisor;
  let points = atrPoints;
  const cap = risk.atrMaxRiskRupees;
  let capped = false;
  if (cap != null && points * qty > cap + 1e-9) {
    points = Math.round(Math.floor(cap / qty / tick + 1e-9) * tick * 1e6) / 1e6;
    capped = true;
  }
  const rupees = points * qty;
  const fixed = risk.ladderBasis === "fixed";
  return {
    atr,
    period: risk.atrPeriod,
    divisor,
    points,
    rupees,
    ladderBasis: fixed ? "fixed" : "own-r",
    ladderRupees: fixed ? risk.rupeesPerTrade : rupees,
    ...(cap != null ? { capRupees: cap, capped, atrPoints } : {}),
  };
}

/**
 * Sizing under the ATR stop: the stop is the ATR points under the entry, and `riskPerUnit` is
 * those points - the trade's real risk, which the book checks, the real order's entry room and its
 * exchange stop all read. The first target is two ladder units up (+1,200 on the 600 ladder).
 */
export function sizeAtrTrade(entry: number, lotSize: number, risk: StrategyRisk, stop: AtrStop): Sizing {
  const qty = lotSize * risk.lots;
  if (qty <= 0) throw new Error(`Cannot size a trade with qty ${qty}`);
  const raw = entry - stop.points;
  const riskCapped = raw <= PREMIUM_FLOOR;
  return {
    qty,
    riskPerUnit: stop.points,
    stop: riskCapped ? PREMIUM_FLOOR : raw,
    target: entry + risk.rewardMultiple * (stop.ladderRupees / qty),
    riskCapped,
  };
}

/**
 * Premium per unit one rung of a trade's ladder is worth: the fixed 600 over the lot on the ATR
 * legs, the trade's own risk per unit on every other.
 */
export function ladderUnit(trade: Pick<StrategyTrade, "riskPerUnit" | "qty" | "trigger">): number {
  const atr = trade.trigger?.atrStop;
  return atr && atr.ladderBasis === "fixed" ? atr.ladderRupees / trade.qty : trade.riskPerUnit;
}

/**
 * The verdict for an open trade, on its own ladder. A trade on the ATR stop's fixed ladder steps
 * in its 600 unit (its stop is the ATR, so the two differ); every other trade exactly as
 * `evaluate`. A stop hit after the move to cost is a "breakeven".
 */
export function evaluateTrade(
  trade: Pick<
    StrategyTrade,
    "buy" | "qty" | "step" | "stop" | "target" | "riskPerUnit" | "status" | "trigger" | "breakevenAt"
  >,
  last: number,
  risk: StrategyRisk,
  at: number
): Verdict {
  const atr = trade.trigger?.atrStop;
  const fixed = atr != null && atr.ladderBasis === "fixed";
  const verdict = fixed
    ? evaluate({ ...trade, riskPerUnit: ladderUnit(trade) }, last, { ...risk, rupeesPerTrade: atr.ladderRupees }, at)
    : evaluate(trade, last, risk, at);
  if (
    verdict.action === "exit" &&
    verdict.reason === "stop" &&
    trade.breakevenAt != null &&
    trade.stop === trade.buy.price
  ) {
    return { action: "exit", reason: "breakeven" };
  }
  return verdict;
}

/**
 * The move to cost (`breakevenAtR`, the ATR legs: 1.5 ladder units = +900): once the premium has
 * reached it, the stop goes to the entry price. Only ever raises the stop, so after the first rung
 * has put it at +600 this does nothing. Read after the ladder, as the backtest does. Returns the
 * new stop, or null when nothing moves.
 */
export function breakevenStop(
  trade: Pick<StrategyTrade, "buy" | "stop" | "riskPerUnit" | "qty" | "trigger">,
  last: number,
  risk: StrategyRisk
): number | null {
  const multiple = risk.breakevenAtR;
  if (multiple == null || trade.stop >= trade.buy.price) return null;
  return last >= trade.buy.price + multiple * ladderUnit(trade) ? trade.buy.price : null;
}

/**
 * Rupee profit at a given premium.
 *
 * Direction-agnostic because every position here is a bought option: a short on
 * the underlying is a bought put, so the premium still has to rise for the trade
 * to make money. There is no sign to flip anywhere in this file.
 */
export function profitAt(trade: Pick<StrategyTrade, "buy" | "qty">, premium: number): number {
  return (premium - trade.buy.price) * trade.qty;
}

/**
 * Stop and target in R-units for a given rung.
 *
 * Rung 1 is the opening position: stop one R below the fill, target at the
 * configured reward multiple. On the 550 / 1:2 / start-at-1:2 defaults this
 * produces exactly the specified ladder:
 *
 *   +1100 (1:2)  stop -> +550         the first move
 *   +1650 (1:3)  stop -> +1100        one checkpoint behind from here on
 *   +2200 (1:4)  stop -> +1650
 *   +2750 (1:5)  stop -> +2200
 */
export function rungLevels(step: number, risk: StrategyRisk): { stopR: number; targetR: number } {
  const { rewardMultiple: reward, trailStartMultiple: start, trailLockMultiple: lock } = risk;
  if (step <= 1) return { stopR: -1, targetR: reward };

  // Rung n has been reached by touching the rung-(n-1) target, which sat at
  // (reward + n - 2) R.
  const reached = reward + step - 2;

  /*
   * Three regimes. Below the trail start the stop does not move at all. At the
   * start multiple it jumps to the lock, and above that it follows one
   * checkpoint behind.
   *
   * On the current 1:2 / +1R settings the first two collapse into the third —
   * the lock and "one behind" are the same number at 1:2 — so the ladder reads
   * as a single rule. That is a property of these parameters, not of the shape:
   * the start and the lock are still independent, and a configuration that
   * locks breakeven at 1:2, or waits until 1:4, still works. Keeping the three
   * regimes is what lets a backtest sweep them.
   */
  const stopR = reached < start ? -1 : reached === start ? lock : reached - 1;
  return { stopR, targetR: reached + 1 };
}

export interface Advance {
  stop: number;
  target: number;
  step: number;
  /** One entry per rung crossed — a gap can clear more than one at a time. */
  steps: LadderStep[];
}

/**
 * Walks the ladder forward to wherever the premium has reached.
 *
 * Loops rather than advancing a single rung, because the premium is sampled on a
 * poll: a fast move can clear two rungs between two reads, and stopping at the
 * first would leave the stop a full R behind where the rule says it should be.
 */
export function advanceLadder(
  trade: Pick<StrategyTrade, "buy" | "qty" | "step" | "stop" | "target" | "riskPerUnit">,
  premium: number,
  risk: StrategyRisk,
  at: number
): Advance | null {
  if (risk.trail === "single" && trade.step >= 2) return null;

  const entry = trade.buy.price;
  const unit = trade.riskPerUnit;
  let step = trade.step;
  let stop = trade.stop;
  let target = trade.target;
  const steps: LadderStep[] = [];

  // Bounded so a nonsensical premium — a bad tick, a zero unit — cannot spin.
  while (premium >= target && steps.length < 64) {
    step += 1;
    const { stopR, targetR } = rungLevels(step, risk);
    stop = entry + stopR * unit;
    target = entry + targetR * unit;
    steps.push({ at, step, stop, target, locked: stopR * risk.rupeesPerTrade });
    if (risk.trail === "single") break;
  }

  return steps.length > 0 ? { stop, target, step, steps } : null;
}

export type Verdict =
  | { action: "hold" }
  | { action: "trail"; advance: Advance }
  | { action: "exit"; reason: ExitReason };

/**
 * What to do with an open trade at the premium just read.
 *
 * The stop is checked before the ladder. Both cannot be true of one premium, but
 * the order states the priority plainly: a trade is never ratcheted on the same
 * read that takes it out.
 *
 * Monitoring uses the last traded price while the fill itself crosses the
 * spread. That is how it actually happens — the stop triggers on a print, and
 * what you get is the bid — and keeping the two apart is what stops the blotter
 * flattering itself by half a spread on every exit.
 */
export function evaluate(
  trade: Pick<
    StrategyTrade,
    "buy" | "qty" | "step" | "stop" | "target" | "riskPerUnit" | "status"
  >,
  last: number,
  risk: StrategyRisk,
  at: number
): Verdict {
  if (trade.status !== "open") return { action: "hold" };

  if (last <= trade.stop) {
    /*
     * Which stop it was is decided by where the stop sits, not by how many
     * checkpoints have gone by. Under a ladder that does not move until 1:3, a
     * trade can be two checkpoints in and still be stopped out on its original
     * stop — calling that a trailing stop would report a loss as a locked gain.
     */
    const trailed = trade.stop > trade.buy.price;
    return { action: "exit", reason: trailed ? "trail-stop" : "stop" };
  }

  // In single-ratchet mode the target is a real exit once the one ratchet is
  // spent. In ladder mode it is only ever the trigger for the next rung, so the
  // trade can be closed by nothing but its trailing stop.
  if (risk.trail === "single" && trade.step >= 2 && last >= trade.target) {
    return { action: "exit", reason: "trail-stop" };
  }

  const advance = advanceLadder(trade, last, risk, at);
  return advance ? { action: "trail", advance } : { action: "hold" };
}
