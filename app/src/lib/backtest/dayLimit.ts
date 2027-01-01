import type { BacktestRun } from "./store";
import type { SetupOption } from "./setups";

/**
 * The backtest's daily loss limit (2026-12-30): once a day's closed trades have lost this much after
 * charges, the replay takes no new trade that day. The rule is in backtest/runner.py; the paper and
 * live desks have none. Types and numbers only, so client components can import them.
 */
export const DAY_LIMIT = { default: 2_500, min: 500, max: 1_000_000 } as const;

/** The report's own names for it (runner.py DAY_LIMIT_DAYS / DAY_LIMIT_REFUSED). */
const DAYS = "days the daily loss limit was reached";
const REFUSED = "daily loss limit";

/** Rules with a replay of their own: they hold for days, or trade once a day (NIFTY's afternoon PM- rules). */
const OWN_REPLAY = ["h1-", "mtf-", "pm-"];

/** Whether every one of these setups is a day trade the limit can stop. */
export function takesDayLimit(setups: Pick<SetupOption, "book">[]): boolean {
  return setups.every(({ book }) => !OWN_REPLAY.some((prefix) => book.startsWith(prefix)));
}

/** What the limit did in a finished run, or null when it had none. */
export function dayLimitOf(run: Pick<BacktestRun, "dayLossLimitRupees" | "skipped" | "rejected" | "sessions">) {
  if (!run.dayLossLimitRupees) return null;
  return { rupees: run.dayLossLimitRupees, days: run.skipped?.[DAYS] ?? 0, refused: run.rejected?.[REFUSED] ?? 0, sessions: run.sessions ?? 0 };
}
