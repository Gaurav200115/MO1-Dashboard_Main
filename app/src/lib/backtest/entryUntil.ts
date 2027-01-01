/**
 * The backtest's "entries until" (2026-12-31, Gaurav: "open the gates of backtesting for A, B and C for all
 * the time ... previously we have a time constraint of 1 PM"): the desk's day trades take new entries until
 * this IST time instead of the rule's own 13:00 - strictly before it, as the 13:00 is. Every trade is still
 * flat at 15:15, so 15:15 is the latest. The paper and live desks keep 13:00.
 *
 * 2027-01-01 (Gaurav: "in every run, in every backtest, we would be running till 15, means 3 p.m."): 15:00 is
 * the default for every backtest of the desk's day trades - the Backtest page starts on it, and a request
 * that names no time (an old page) gets it too. 13:00 can still be picked, to compare with live.
 *
 * The other half of `entry_until_for` in backtest/runner.py. Every new run stores its time; a run stored
 * without one was asked before 2027-01-01 under the 13:00. A 13:00 run adds nothing to the id (key.ts), so it
 * keeps the id runs always had. Types and numbers only, so client components can import them.
 */
export const ENTRY_UNTIL = {
  /** The desk's own cutoff (registry.ts entryCutoffIst, and every backtest variant's): nothing in the run id. */
  own: "13:00",
  /** Every backtest, unless 13:00 is picked. */
  default: "15:00",
  earliest: "09:16",
  /** The flatten: nothing can be entered after it. */
  latest: "15:15",
} as const;

/** The choices the Backtest page offers. */
export const ENTRY_UNTIL_CHOICES: { value: string; label: string }[] = [
  { value: ENTRY_UNTIL.default, label: "15:00 (every backtest)" },
  { value: ENTRY_UNTIL.own, label: "13:00 (as live)" },
];

/**
 * A request's "entries until" as stored on the run. For the desk's day trades (`dayTrades`): the time asked
 * for, or 15:00 when none is. For the rules with a replay of their own (the swings): null, and a time is
 * refused. Throws a message for a time that is not one, or outside 09:16 .. 15:15.
 */
export function entryUntilFor(value: unknown, dayTrades = true): string | null {
  const given = !(value === null || value === undefined || String(value).trim() === "");
  if (!dayTrades) {
    if (given) throw new Error("entries until works on the desk's day trades only (A/B/C and their variants)");
    return null;
  }
  const text = given ? String(value).trim() : ENTRY_UNTIL.default;
  if (!/^\d{2}:\d{2}$/.test(text) || Number(text.slice(0, 2)) > 23 || Number(text.slice(3)) > 59) {
    throw new Error(`entries until must be a time like 15:00, not ${JSON.stringify(value)}`);
  }
  if (text < ENTRY_UNTIL.earliest || text > ENTRY_UNTIL.latest) {
    throw new Error(`entries until must be from ${ENTRY_UNTIL.earliest} to ${ENTRY_UNTIL.latest} (every trade is flat by then)`);
  }
  return text;
}
