import { createHash } from "node:crypto";
import { ENTRY_UNTIL } from "./entryUntil";

/**
 * A backtest run's id, from the three things the person actually chose: which
 * legs to replay, and over what dates.
 *
 * The other half of `run_key` in app/scripts/backtest/backtest/runner.py, and
 * it has to agree with it exactly — the dashboard queues runs under this id and
 * the worker reads them back under the same one. If the two ever disagree,
 * nothing errors: "you have already run this" simply stops working, and every
 * repeat quietly replays from scratch. `tests/test_session.py` pins the Python
 * side to this same sha1 so the pair cannot drift unnoticed.
 *
 * Deliberately not a hash of everything that decides the result. The dashboard
 * has no reach into the PostgreSQL archive, so it cannot know how much data
 * exists — and a key including that could only ever be computed on the VPS,
 * which would mean the screen could not answer "already run" until the worker
 * had picked the job up. What the key leaves out is recorded on the run instead
 * (`dataRevision`, `gateFloors`, the rule versions) and shown beside it.
 */
/** The balance that buys one more lot when a run's lots grow - of the usable half (backtest/ledger.py LOT_STEP_RUPEES). */
export const LOT_STEP_RUPEES = 35000;

/** The account holds twice what trades use (backtest/ledger.py ACCOUNT_MULTIPLE): half trades, half M2M reserve. */
export const ACCOUNT_MULTIPLE = 2;

export function runKey(
  setupIds: string[],
  from: string,
  to: string,
  capital?: number | null,
  lotStep?: number | null,
  spreadTicks?: number | null,
  fixedCapital?: boolean | null,
  dayLossLimit?: number | null,
  topStocks?: number | null,
  entryUntil?: string | null
): string {
  let base = [[...setupIds].sort().join(","), from, to].join("|");
  // A run with a capital ledger is its own run: the capital joins the id, and
  // only when set, so every run made before the ledger keeps its id.
  if (capital) base += `|capital=${Math.round(capital)}`;
  // The 2x account rule (backtest/ledger.py, 2026-12-11): a ledger run trades half its capital, so it is
  // a different run from every one made before the rule - those keep their ids and results.
  if (capital) base += "|account=2x";
  // Lots growing with the balance: its own run, the same way (runner.run_key).
  if (lotStep) base += `|lotstep=${Math.round(lotStep)}`;
  // Realistic costs (backtest/costs.py) and fixed capital: their own runs, the same way.
  if (spreadTicks) base += `|spread=${Math.round(spreadTicks)}`;
  if (fixedCapital && capital) base += "|fixed";
  // The daily loss limit: its own run, the same way.
  if (dayLossLimit) base += `|daylimit=${Math.round(dayLossLimit)}`;
  // Top stocks (only the month's N most liquid option stocks): its own run, the same way.
  if (topStocks) base += `|top=${Math.round(topStocks)}`;
  // Entries until another time than the rule's own 13:00 (lib/backtest/entryUntil.ts): its own run, the same way.
  // 13:00 adds nothing, so a 13:00 run keeps the id every run had before the setting.
  if (entryUntil && entryUntil !== ENTRY_UNTIL.own) base += `|until=${entryUntil}`;
  return createHash("sha1").update(base, "utf8").digest("hex").slice(0, 16);
}
