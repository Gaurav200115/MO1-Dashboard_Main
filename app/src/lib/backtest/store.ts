import type { Collection, Document } from "mongodb";
import { getDb, isConfigured } from "@/lib/mongo";
import { activeStrategies } from "@/lib/strategy/registry";
import type { DayNet } from "@/lib/strategy/risk";
import type { StrategyTrade } from "@/lib/strategy/types";

/**
 * Reading backtest runs, and asking for new ones.
 *
 * The dashboard never replays anything itself. It writes a `queued` row and the
 * worker on the VPS — which is the only process with the PostgreSQL archive in
 * reach — picks it up. That split is the whole design: the archive is 70 GB of
 * minute data that nothing but the VPS should be reading, and a browser click
 * should not be able to start a twenty-minute job inside a web request.
 *
 * A run's `_id` is a fingerprint of everything that decides its result. Asking
 * for the same backtest twice therefore lands on the same row, which is what
 * makes "you have already run this" the default answer rather than a silent
 * recompute.
 */

const RUNS = "backtest_runs";
const TRADES = "backtest_trades";
const META = "backtest_meta";

export { isConfigured };

export type RunStatus = "queued" | "running" | "done" | "failed";

export interface RunSummary {
  trades: number;
  wins: number;
  losses: number;
  winRate: number | null;
  net: number;
  profitFactor: number | null;
  maxDrawdown: number;
  /** Estimated charges and the net after them (whose: `BacktestRun.chargesBroker`). Absent on runs made before 19 Nov. */
  charges?: number;
  netAfterCharges?: number;
  profitFactorAfterCharges?: number | null;
  maxDrawdownAfterCharges?: number;
  expectancy: number;
}

export interface BacktestRun {
  _id: string;
  /** The legs replayed — A, B, C or any mix. The unit a run is asked for in. */
  setups: string[];
  strategyIds: string[];
  strategies: { id: string; version: number }[];
  from: string;
  to: string;
  fillRule: string;
  gateFloors: Record<string, number>;
  dataRevision: string;
  status: RunStatus;
  progress: { done: number; total: number | null; day: string | null } | null;
  requestedBy: string | null;
  queuedAt: Date;
  startedAt: Date | null;
  finishedAt: Date | null;
  error: string | null;
  sessions?: number;
  trades?: number;
  signals?: number;
  summary?: RunSummary;
  summaryExApprox?: RunSummary;
  /** How many trades rested on the approximated book gate, and how many signals it refused. */
  gateCounts?: Record<string, number>;
  /**
   * Each leg's own figures, always — even when they were replayed together.
   * Being able to read them apart is the whole point of separating them.
   */
  bySetup?: Record<string, RunSummary & { signals: number }>;
  rejected?: Record<string, number>;
  skipped?: Record<string, number>;
  incompleteStockDays?: number;
  /**
   * Whose charges the summaries were estimated at: "Kotak Neo" for runs made or
   * re-priced (`run.py recharge`) from 2026-11-25; absent means Zerodha.
   */
  chargesBroker?: string;
  /** The capital ledger's starting amount, when the run was asked with one. */
  capitalRupees?: number | null;
  /** Lots growing with the balance: 1 lot per this many rupees (₹35,000), never down. */
  lotStepRupees?: number | null;
  /** Realistic costs: ticks of spread paid each way (backtest/costs.py); 0 / absent = none. */
  spreadTicks?: number | null;
  /** Profits are not traded with: trades may use the starting capital at most. */
  fixedCapital?: boolean | null;
  /** No new trade once a day's closed trades have lost this much after charges (lib/backtest/dayLimit.ts). */
  dayLossLimitRupees?: number | null;
  /** Only the month's N most liquid option stocks (liquidity_rank order), re-picked each month; absent = all. */
  topStocks?: number | null;
  /** Top-stocks runs: each month's stocks the run was limited to, rank 1 first ("2026-10": [...]). */
  topStocksByMonth?: Record<string, string[]> | null;
  /** New entries until this IST time (lib/backtest/entryUntil.ts): 15:00 from 2027-01-01 unless 13:00 was picked; absent = 13:00 (asked before). */
  entryUntilIst?: string | null;
  /** The capital ledger (backtest/ledger.py), on runs with a capital. */
  ledger?: LedgerReport | null;
  /** The quant ideas: the marks written under the run (backtest/idea_check.py), as text lines. */
  ideaCheck?: string[] | null;
}

export interface LedgerDay {
  date: string;
  open: number;
  close: number;
  /** Closed P&L that day, before charges. */
  pnl: number;
  charges: number;
  trades: number;
  /** Signals skipped because their premium did not fit in what was left. */
  skipped: number;
  /** Lots the next trade would be sized at, at the day's close (growing-lots runs). */
  lots?: number;
  /** Money paid in at the day's open (monthly top-up runs, A/B/C-ATRF); 0 on other days. */
  deposit?: number;
}

export interface LedgerReport {
  capital: number;
  /**
   * The 2x account rule (2026-12-11): the capital is the account, trades used 1/this of it and the
   * rest was the M2M reserve. Absent on runs made before the rule (they traded the whole balance).
   */
  accountMultiple?: number | null;
  final: number;
  peak: number;
  low: number;
  /** Deepest fall from a peak, rupees (<= 0) and percent of that peak. */
  maxDrawdown: number;
  maxDrawdownPct: number;
  longestUnderwaterDays: number;
  skipped: number;
  /** Set when lots grew with the balance: the rupees that buy each lot. */
  lotStepRupees?: number | null;
  /** Lots reached by the end of the run (never comes down). */
  lots?: number;
  /** Monthly top-up runs (A/B/C-ATRF): rupees paid in each month after the first, total paid
   *  in after the start, everything paid in, and the profit on it (final - paid in). */
  monthlyTopUpRupees?: number | null;
  deposited?: number;
  paidIn?: number;
  profit?: number;
  days: LedgerDay[];
}

/** A backtest trade is a live trade plus where it came from and how it was gated. */
export interface BacktestTrade extends StrategyTrade {
  runId: string;
  gate: "clear" | "approx";
}

/**
 * What the archive holds, published by the worker.
 *
 * The dashboard has no reach into the PostgreSQL archive, so it cannot answer
 * this for itself. Without it a date range can be picked that the archive does
 * not cover, and the run comes back empty with nothing on screen to say why.
 */
export interface ArchiveCoverage {
  options: { stocks: number; from: string; to: string } | null;
  spot: { symbols: number; from: string; to: string } | null;
  months: { month: string; stockDays: number; stocks: number }[];
  /** NIFTY weekly options, for the backtest-only opening-range rule. Absent from older snapshots. */
  indexOptions?: { symbol: string; from: string; to: string; days: number } | null;
  /**
   * The latest month's liquid top-100 (the downloader's liquidity_rank, `selected`), as the backtest
   * worker publishes it - the universe the backtest's stock options cover. The live desk trades only
   * these from long v12 / short v8. Absent from older snapshots.
   */
  liquidUniverse?: { month: string; symbols: string[] } | null;
}

export async function readCoverage(): Promise<{ coverage: ArchiveCoverage; updatedAt: Date } | null> {
  const db = await getDb();
  if (!db) return null;
  const doc = await db
    .collection<{ _id: string; coverage: ArchiveCoverage; updatedAt: Date }>(META)
    .findOne({ _id: "coverage" });
  return doc ? { coverage: doc.coverage, updatedAt: doc.updatedAt } : null;
}

async function runs(): Promise<Collection<BacktestRun> | null> {
  const db = await getDb();
  return db ? db.collection<BacktestRun>(RUNS) : null;
}

async function trades(): Promise<Collection<BacktestTrade> | null> {
  const db = await getDb();
  return db ? db.collection<BacktestTrade>(TRADES) : null;
}

/** `projection` reads only those fields (the Trade analytics run picker). */
export async function listRuns(limit = 50, projection?: Document): Promise<BacktestRun[]> {
  const collection = await runs();
  if (!collection) return [];
  return collection.find({}, projection ? { projection } : {}).sort({ queuedAt: -1 }).limit(limit).toArray();
}

export async function getRun(id: string, projection?: Document): Promise<BacktestRun | null> {
  const collection = await runs();
  if (!collection) return null;
  return collection.findOne({ _id: id }, projection ? { projection } : {});
}

export async function runTrades(runId: string): Promise<BacktestTrade[]> {
  const collection = await trades();
  if (!collection) return [];
  return collection.find({ runId }).sort({ openedAt: 1 }).toArray();
}

export interface DeskRunDays {
  runId: string;
  /** The lowest its account fell to, in rupees: a small account affords fewer trades. Null without a ledger. */
  low: number | null;
  /** Each day's net after charges, oldest first. */
  days: DayNet[];
}

/**
 * The days of the longest finished run of exactly the desk's live legs at their live versions, one lot,
 * with the spread paid, no daily loss limit, every stock and the 13:00 cutoff: how the rule that trades today has behaved.
 */
export async function deskRunDays(): Promise<DeskRunDays | null> {
  const [runCollection, tradeCollection] = await Promise.all([runs(), trades()]);
  if (!runCollection || !tradeCollection) return null;
  const live = activeStrategies();
  const run = await runCollection.findOne(
    {
      status: "done",
      setups: live.flatMap((s) => s.setups.map((leg) => leg.id)).sort(),
      $and: live.map(({ id, version }) => ({ strategies: { $elemMatch: { id, version } } })),
      spreadTicks: { $gte: 1 },
      lotStepRupees: null,
      dayLossLimitRupees: null,
      topStocks: null,
      entryUntilIst: { $in: [null, "13:00"] },
    },
    { sort: { sessions: -1, finishedAt: -1 }, projection: { "ledger.low": 1 } }
  );
  if (!run) return null;
  const days = await tradeCollection
    .aggregate<{ _id: string; net: number }>([
      { $match: { runId: run._id, status: "closed" } },
      { $group: { _id: "$tradingDate", net: { $sum: { $subtract: ["$profit", { $ifNull: ["$charges", 0] }] } } } },
      { $sort: { _id: 1 } },
    ])
    .toArray();
  return { runId: run._id, low: run.ledger?.low ?? null, days: days.map((d) => ({ date: d._id, net: d.net })) };
}

/**
 * Queues a run, or returns the existing one unchanged.
 *
 * `$setOnInsert` rather than an upsert of the whole document: a run that has
 * already finished must not be reset to `queued` because someone asked for it
 * again. The caller is told which of the two happened so the screen can say
 * "already run" instead of pretending to start something.
 */
export async function queueRun(
  id: string,
  fields: Omit<BacktestRun, "_id" | "status" | "progress" | "queuedAt" | "startedAt" | "finishedAt" | "error">
): Promise<{ run: BacktestRun; created: boolean }> {
  const collection = await runs();
  if (!collection) throw new Error("MongoDB is not configured");

  // updateOne rather than findOneAndUpdate so `upsertedCount` says plainly
  // whether this call created the row. Inferring it from the document — a
  // recent `queuedAt`, an absent `startedAt` — gets it wrong for a run someone
  // else queued moments ago, and tells the person their click started something
  // when it did not.
  const result = await collection.updateOne(
    { _id: id },
    {
      $setOnInsert: {
        ...fields,
        status: "queued" as RunStatus,
        progress: { done: 0, total: null, day: null },
        queuedAt: new Date(),
        startedAt: null,
        finishedAt: null,
        error: null,
      },
    },
    { upsert: true }
  );

  const run = await collection.findOne({ _id: id });
  if (!run) throw new Error("could not queue the run");
  return { run, created: result.upsertedCount === 1 };
}

export async function deleteRun(id: string): Promise<void> {
  const [runCollection, tradeCollection] = await Promise.all([runs(), trades()]);
  if (!runCollection || !tradeCollection) throw new Error("MongoDB is not configured");
  await tradeCollection.deleteMany({ runId: id });
  await runCollection.deleteOne({ _id: id });
}

export async function ensureIndexes(): Promise<void> {
  const [runCollection, tradeCollection] = await Promise.all([runs(), trades()]);
  if (!runCollection || !tradeCollection) return;
  await runCollection.createIndex({ status: 1, queuedAt: 1 });
  await tradeCollection.createIndex({ runId: 1 });
  await tradeCollection.createIndex({ runId: 1, tradingDate: 1 });
}
