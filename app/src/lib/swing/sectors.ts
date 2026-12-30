import { computeRotation, type RotationView } from "@/lib/sector/rotation";
import type { SectorSeries } from "@/lib/sector/types";
import { isTradingDay } from "@/lib/strategy/expiryRoll";
import { SWING_RULE, type SwingSector } from "./types";

/**
 * Which sectors the Swing list reads (2026-12-30). Pure.
 *
 * Chosen once a week, on the last close before the week: the ranking is on a 1-month return, but
 * sectors near 5th place and near a quadrant line swapped every day or two when it was read daily.
 * Whether a chosen sector is weakening ("No trade") is checked on every close.
 */

export type ChosenSector = Pick<SwingSector, "place" | "sector" | "returnPct" | "weekPct" | "noTrade" | "improving">;

export interface SectorChoice {
  /** The close the sectors were chosen on. */
  chosenOn: string;
  /** The last close they were checked for weakness on. */
  checkedOn: string;
  rankedOn: RotationView["rankedOn"];
  sectors: ChosenSector[];
}

/** Lower than a week ago. An unknown return is not a weak one. */
export function isWeak(weekPct: number | null | undefined): boolean {
  return weekPct != null && weekPct < 0;
}

function shift(day: string, days: number): string {
  return new Date(Date.parse(`${day}T00:00:00Z`) + days * 86_400_000).toISOString().slice(0, 10);
}

/**
 * The Monday of the week the list is for. Once the chain has the list's own day (that night, the
 * weekend), the list is for the next trading day.
 */
function weekOf(day: string, chainTo: string): string {
  let on = day;
  if (chainTo >= day) {
    on = shift(chainTo, 1);
    while (!isTradingDay(on)) on = shift(on, 1);
  }
  return shift(on, -((new Date(`${on}T00:00:00Z`).getUTCDay() + 6) % 7));
}

/** The sectors for a list of `day`, or null when the chain has no session before that week. */
export function chooseSectors(series: SectorSeries, day: string): SectorChoice | null {
  const { dates } = series;
  if (dates.length === 0) return null;
  const checkedOn = dates[dates.length - 1];
  const monday = weekOf(day, checkedOn);
  const chosenOn = dates.filter((d) => d < monday).pop();
  if (!chosenOn) return null;

  const rotation = computeRotation({
    ...series,
    dates: dates.filter((d) => d <= chosenOn),
    sectors: Object.fromEntries(Object.entries(series.sectors).map(([name, bars]) => [name, bars.filter((b) => b.date <= chosenOn)])),
  });
  if (!rotation || rotation.rows.length === 0) return null;

  const weekPct = new Map(computeRotation(series)?.rows.map((row) => [row.sector, row.ret.w1]));
  const ranked = [...rotation.rows].sort((a, b) => a.rank - b.rank);
  const top = ranked.filter((row) => row.rank <= SWING_RULE.topSectors);
  const improving = ranked.filter((row) => row.rank > SWING_RULE.topSectors && row.quadrant === "improving");
  const sectors = [...top, ...improving.slice(0, SWING_RULE.topImproving)].map((row): ChosenSector => {
    const week = weekPct.get(row.sector) ?? null;
    return {
      place: row.rank,
      sector: row.sector,
      returnPct: row.ret[rotation.rankedOn],
      weekPct: week,
      noTrade: isWeak(week),
      improving: row.quadrant === "improving",
    };
  });
  return { chosenOn, checkedOn, rankedOn: rotation.rankedOn, sectors };
}
