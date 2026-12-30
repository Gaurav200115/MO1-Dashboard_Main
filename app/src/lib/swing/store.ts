import type { Collection } from "mongodb";
import { getDb } from "@/lib/mongo";
import type { SwingDay, SwingPick } from "./types";

/**
 * One document per trading day in `swing_days`: the day's last list, and every stock that was on it
 * at any time with its first and last price. One per stock's stay in `swing_picks`: how it started
 * and its prices over the 10 sessions after. The month of watching is judged on these.
 */

const COLLECTION = "swing_days";
const PICKS = "swing_picks";

type Stored = Omit<SwingDay, "day"> & { _id: string; storedAt: Date };

async function collection(): Promise<Collection<Stored> | null> {
  const db = await getDb();
  return db ? db.collection<Stored>(COLLECTION) : null;
}

export async function saveDay({ day, list, seen }: SwingDay): Promise<void> {
  await (await collection())?.replaceOne({ _id: day }, { list, seen, storedAt: new Date() }, { upsert: true });
}

/** One day, or the latest stored without one. */
export async function loadDay(day?: string): Promise<SwingDay | null> {
  const found = await (await collection())?.findOne(day ? { _id: day } : {}, { sort: { _id: -1 } });
  return found ? { day: found._id, list: found.list, seen: found.seen } : null;
}

/** Stored days, newest first. */
export async function listDays(limit = 60): Promise<string[]> {
  const rows = await (await collection())?.find({}, { projection: { _id: 1 } }).sort({ _id: -1 }).limit(limit).toArray();
  return (rows ?? []).map((row) => row._id);
}

type StoredPick = Omit<SwingPick, "id"> & { _id: string; storedAt: Date };

export async function savePicks(picks: SwingPick[]): Promise<void> {
  const db = picks.length > 0 ? await getDb() : null;
  await db?.collection<StoredPick>(PICKS).bulkWrite(
    picks.map(({ id, ...pick }) => ({
      replaceOne: { filter: { _id: id }, replacement: { ...pick, storedAt: new Date() }, upsert: true },
    })),
    { ordered: false }
  );
}

/** Every record, newest start first. */
export async function loadPicks(): Promise<SwingPick[]> {
  const db = await getDb();
  const rows = await db?.collection<StoredPick>(PICKS).find({}, { projection: { storedAt: 0 } }).sort({ startedAt: -1 }).toArray();
  return (rows ?? []).map(({ _id, ...pick }) => ({ ...pick, id: _id }) as SwingPick);
}
