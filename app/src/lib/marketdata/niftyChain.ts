import { rows } from "./db";
import type { NiftyChainContract, NiftyChainDate, NiftyChainDay } from "./types";

/**
 * Reads behind History analysis -> NIFTY option chain (2026-12-18): a whole day of one NIFTY expiry's
 * minute bars in one answer, so the time slider replays it in the browser without asking again.
 * About 42 contracts x 375 minutes at ATM+-10 - a few hundred kilobytes.
 */

const MINUTES = 375; // 09:15 .. 15:29

/** Days with NIFTY minute options (weekly, the contract downloaded every day), oldest first. */
export async function niftyChainDates(): Promise<NiftyChainDate[]> {
  return rows<NiftyChainDate>(
    `SELECT to_char(d, 'YYYY-MM-DD') AS d, count(*) FILTER (WHERE rows > 0) > 22 AS wide
       FROM done
      WHERE dataset = 'index_options_1min' AND symbol = 'NIFTY' AND series LIKE 'WEEK1:%'
      GROUP BY d
     HAVING count(*) FILTER (WHERE rows > 0) > 0
      ORDER BY d`
  );
}

export async function niftyChainDay(date: string, expiry: string | null): Promise<NiftyChainDay> {
  const open = `${date}T09:15:00+05:30`;
  const close = `${date}T15:30:00+05:30`;

  const expiries = (
    await rows<{ e: string }>(
      `SELECT DISTINCT to_char(expiry_date, 'YYYY-MM-DD') AS e FROM option_1min
        WHERE symbol = 'NIFTY' AND ts >= $1 AND ts < $2 ORDER BY 1`,
      [open, close]
    )
  ).map((r) => r.e);
  const chosen = expiry && expiries.includes(expiry) ? expiry : (expiries[0] ?? null);

  const [prev] = await rows<{ d: string | null }>(
    `SELECT to_char(max(d), 'YYYY-MM-DD') AS d FROM trading_calendar WHERE trading_day AND d < $1`,
    [date]
  );
  const prevDate = prev?.d ?? null;

  const spotRows = await rows<{ m: number; c: number }>(
    `SELECT ((extract(epoch FROM ts) - extract(epoch FROM $1::timestamptz)) / 60)::int AS m,
            close_paise / 100.0 AS c
       FROM spot_1min WHERE symbol = 'NIFTY' AND ts >= $1 AND ts < $2`,
    [open, close]
  );
  const spot: (number | null)[] = new Array(MINUTES).fill(null);
  for (const r of spotRows) if (r.m >= 0 && r.m < MINUTES) spot[r.m] = r.c;

  if (!chosen) return { date, expiry: "", expiries, prevDate, lotSize: null, spot, contracts: [] };

  const bars = await rows<{
    m: number;
    k: number;
    t: "CE" | "PE";
    c: number | null;
    v: number | null;
    oi: number | null;
    iv: number | null;
  }>(
    `SELECT ((extract(epoch FROM ts) - extract(epoch FROM $1::timestamptz)) / 60)::int AS m,
            strike_paise / 100.0 AS k, option_type AS t, close_paise / 100.0 AS c, volume AS v, oi, iv
       FROM option_1min
      WHERE symbol = 'NIFTY' AND expiry_date = $3 AND ts >= $1 AND ts < $2
      ORDER BY strike_paise, option_type, ts`,
    [open, close, chosen]
  );

  const prevBhav = prevDate
    ? await rows<{ k: number; t: "CE" | "PE"; c: number | null; oi: number | null }>(
        `SELECT strike_paise / 100.0 AS k, option_type AS t, close_paise / 100.0 AS c, open_interest AS oi
           FROM fo_bhavcopy
          WHERE symbol = 'NIFTY' AND instrument = 'OPTIDX' AND expiry_date = $2 AND trade_date = $1`,
        [prevDate, chosen]
      )
    : [];
  const prevOf = new Map(prevBhav.map((r) => [`${r.k}|${r.t}`, r]));

  const [lot] = await rows<{ lot: number | null }>(
    `SELECT max(lot_size) AS lot FROM fo_bhavcopy
      WHERE symbol = 'NIFTY' AND instrument = 'OPTIDX' AND trade_date = $1 AND expiry_date = $2`,
    [date, chosen]
  );

  const byKey = new Map<string, NiftyChainContract>();
  for (const b of bars) {
    if (b.m < 0 || b.m >= MINUTES || b.c == null) continue;
    const key = `${b.k}|${b.t}`;
    let c = byKey.get(key);
    if (!c) {
      const p = prevOf.get(key);
      c = { strike: b.k, type: b.t, prevClose: p?.c ?? null, prevOi: p?.oi ?? null, m: [], close: [], vol: [], oi: [], dhanIv: [] };
      byKey.set(key, c);
    }
    c.m.push(b.m);
    c.close.push(b.c);
    c.vol.push(b.v ?? 0);
    c.oi.push(b.oi);
    c.dhanIv.push(b.iv);
  }

  return {
    date,
    expiry: chosen,
    expiries,
    prevDate,
    lotSize: lot?.lot ?? null,
    spot,
    contracts: [...byKey.values()],
  };
}
