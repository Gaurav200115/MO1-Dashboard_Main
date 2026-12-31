/**
 * The backtest's "entries until" (2026-12-31, Gaurav: "open the gates of backtesting for A, B and C for all
 * the time ... previously we have a time constraint of 1 PM, now it should be till 3:15 PM"): a run setting,
 * backtest only, that lets the desk's day trades take new entries until this IST time instead of the rule's
 * own 13:00 - strictly before it, as the 13:00 is. Every trade is still flat at 15:15, so 15:15 (the last
 * entry on the 15:14 close) is the latest. The paper and live desks keep 13:00.
 *
 * The other half of `entry_until_for` in backtest/runner.py: a run left at the rule's own 13:00 is stored
 * without the setting, so it keeps the id it always had. Types and numbers only, so client components can
 * import them.
 */
export const ENTRY_UNTIL = {
  /** The desk's own cutoff (registry.ts entryCutoffIst, and every backtest variant's): no setting. */
  own: "13:00",
  /** What the Backtest page starts on. */
  default: "15:15",
  earliest: "09:16",
  /** The flatten: nothing can be entered after it. */
  latest: "15:15",
} as const;

/** The choices the Backtest page offers. */
export const ENTRY_UNTIL_CHOICES: { value: string; label: string }[] = [
  { value: ENTRY_UNTIL.own, label: "13:00 (as live)" },
  { value: ENTRY_UNTIL.latest, label: "15:15 (to the close-out)" },
];

/**
 * A request's "entries until" as stored on the run: null for none or the rule's own 13:00, the "HH:MM"
 * otherwise. Throws a message for anything else.
 */
export function entryUntilFor(value: unknown): string | null {
  if (value === null || value === undefined || value === "") return null;
  const text = String(value).trim();
  if (!/^\d{2}:\d{2}$/.test(text) || Number(text.slice(0, 2)) > 23 || Number(text.slice(3)) > 59) {
    throw new Error(`entries until must be a time like 15:15, not ${JSON.stringify(value)}`);
  }
  if (text < ENTRY_UNTIL.earliest || text > ENTRY_UNTIL.latest) {
    throw new Error(`entries until must be from ${ENTRY_UNTIL.earliest} to ${ENTRY_UNTIL.latest} (every trade is flat by then)`);
  }
  return text === ENTRY_UNTIL.own ? null : text;
}
