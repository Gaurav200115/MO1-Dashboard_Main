/**
 * Value at Risk over whole days (2026-12-30). Pure.
 *
 * Read from history: the days are sorted from worst to best and the 95% VaR is the day at the 5%
 * mark - the 14th worst of 277. No bell curve is assumed; trading days do not follow one. A day is
 * the net of its closed trades after charges, and only days with trades count.
 *
 * Every figure is a day's result with its sign, so a loss is negative.
 */

export const VAR_CONFIDENCE = 0.95;
/** Under this the 5% mark falls before the first day. */
export const VAR_MIN_DAYS = 20;
/** The check below: how many days each VaR is read from. */
export const VAR_CHECK_WINDOW = 100;

export interface DayNet {
  date: string;
  net: number;
}

export interface DayRisk {
  days: number;
  from: string;
  to: string;
  /** The day at the 5% mark: about one day in 20 is this bad or worse. Null under VAR_MIN_DAYS. */
  cut: number | null;
  /** The average of that day and the worse ones, and how many they are: the expected shortfall. */
  beyond: { net: number; days: number } | null;
  worst: DayNet;
  /** How often the VaR of the 100 days before was exceeded: near 5% means it can be relied on. */
  check: { exceeded: number; days: number } | null;
}

/** Trades to days, oldest first, after charges. */
export function netByDay(rows: { date: string; profit: number; charges: number }[]): DayNet[] {
  const byDay = new Map<string, number>();
  for (const { date, profit, charges } of rows) byDay.set(date, (byDay.get(date) ?? 0) + profit - charges);
  return [...byDay].map(([date, net]) => ({ date, net })).sort((a, b) => a.date.localeCompare(b.date));
}

/** How many of `n` days are at or beyond the 5% mark. */
function tail(n: number): number {
  return Math.ceil(n * (1 - VAR_CONFIDENCE) - 1e-9);
}

function cutOf(nets: number[]): number {
  return [...nets].sort((a, b) => a - b)[tail(nets.length) - 1];
}

/** `days` oldest first, as `netByDay` returns them. Null without any. */
export function dayRisk(days: DayNet[]): DayRisk | null {
  if (days.length === 0) return null;
  const nets = days.map((d) => d.net);
  const worst = days.reduce((w, d) => (d.net < w.net ? d : w), days[0]);
  const enough = days.length >= VAR_MIN_DAYS;
  const bad = enough ? [...nets].sort((a, b) => a - b).slice(0, tail(nets.length)) : [];

  let check: DayRisk["check"] = null;
  const tested = days.length - VAR_CHECK_WINDOW;
  if (tested >= VAR_CHECK_WINDOW) {
    let exceeded = 0;
    for (let i = VAR_CHECK_WINDOW; i < nets.length; i += 1) {
      if (nets[i] < cutOf(nets.slice(i - VAR_CHECK_WINDOW, i))) exceeded += 1;
    }
    check = { exceeded, days: tested };
  }

  return {
    days: days.length,
    from: days[0].date,
    to: days[days.length - 1].date,
    cut: enough ? bad[bad.length - 1] : null,
    beyond: enough ? { net: bad.reduce((a, b) => a + b, 0) / bad.length, days: bad.length } : null,
    worst,
    check,
  };
}
