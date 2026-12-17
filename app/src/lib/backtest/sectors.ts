import { getDb, isConfigured } from "@/lib/mongo";

/**
 * The sector chain rebuilt from the VPS archive — backtest only (2026-12-16).
 *
 * Written by backtest/sectors.py (run.py sectors, or any -SEC run when the archive has a newer day)
 * into `sector_index_vps`, with a summary in `backtest_meta` under "sector-vps". It is the desk's own
 * method on NSE's bhavcopy instead of Kite's candles, and it is what the -SEC1 / -SEC2 / -SEC6
 * filters read. The live chain (`sector_index_daily`) is a different collection and is not touched.
 */

export { isConfigured };

const COLLECTION = "sector_index_vps";
const META = "backtest_meta";
const META_ID = "sector-vps";
const BENCHMARK = "Nifty 200";
/** Weeks the quadrant map goes back. */
const MAP_WEEKS = 60;

export type Quadrant = "leading" | "improving" | "weakening" | "lagging";

export interface VpsSectorRow {
  sector: string;
  level: number;
  changePct: number;
  priced: number;
  members: number;
  advances: number;
  declines: number;
  above50: number | null;
  above200: number | null;
  turnover: number | null;
  rsRatio: number | null;
  rsMomentum: number | null;
  quadrant: Quadrant | null;
  distance: number | null;
  sessionsInQuadrant: number | null;
}

export interface VpsCheckRow {
  sector: string;
  days: number;
  corr: number | null;
  meanGapPct: number | null;
  quadrantDays: number;
  quadrantSame: number;
  quadrantSamePct: number | null;
}

export interface VpsSectorMeta {
  builtAt: string;
  from: string;
  to: string;
  sessions: number;
  quadrantsFrom: string | null;
  sectors: string[];
  universe: number;
  members: number;
  noIndex: string[];
  droppedOutliers: number;
  source: string;
  method: string;
  check: {
    from: string | null;
    to: string | null;
    days: number;
    corr: number | null;
    quadrantDays: number;
    quadrantSamePct: number | null;
    bySector: VpsCheckRow[];
  } | null;
}

export interface VpsSectorView {
  meta: VpsSectorMeta | null;
  /** Every session in the chain, oldest first. */
  dates: string[];
  /** The session shown in the table. */
  date: string | null;
  rows: VpsSectorRow[];
  /** The last session of each week, oldest first, and each sector's quadrant on it. */
  map: { dates: string[]; sectors: Record<string, (Quadrant | null)[]> };
}

/** The Monday of the date's week — the key that groups sessions into weeks. */
function isoWeek(date: string): string {
  const d = new Date(`${date}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
  return d.toISOString().slice(0, 10);
}

/**
 * The dates a sector run can cover (2026-12-17). The sector data is the last year only, and a filter
 * reads the quadrant at the close before the session, so the first session that can trade is the
 * one after `quadrantsFrom`. `from` is the calendar day after it - the worker skips a holiday itself.
 * `to` is the sector data's last close; the session after it still reads that close.
 */
export interface SectorWindow {
  quadrantsFrom: string;
  from: string;
  to: string;
  dataFrom: string;
}

export async function readSectorWindow(): Promise<SectorWindow | null> {
  const db = await getDb();
  if (!db) return null;
  const meta = (await db
    .collection(META)
    .findOne({ _id: META_ID as never }, { projection: { quadrantsFrom: 1, from: 1, to: 1 } })) as unknown as
    | { quadrantsFrom?: string | null; from?: string; to?: string }
    | null;
  if (!meta?.quadrantsFrom || !meta.to || !meta.from) return null;
  const next = new Date(`${meta.quadrantsFrom}T00:00:00Z`);
  next.setUTCDate(next.getUTCDate() + 1);
  return {
    quadrantsFrom: String(meta.quadrantsFrom),
    from: next.toISOString().slice(0, 10),
    to: String(meta.to),
    dataFrom: String(meta.from),
  };
}

export async function readVpsSectors(date?: string | null): Promise<VpsSectorView> {
  const db = await getDb();
  const empty: VpsSectorView = { meta: null, dates: [], date: null, rows: [], map: { dates: [], sectors: {} } };
  if (!db) return empty;

  const metaDoc = await db.collection(META).findOne({ _id: META_ID as never });
  if (!metaDoc) return empty;
  const { _id, builtAt, ...rest } = metaDoc as unknown as Omit<VpsSectorMeta, "builtAt"> & {
    _id: string;
    builtAt: Date | string;
  };
  void _id;
  const meta: VpsSectorMeta = {
    ...rest,
    builtAt: builtAt instanceof Date ? builtAt.toISOString() : String(builtAt),
  };

  const col = db.collection(COLLECTION);
  const thin = (await col
    .find({}, { projection: { _id: 0, date: 1, sector: 1, quadrant: 1 } })
    .sort({ date: 1 })
    .toArray()) as unknown as { date: string; sector: string; quadrant: Quadrant | null }[];

  const dates = [...new Set(thin.filter((r) => r.sector === BENCHMARK).map((r) => r.date))].sort();
  const shown = date && dates.includes(date) ? date : (dates[dates.length - 1] ?? null);

  const rows = shown
    ? ((await col
        .find({ date: shown }, { projection: { _id: 0, date: 0, storedAt: 0 } })
        .toArray()) as unknown as VpsSectorRow[])
    : [];
  rows.sort((a, b) =>
    a.sector === BENCHMARK ? -1 : b.sector === BENCHMARK ? 1 : (b.rsRatio ?? -1e9) - (a.rsRatio ?? -1e9)
  );

  // The last session of each week, for the last MAP_WEEKS weeks.
  const weekEnds: string[] = [];
  for (let i = 0; i < dates.length; i += 1) {
    const next = dates[i + 1];
    if (!next || isoWeek(next) !== isoWeek(dates[i])) weekEnds.push(dates[i]);
  }
  const mapDates = weekEnds.slice(-MAP_WEEKS);
  const wanted = new Set(mapDates);
  const sectors: Record<string, (Quadrant | null)[]> = {};
  const at = new Map<string, Quadrant | null>();
  for (const r of thin) {
    if (r.sector === BENCHMARK || !wanted.has(r.date)) continue;
    at.set(`${r.date}|${r.sector}`, r.quadrant);
    sectors[r.sector] ??= [];
  }
  for (const name of Object.keys(sectors)) {
    sectors[name] = mapDates.map((d) => at.get(`${d}|${name}`) ?? null);
  }

  return { meta, dates, date: shown, rows, map: { dates: mapDates, sectors } };
}
