import { mkdir, readdir, readFile, unlink, writeFile } from "node:fs/promises";
import path from "node:path";
import { RUNTIME_DIR } from "@/lib/kite/config";
import type { DeskIndex } from "@/lib/types";
import { requireKotakConfig } from "./config";
import { kotakRequest } from "./http";
import type { KotakSession } from "./session";

/**
 * Kotak's instrument master ("scrip master"): one CSV per segment, regenerated daily, located
 * through GET {baseUrl}/script-details/1.0/masterscrip/file-paths.
 *
 * Encodings that differ from Kite's dump - every one verified against the real 2026-12-21 files
 * (88,797 NSE option rows, 0 mismatches):
 * - Tick size is in PAISE: dTickSize 5 = Rs 0.05, 1 = Rs 0.01. Read raw, every price would round to Rs 5.
 * - Strike is x100 (dStrikePrice 130000 = 1300), and ~16k rows write it in scientific notation
 *   ("2.63e+06"), so it is parsed as a float, never as an integer string.
 * - nse_fo expiry: lExpiryDate is not Unix time; Kotak's documented rule is "add 315511200, then
 *   convert to IST" (it lands on expiry day, 14:00 IST). Without the offset every date is ~10 years
 *   early. The newer readableExpiryDate column ("29-DEC-2026") is used as a cross-check when present.
 * - The header carries stray spaces and a semicolon ("dTickSize ", "dStrikePrice;"), so column
 *   names are trimmed and stripped before use.
 * - Equities: pSymbolName is the NSE symbol the desk uses (M&M, BAJAJ-AUTO); pTrdSymbol carries
 *   the series suffix (RELIANCE-EQ). Only the EQ group is read.
 * - pSymbol is the token; quotes and the websocket address an instrument as "<segment>|<pSymbol>".
 * - iPermittedToTrade is 0 on about half of the live option contracts, so it is ignored.
 */

export const NSE_FO_EXPIRY_OFFSET_S = 315_511_200;
const IST_OFFSET_MS = 5.5 * 3_600_000;

export interface KotakEquity {
  /** pSymbol - the quote/websocket key is `nse_cm|<token>`. */
  token: string;
  /** pTrdSymbol, e.g. RELIANCE-EQ - what the orders API wants. */
  tradingsymbol: string;
  /** Rupees. */
  tickSize: number;
}

export interface KotakContract {
  token: string;
  tradingsymbol: string;
  underlying: string;
  instType: "OPTSTK" | "OPTIDX";
  type: "CE" | "PE";
  strike: number;
  /** ISO date (IST). */
  expiry: string;
  lotSize: number;
  /** Rupees. */
  tickSize: number;
}

export interface KotakMaster {
  /** IST date the files were read on. */
  asOf: string;
  files: string[];
  /** Desk symbol -> equity row. */
  equities: Record<string, KotakEquity>;
  /** Desk symbols with no NSE EQ row. */
  unresolved: string[];
  /** Option contracts whose underlying is a desk symbol or NIFTY/BANKNIFTY. */
  options: KotakContract[];
  stats: {
    foRows: number;
    cmRows: number;
    optionRows: number;
    /** Rows where our expiry conversion disagrees with readableExpiryDate. Must be 0. */
    expiryMismatches: number;
    /** Option rows dropped because a field would not parse. */
    unparsed: number;
  };
}

const INDEX_UNDERLYINGS = new Set(["NIFTY", "BANKNIFTY"]);

function cacheFile(date: string): string {
  return path.resolve(process.cwd(), RUNTIME_DIR, "kotak", `master-${date}.json`);
}

export function istDate(now = Date.now()): string {
  return new Date(now + IST_OFFSET_MS).toISOString().slice(0, 10);
}

/** Today's master: cached per IST date, downloaded otherwise. */
export async function loadKotakMaster(session: KotakSession, opts?: { fresh?: boolean }): Promise<KotakMaster> {
  const today = istDate();
  if (!opts?.fresh) {
    try {
      const cached = JSON.parse(await readFile(cacheFile(today), "utf8")) as KotakMaster;
      if (cached.asOf === today && cached.options.length > 0) return cached;
    } catch {
      // not cached yet
    }
  }

  const paths = await scripMasterPaths(session);
  const foUrl = paths.find((p) => /\/nse_fo(-v1)?\.csv$/i.test(p));
  const cmUrl = paths.find((p) => /\/nse_cm(-v1)?\.csv$/i.test(p));
  if (!foUrl || !cmUrl) throw new Error(`Kotak scrip master: nse_fo/nse_cm missing from ${paths.length} file paths`);

  const [foText, cmText] = await Promise.all([download(foUrl), download(cmUrl)]);
  const master = buildMaster(foText, cmText, await deskSymbols(), today);
  master.files = [foUrl, cmUrl];

  await mkdir(path.dirname(cacheFile(today)), { recursive: true });
  await writeFile(cacheFile(today), JSON.stringify(master));
  await pruneOldMasters(today);
  return master;
}

/** ~13 MB a day: keep only today's file (the VPS disk filled up once already). */
async function pruneOldMasters(today: string): Promise<void> {
  const dir = path.dirname(cacheFile(today));
  for (const name of await readdir(dir).catch(() => [] as string[])) {
    if (/^master-\d{4}-\d{2}-\d{2}\.json$/.test(name) && name !== `master-${today}.json`) {
      await unlink(path.join(dir, name)).catch(() => {});
    }
  }
}

export async function scripMasterPaths(session: KotakSession): Promise<string[]> {
  const reply = await kotakRequest<{ data?: { filesPaths?: string[] } }>({
    url: `${session.baseUrl}/script-details/1.0/masterscrip/file-paths`,
    headers: { Authorization: requireKotakConfig().consumerKey },
  });
  return reply.body?.data?.filesPaths ?? [];
}

async function download(url: string): Promise<string> {
  // Plain GET: the files need no auth. (A HEAD is answered with a 303 to a WAF page.)
  const res = await fetch(url, { signal: AbortSignal.timeout(120_000), cache: "no-store" });
  if (!res.ok) throw new Error(`Kotak scrip master download failed: HTTP ${res.status} ${url}`);
  return res.text();
}

async function deskSymbols(): Promise<string[]> {
  const file = path.join(process.cwd(), "public", "data", "index.json");
  const index = JSON.parse(await readFile(file, "utf8")) as DeskIndex;
  return index.companies.map((c) => c.symbol);
}

/** Pure: the two CSV texts -> the desk's view of them. */
export function buildMaster(foText: string, cmText: string, symbols: string[], asOf: string): KotakMaster {
  const wanted = new Set(symbols);
  const equities: Record<string, KotakEquity> = {};
  let cmRows = 0;
  for (const row of csvRows(cmText)) {
    cmRows += 1;
    if (row.pGroup !== "EQ" || row.pExchSeg !== "nse_cm") continue;
    const name = row.pSymbolName;
    if (!wanted.has(name) || equities[name]) continue;
    equities[name] = { token: row.pSymbol, tradingsymbol: row.pTrdSymbol, tickSize: paiseToRupees(row.dTickSize) };
  }

  const options: KotakContract[] = [];
  let foRows = 0;
  let optionRows = 0;
  let expiryMismatches = 0;
  let unparsed = 0;
  for (const row of csvRows(foText)) {
    foRows += 1;
    const instType = row.pInstType;
    if (instType !== "OPTSTK" && instType !== "OPTIDX") continue;
    optionRows += 1;
    const underlying = row.pSymbolName;
    if (!wanted.has(underlying) && !INDEX_UNDERLYINGS.has(underlying)) continue;

    const type = row.pOptionType;
    const strike = kotakStrike(row.dStrikePrice);
    const expiry = kotakExpiry(row.lExpiryDate);
    const lotSize = Number(row.lLotSize);
    const tickSize = paiseToRupees(row.dTickSize);
    if ((type !== "CE" && type !== "PE") || strike == null || expiry == null || !(lotSize > 0) || !(tickSize > 0)) {
      unparsed += 1;
      continue;
    }
    if (row.readableExpiryDate && readableToIso(row.readableExpiryDate) !== expiry) expiryMismatches += 1;

    options.push({ token: row.pSymbol, tradingsymbol: row.pTrdSymbol, underlying, instType, type, strike, expiry, lotSize, tickSize });
  }

  return {
    asOf,
    files: [],
    equities,
    unresolved: symbols.filter((s) => !equities[s]),
    options,
    stats: { foRows, cmRows, optionRows, expiryMismatches, unparsed },
  };
}

/** lExpiryDate (nse_fo) -> ISO date in IST. Null if unparsable. */
export function kotakExpiry(raw: string | undefined): string | null {
  const value = Number(raw);
  if (!Number.isFinite(value) || value <= 0) return null;
  return new Date((value + NSE_FO_EXPIRY_OFFSET_S) * 1000 + IST_OFFSET_MS).toISOString().slice(0, 10);
}

/** dStrikePrice (x100, sometimes scientific notation) -> rupees. */
export function kotakStrike(raw: string | undefined): number | null {
  const value = Number(raw);
  if (!Number.isFinite(value) || value <= 0) return null;
  return Math.round(value) / 100;
}

/** dTickSize in paise -> rupees (5 -> 0.05). Non-positive (index rows: -1) -> 0. */
export function paiseToRupees(raw: string | undefined): number {
  const value = Number(raw);
  return Number.isFinite(value) && value > 0 ? Math.round(value * 100) / 10_000 : 0;
}

const MONTHS: Record<string, string> = {
  JAN: "01", FEB: "02", MAR: "03", APR: "04", MAY: "05", JUN: "06",
  JUL: "07", AUG: "08", SEP: "09", OCT: "10", NOV: "11", DEC: "12",
};

/** "29-DEC-2026" -> "2026-12-29". */
export function readableToIso(text: string): string | null {
  const m = /^(\d{1,2})-([A-Za-z]{3})-(\d{4})$/.exec(text.trim());
  const month = m ? MONTHS[m[2].toUpperCase()] : undefined;
  return m && month ? `${m[3]}-${month}-${m[1].padStart(2, "0")}` : null;
}

/** RFC 4180-ish CSV -> one object per row, keyed by trimmed header names ("dStrikePrice;" -> "dStrikePrice"). */
export function* csvRows(text: string): Generator<Record<string, string>> {
  let header: string[] | null = null;
  for (const fields of csvRecords(text)) {
    if (!header) {
      header = fields.map((h) => h.trim().replace(/;+$/, ""));
      continue;
    }
    if (fields.length === 1 && fields[0] === "") continue;
    const row: Record<string, string> = {};
    for (let i = 0; i < header.length; i += 1) row[header[i]] = (fields[i] ?? "").trim();
    yield row;
  }
}

function* csvRecords(text: string): Generator<string[]> {
  let field = "";
  let record: string[] = [];
  let quoted = false;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          field += '"';
          i += 1;
        } else quoted = false;
      } else field += ch;
      continue;
    }
    if (ch === '"') quoted = true;
    else if (ch === ",") {
      record.push(field);
      field = "";
    } else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i += 1;
      record.push(field);
      yield record;
      record = [];
      field = "";
    } else field += ch;
  }
  if (field !== "" || record.length > 0) {
    record.push(field);
    yield record;
  }
}
