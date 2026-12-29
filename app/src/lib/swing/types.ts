/**
 * The Swing section (2026-12-30): stocks of the leading sectors that have been moving sideways and
 * whose 55 EMA has just crossed over the 144 EMA. A list to study by hand - nothing here places,
 * sizes or suggests an order, on paper or live.
 *
 * Types and the rule's numbers only, so client components can import them.
 */

/** The rule, in the numbers agreed for the MTF swing backtest (29 Dec) unless marked. */
export const SWING_RULE = {
  /** Sectors by 1-month (21-session) return at the previous close; the backtest had 3. */
  topSectors: 5,
  candleMinutes: 15,
  /** Every 15-minute close of at least this many sessions is between weekly S1 and R2. */
  rangeSessionsMin: 5,
  /** The volume profile looks back over at most this many sessions of the range. */
  rangeSessionsMax: 10,
  emaFast: 55,
  emaSlow: 144,
  /** "Just past the EMA": the cross is from today or one of this many sessions before it. */
  crossSessionsBack: 2,
  profileRows: 24,
  /** The stop is this many pivots under the most traded price. */
  stopPivotsBelow: 2,
  newsDays: 7,
  newsMax: 5,
} as const;

export interface SwingNews {
  title: string;
  source: string;
  url: string;
  at: number;
}

export interface SwingStock {
  symbol: string;
  name: string;
  /** The last finished 15-minute close; the page shows the live price beside it. */
  close: number;
  /** When the candle that crossed closed. */
  crossedAt: number;
  /** 0 = in the latest session. */
  crossedSessionsAgo: number;
  rangeFrom: string;
  rangeSessions: number;
  /** This week's S1 and R2: the edges of the range. */
  low: number;
  high: number;
  /** The price that traded the most from the range's start to the cross. Null when unread. */
  mostTraded: number | null;
  stop: { name: string; price: number } | null;
  monthReturnPct: number | null;
  news: SwingNews[];
  /** The news could not be read; an empty list without this means there is none. */
  newsFailed: boolean;
}

export interface SwingSector {
  place: number;
  sector: string;
  returnPct: number | null;
  /** Stocks read, and how many of those are inside the range now, crossed or not. */
  read: number;
  inRange: number;
  /** Newest cross first. */
  stocks: SwingStock[];
}

export interface SwingList {
  /** IST date of the last candle read. */
  session: string;
  /** The 15-minute close the list stands on, epoch ms. */
  asOf: number;
  scannedAt: number;
  /** The session the sector ranking runs to, and the horizon it is ranked on (m1 = 1 month). */
  sectorsAsOf: string;
  rankedOn: string;
  sectors: SwingSector[];
  unread: string[];
}

/** One stock's stay on one day's list, for judging the rule afterwards. */
export interface SwingSeen {
  symbol: string;
  sector: string;
  place: number;
  firstSeenAt: number;
  firstClose: number;
  lastSeenAt: number;
  lastClose: number;
}

/** A trading day as stored: its last list, and every stock that was on it at any time. */
export interface SwingDay {
  day: string;
  list: SwingList;
  seen: SwingSeen[];
}

export interface SwingReply {
  day: SwingDay | null;
  scanning: boolean;
  /** Why there is no fresh list, in words for the page. */
  detail: string | null;
}
