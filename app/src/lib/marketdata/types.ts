/**
 * Shapes the /api/explorer route returns, shared by the route and the History analysis pages.
 * Prices are rupees. Bar times are seconds with IST folded in (a 09:15 IST bar reads 09:15 on a
 * chart axis that shows UTC), which is what lightweight-charts expects for a local-time axis.
 */

export type Timeframe = "1" | "5" | "15" | "60" | "D";

export interface Bar {
  t: number;
  o: number;
  h: number;
  l: number;
  c: number;
  v: number;
}

export interface MonthSummary {
  /** "YYYY-MM" */
  month: string;
  selected: number;
  tradingDays: number;
}

export interface ExplorerOverview {
  months: MonthSummary[];
  /** First and last day with India VIX bars, null before the first download. */
  vix: { from: string; to: string } | null;
  /** First and last trading day of the downloaded range. */
  range: { from: string; to: string } | null;
}

export interface RankedStock {
  symbol: string;
  company: string | null;
  industry: string | null;
  rank: number;
  /** Median daily turnover, rupees, nearest monthly expiry ATM-3..ATM+3, over the ranking days. */
  turnover: number | null;
  /** Median daily contracts traded on the same strikes; null on months ranked before 2026-12-15. */
  volume: number | null;
  atmOiLots: number | null;
  rankedFrom: string | null;
  rankedTo: string | null;
  /** The settings that ranked the month, e.g. "top 60 by volume, ..."; null = top 100 by turnover. */
  rule: string | null;
  /** Trading days of this month with option minute data. */
  optionDays: number;
}

export interface MonthDetail {
  month: string;
  days: string[];
  stocks: RankedStock[];
}

export interface OptionContract {
  expiry: string;
  strike: number;
  type: "CE" | "PE";
  bars: number;
  /** Minutes this strike was the at-the-money one. */
  atmMinutes: number;
  first: string;
  last: string;
}

export interface ChainRow {
  strike: number;
  ce: ChainSide | null;
  pe: ChainSide | null;
}

export interface ChainSide {
  close: number | null;
  oi: number;
  chgOi: number;
  contracts: number;
  turnover: number | null;
}

export interface ChainDay {
  symbol: string;
  date: string;
  expiry: string | null;
  expiries: string[];
  spot: number | null;
  future: { expiry: string; close: number | null; oi: number; chgOi: number } | null;
  lotSize: number | null;
  rows: ChainRow[];
  maxPain: number | null;
}

export type BuildUp = "Long build-up" | "Short build-up" | "Short covering" | "Long unwinding";

export interface OiDay {
  date: string;
  expiry: string | null;
  spot: number | null;
  ceOi: number;
  peOi: number;
  ceChg: number;
  peChg: number;
  pcr: number | null;
  maxPain: number | null;
  futClose: number | null;
  futOi: number | null;
  futChgOi: number | null;
  buildUp: BuildUp | null;
}

export type Reply<T> = { available: true; data: T } | { available: false; reason: string };

// ---------------------------------------------------------------- the NIFTY option chain replay

/** A day with NIFTY minute options; `wide` once the strikes out to ATM+-10 are in (the chain). */
export interface NiftyChainDate {
  d: string;
  wide: boolean;
}

/** One contract's minute bars on the day: `m` is minutes from 09:15 IST (0..374). */
export interface NiftyChainContract {
  strike: number;
  type: "CE" | "PE";
  /** The day before, from NSE's F&O bhavcopy: the base of Chng and Chng in OI. */
  prevClose: number | null;
  prevOi: number | null;
  m: number[];
  close: number[];
  /** Shares traded in the minute. */
  vol: number[];
  /** Open interest at the minute, shares. */
  oi: (number | null)[];
  /** Dhan's IV, as Dhan sends it; null on rows stored before 2026-12-18. */
  dhanIv: (number | null)[];
}

export interface NiftyChainDay {
  date: string;
  expiry: string;
  expiries: string[];
  prevDate: string | null;
  lotSize: number | null;
  /** NIFTY spot close per minute (0..374), null where it has no bar. */
  spot: (number | null)[];
  contracts: NiftyChainContract[];
}
