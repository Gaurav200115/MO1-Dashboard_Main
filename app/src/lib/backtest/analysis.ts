import { getDb } from "@/lib/mongo";

/**
 * The Trade analytics & strategy optimization engine's stored results (2026-12-11).
 *
 * The tab's Analyse button queues a run here; the backtest worker on the VPS computes everything
 * once (app/scripts/backtest/backtest/analysis.py) and writes `result`; the tab only reads it.
 * Field names mirror analysis.py.
 */

export const ANALYSIS = "backtest_analysis";

export type AnalysisStatus = "queued" | "running" | "done" | "failed";

export interface Stats {
  trades: number;
  wins?: number;
  winPct?: number;
  net?: number;
  expectancy?: number;
  avgWin?: number | null;
  avgLoss?: number | null;
  pf?: number | null;
  maxDD?: number;
  losingStreak?: number;
  lowSample?: boolean;
}

export type Group = Stats & { key: string };

export interface TradeCard {
  id: string;
  day: string;
  symbol: string;
  leg: string;
  side: string;
  pivot: string | null;
  path: string | null;
  in: string;
  out: string;
  reason: string;
  net: number;
  r: number | null;
  dte: number | null;
  mfeR?: number | null;
  maeR?: number | null;
  givebackR?: number | null;
  afterR?: number | null;
  flags: string[];
}

export type WhatIfRow = { label: string; nowFor: string[]; all: Stats } & Record<string, Stats | string | string[]>;

/** W4: one stop x take-profit pair; each part keyed "all" + leg. */
export interface GridCell {
  stop: number;
  target: number | null;
  now: boolean;
  full: Record<string, Stats>;
  pick: Record<string, Stats>;
  check: Record<string, Stats>;
}

export interface Grid {
  stops: number[];
  targets: (number | null)[];
  checkFrom: string;
  goalWinPct: number;
  minTrades: number;
  cells: GridCell[];
  picks: Record<string, { bestExpectancy: number | null; bestAtGoal: number | null }>;
}

/** One row's stats on the whole run (full), its first ⅔ of days (pick) and last ⅓ (check); each keyed "all" + leg. */
export interface SplitStats {
  full: Record<string, Stats>;
  pick: Record<string, Stats>;
  check: Record<string, Stats>;
}

/** W5: every leg's trades under five exits in the trade's own R (analysis.py SHAPES). */
export interface ExitShapes {
  legs: string[];
  checkFrom: string;
  minTrades: number;
  shapes: (SplitStats & { shape: string })[];
  best: Record<string, number | null>; // index into shapes: best ₹ a trade on the first ⅔
}

/** F: the A/C filters and every combination of them, on the A and C trades' own exits. */
export interface AcFilters {
  legs: string[];
  checkFrom: string;
  minTrades: number;
  roomMinAtr: number;
  unknown: Record<string, number>;
  combos: (SplitStats & { filters: string[] })[];
  best: Record<string, number | null>; // index into combos
  room: (SplitStats & { bucket: string })[];
}

export interface DeskDay {
  day: string;
  backtest: number;
  desk: number;
  matched: number;
  onlyBacktest: string[];
  onlyDesk: string[];
  entryGap: number | null;
  backtestPnl: number;
  deskPnl: number;
  liveSent: number;
  liveFilled: number;
  livePnl: number;
}

export interface AnalysisResult {
  summary: Record<string, Stats>;
  breakdowns: Record<string, Group[]>;
  reach: {
    trades: number;
    reached?: Record<string, number>;
    losersOnce1R?: number;
    losers?: number;
    avgGivebackR?: number | null;
    afterExit1R?: number;
  };
  compliance: { checked: number; flagged: number };
  cards: TradeCard[];
  whatIf: {
    replayed: number;
    notReplayed: number;
    legs: string[];
    tables: Record<string, WhatIfRow[]>;
    grid?: Grid | null; // absent on analyses made before 2026-12-15
  };
  exitShapes?: ExitShapes | null; // absent on analyses made before 2026-12-30; null: nothing replayed
  acFilters?: AcFilters | null; // absent before 2026-12-30; null: no A or C trades
  monteCarlo: {
    paths: number;
    trades: number;
    drawdown: { p50: number; p95: number; p99: number };
    losingStreak: { p50: number; p95: number; p99: number };
    final: { p5: number; p50: number; p95: number };
    lossChancePct: number;
    drawdownPctOfAccount95?: number;
  } | null;
  market: {
    rules: Record<string, number | null> | null;
    groups: Record<string, Group[]>;
  };
  deskMatch: {
    applicable: boolean;
    note?: string;
    from?: string;
    days?: DeskDay[];
    totals?: Record<string, number>;
  };
}

export interface AnalysisDoc {
  _id: string;
  status: AnalysisStatus;
  queuedAt: Date;
  startedAt?: Date | null;
  finishedAt?: Date | null;
  progress?: { done: number; total: number } | null;
  error?: string | null;
  result?: AnalysisResult;
}

async function collection() {
  const db = await getDb();
  return db ? db.collection<AnalysisDoc>(ANALYSIS) : null;
}

/** One run's analysis; `light` leaves the result out (for polling while it runs). */
export async function getAnalysis(runId: string, light = false): Promise<AnalysisDoc | null> {
  const c = await collection();
  if (!c) return null;
  return c.findOne({ _id: runId }, light ? { projection: { result: 0 } } : undefined);
}

/** Queues (or re-queues) a run's analysis; one already queued or running is left as it is. */
export async function queueAnalysis(runId: string): Promise<AnalysisDoc> {
  const c = await collection();
  if (!c) throw new Error("MongoDB is not configured");
  const now = await c.findOne({ _id: runId }, { projection: { result: 0 } });
  if (now && (now.status === "queued" || now.status === "running")) return now;
  await c.updateOne(
    { _id: runId },
    { $set: { status: "queued", queuedAt: new Date(), progress: null, error: null }, $unset: { result: "" } },
    { upsert: true }
  );
  return { _id: runId, status: "queued", queuedAt: new Date() };
}

export async function deleteAnalysis(runId: string): Promise<void> {
  const c = await collection();
  if (c) await c.deleteOne({ _id: runId });
}
