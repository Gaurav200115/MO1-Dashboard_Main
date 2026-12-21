import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { loadOptionUniverse, type OptionContract } from "@/lib/eod/chain";
import { kiteClient } from "@/lib/kite/client";
import { RUNTIME_DIR } from "@/lib/kite/config";
import { readSession } from "@/lib/kite/session";
import { missingKotakKeys, requireKotakConfig } from "./config";
import { loadKotakMaster, type KotakContract, type KotakMaster } from "./instruments";
import { fetchKotakQuotes, type KotakQuote } from "./quotes";
import { fetchClientIp, loginKotak, readKotakSession, type KotakSession } from "./session";

/**
 * Stage 0 of the Kite -> Kotak move: prove Kotak's login, instrument master and quotes, and
 * measure them against Kite's for the same instruments at the same moment. Read-only - no
 * order, no change to the desk. Run by scripts/kotak-stage0.mjs.
 *
 * After the close both brokers should agree exactly (LTP = close, OI final). During market hours
 * small differences are expected - the two replies are a few hundred ms apart.
 */

const IST_OFFSET_MS = 5.5 * 3_600_000;
const KITE_QUOTE_BATCH = 400;
const EXAMPLES = 8;

export interface FieldStats {
  field: string;
  /** Instruments where both brokers sent a value. */
  both: number;
  /** ...and they agree (prices within half a paisa, counts exactly). */
  equal: number;
  kiteOnly: number;
  kotakOnly: number;
  medianAbsPct: number | null;
  p95AbsPct: number | null;
  worst: { key: string; kite: number; kotak: number; pct: number }[];
}

export interface Stage0Report {
  ranAt: string;
  marketOpen: boolean;
  login: {
    ok: boolean;
    reused: boolean;
    error?: string;
    dataCenter?: string | null;
    apiHost?: string;
    clientIp?: string | null;
    clockSkewMs?: number | null;
    expiresAtIst?: string;
  };
  master?: {
    asOf: string;
    stats: KotakMaster["stats"];
    equitiesMapped: number;
    unresolved: string[];
    optionContracts: number;
    underlyings: number;
    error?: string;
  };
  contracts?: {
    compared: number;
    kotakMissing: number;
    kiteMissing: number;
    symbolDiffers: number;
    lotDiffers: number;
    tickDiffers: number;
    examples: string[];
    error?: string;
  };
  quotes?: {
    instruments: number;
    kotakCalls: number;
    kotakFailures: { count: number; kind: string; message: string }[];
    kotakMissing: number;
    kotakMs: number;
    kiteMs: number;
    fields: FieldStats[];
    error?: string;
  };
  summary: string[];
}

interface Pair {
  /** Display key, e.g. RELIANCE or RELIANCE26DEC1300CE. */
  name: string;
  kiteKey: string;
  kotakKey: string;
  kind: "equity" | "option";
}

export async function runStage0(opts: { kite: boolean; quotes: boolean }): Promise<Stage0Report> {
  const now = Date.now();
  const report: Stage0Report = {
    ranAt: istStamp(now),
    marketOpen: isMarketOpen(now),
    login: { ok: false, reused: false },
    summary: [],
  };
  const say = (line: string) => report.summary.push(line);

  const missing = missingKotakKeys();
  if (missing.length > 0) {
    report.login.error = `missing in .env.local: ${missing.join(", ")}`;
    say(`LOGIN   FAIL - ${report.login.error}`);
    return report;
  }

  // ---- 1. Login (or reuse today's session) ----
  let session: KotakSession;
  try {
    const existing = await readKotakSession();
    if (existing) {
      session = existing;
      report.login = {
        ok: true,
        reused: true,
        dataCenter: session.dataCenter,
        apiHost: hostOf(session.baseUrl),
        clientIp: await fetchClientIp(requireKotakConfig(), session).catch(() => null),
        clockSkewMs: null,
        expiresAtIst: istStamp(session.expiresAt),
      };
    } else {
      const result = await loginKotak({ notify: true });
      session = result.session;
      report.login = {
        ok: true,
        reused: false,
        dataCenter: session.dataCenter,
        apiHost: hostOf(session.baseUrl),
        clientIp: result.clientIp,
        clockSkewMs: result.clockSkewMs,
        expiresAtIst: istStamp(session.expiresAt),
      };
    }
    const l = report.login;
    say(
      `LOGIN   OK${l.reused ? " (reused today's session)" : ""} - host ${l.apiHost}, data centre ${l.dataCenter ?? "?"}, ` +
        `IP seen by Kotak ${l.clientIp ?? "?"}, session until ${l.expiresAtIst} IST` +
        (l.clockSkewMs != null ? `, clock skew ${(l.clockSkewMs / 1000).toFixed(1)} s` : "")
    );
    if (l.clockSkewMs != null && Math.abs(l.clockSkewMs) > 10_000) {
      say("        WARNING clock skew over 10 s - TOTP logins will start failing; sync the VPS clock (timedatectl).");
    }
  } catch (err) {
    report.login.error = messageOf(err);
    say(`LOGIN   FAIL - ${report.login.error}`);
    return report;
  }

  // ---- 2. Instrument master ----
  let master: KotakMaster;
  try {
    master = await loadKotakMaster(session);
    const underlyings = new Set(master.options.map((o) => o.underlying)).size;
    report.master = {
      asOf: master.asOf,
      stats: master.stats,
      equitiesMapped: Object.keys(master.equities).length,
      unresolved: master.unresolved,
      optionContracts: master.options.length,
      underlyings,
    };
    say(
      `MASTER  ${Object.keys(master.equities).length} desk stocks mapped` +
        (master.unresolved.length ? `, NOT found: ${master.unresolved.join(", ")}` : ", none missing") +
        `; ${master.options.length} option contracts on ${underlyings} underlyings` +
        `; expiry check ${master.stats.expiryMismatches === 0 ? "OK" : `${master.stats.expiryMismatches} MISMATCHES`}` +
        `; unparsed rows ${master.stats.unparsed}`
    );
  } catch (err) {
    say(`MASTER  FAIL - ${messageOf(err)}`);
    return report;
  }

  // ---- 3. Kite side ----
  const kite = opts.kite ? await readSession() : null;
  if (opts.kite && !kite) say("KITE    no Kite session on this machine - contract and quote comparison skipped.");
  let kiteUniverse: Map<string, OptionContract[]> | null = null;
  if (kite) {
    try {
      kiteUniverse = await loadOptionUniverse(kite.accessToken);
      report.contracts = compareContracts(master.options, kiteUniverse);
      const c = report.contracts;
      say(
        `CONTRACTS ${c.compared} compared: missing on Kotak ${c.kotakMissing}, missing on Kite ${c.kiteMissing}, ` +
          `symbol differs ${c.symbolDiffers}, lot differs ${c.lotDiffers}, tick differs ${c.tickDiffers}`
      );
      for (const example of c.examples) say(`        e.g. ${example}`);
    } catch (err) {
      report.contracts = { compared: 0, kotakMissing: 0, kiteMissing: 0, symbolDiffers: 0, lotDiffers: 0, tickDiffers: 0, examples: [], error: messageOf(err) };
      say(`CONTRACTS FAIL - ${messageOf(err)}`);
    }
  }

  // ---- 4. Quotes, side by side ----
  if (opts.quotes) {
    try {
      const pairs = await quotePairs(session, master, kiteUniverse);
      if (kite) {
        report.quotes = await compareQuotes(session, kite.accessToken, pairs);
      } else {
        // Kotak alone still proves the quote path.
        const t0 = Date.now();
        const result = await fetchKotakQuotes(session, pairs.map((p) => p.kotakKey));
        report.quotes = {
          instruments: pairs.length,
          kotakCalls: result.calls,
          kotakFailures: groupFailures(result.failures),
          kotakMissing: pairs.filter((p) => !result.quotes.has(p.kotakKey)).length,
          kotakMs: Date.now() - t0,
          kiteMs: 0,
          fields: [],
        };
      }
      const q = report.quotes;
      say(
        `QUOTES  ${q.instruments} instruments, Kotak ${q.kotakCalls} calls in ${(q.kotakMs / 1000).toFixed(1)} s` +
          (q.kiteMs ? ` (Kite ${(q.kiteMs / 1000).toFixed(1)} s)` : "") +
          `, no Kotak quote for ${q.kotakMissing}` +
          (q.kotakFailures.length ? `, failed batches: ${q.kotakFailures.map((f) => `${f.count}x ${f.kind} "${f.message}"`).join("; ")}` : "")
      );
      for (const f of q.fields) {
        say(
          `        ${f.field.padEnd(9)} both ${f.both}, equal ${f.equal}` +
            (f.both ? ` (${((f.equal / f.both) * 100).toFixed(1)}%)` : "") +
            `, only Kite ${f.kiteOnly}, only Kotak ${f.kotakOnly}` +
            (f.medianAbsPct != null ? `, median diff ${f.medianAbsPct.toFixed(3)}%, p95 ${f.p95AbsPct!.toFixed(3)}%` : "")
        );
        for (const w of f.worst.slice(0, 3)) {
          say(`            worst ${w.key}: Kite ${w.kite} vs Kotak ${w.kotak} (${w.pct.toFixed(2)}%)`);
        }
      }
      if (report.marketOpen) say("        (market open: the two replies are a moment apart, so small price differences are normal)");
    } catch (err) {
      say(`QUOTES  FAIL - ${messageOf(err)}`);
    }
  }

  return report;
}

export async function saveStage0(report: Stage0Report): Promise<string> {
  const file = path.resolve(
    process.cwd(),
    RUNTIME_DIR,
    "kotak",
    `stage0-${report.ranAt.replace(" ", "-").replace(":", "")}.json`
  );
  await mkdir(path.dirname(file), { recursive: true });
  await writeFile(file, JSON.stringify(report, null, 2));
  return file;
}

// ---------------------------------------------------------------------------

function contractKey(underlying: string, expiry: string, strike: number, type: string): string {
  return `${underlying}|${expiry}|${strike}|${type}`;
}

export function compareContracts(kotak: KotakContract[], kiteUniverse: Map<string, OptionContract[]>) {
  const underlyings = new Set(kotak.map((c) => c.underlying));
  const kiteByKey = new Map<string, OptionContract>();
  for (const [underlying, contracts] of kiteUniverse) {
    if (!underlyings.has(underlying)) continue;
    for (const c of contracts) kiteByKey.set(contractKey(underlying, c.expiry, c.strike, c.type), c);
  }

  let compared = 0;
  let kotakMissing = 0;
  let symbolDiffers = 0;
  let lotDiffers = 0;
  let tickDiffers = 0;
  const examples: string[] = [];
  const seen = new Set<string>();
  for (const k of kotak) {
    const key = contractKey(k.underlying, k.expiry, k.strike, k.type);
    seen.add(key);
    const z = kiteByKey.get(key);
    if (!z) continue;
    compared += 1;
    if (z.tradingsymbol !== k.tradingsymbol) {
      symbolDiffers += 1;
      if (examples.length < EXAMPLES) examples.push(`symbol: Kite ${z.tradingsymbol} vs Kotak ${k.tradingsymbol}`);
    }
    if (z.lotSize !== k.lotSize) {
      lotDiffers += 1;
      if (examples.length < EXAMPLES) examples.push(`lot ${k.tradingsymbol}: Kite ${z.lotSize} vs Kotak ${k.lotSize}`);
    }
    if (Math.abs(z.tickSize - k.tickSize) > 1e-9) {
      tickDiffers += 1;
      if (examples.length < EXAMPLES) examples.push(`tick ${k.tradingsymbol}: Kite ${z.tickSize} vs Kotak ${k.tickSize}`);
    }
  }
  for (const key of kiteByKey.keys()) {
    if (!seen.has(key)) {
      kotakMissing += 1;
      if (examples.length < EXAMPLES) examples.push(`only on Kite: ${kiteByKey.get(key)!.tradingsymbol}`);
    }
  }
  const kiteMissing = kotak.length - compared;
  return { compared, kotakMissing, kiteMissing, symbolDiffers, lotDiffers, tickDiffers, examples };
}

/**
 * What to price: every desk stock, plus for each F&O stock the 5 strikes nearest the money on the
 * nearest expiry (calls and puts), plus NIFTY's nearest weekly ATM +/-5. About 2,100 instruments.
 */
async function quotePairs(
  session: KotakSession,
  master: KotakMaster,
  kiteUniverse: Map<string, OptionContract[]> | null
): Promise<Pair[]> {
  // Kite's own tradingsymbol for each contract, so a symbol-format difference shows up as a
  // contract difference (step 3), not as a missing quote here.
  const kiteSymbol = new Map<string, string>();
  for (const [underlying, contracts] of kiteUniverse ?? []) {
    for (const c of contracts) kiteSymbol.set(contractKey(underlying, c.expiry, c.strike, c.type), c.tradingsymbol);
  }
  const pairs: Pair[] = [];
  for (const [symbol, eq] of Object.entries(master.equities)) {
    pairs.push({ name: symbol, kiteKey: `NSE:${symbol}`, kotakKey: `nse_cm|${eq.token}`, kind: "equity" });
  }
  // Spot from Kotak itself, to pick the strikes.
  const spots = await fetchKotakQuotes(session, pairs.map((p) => p.kotakKey));
  const today = new Date(Date.now() + IST_OFFSET_MS).toISOString().slice(0, 10);

  const byUnderlying = new Map<string, KotakContract[]>();
  for (const c of master.options) {
    if (c.expiry < today) continue;
    const list = byUnderlying.get(c.underlying);
    if (list) list.push(c);
    else byUnderlying.set(c.underlying, [c]);
  }

  for (const [underlying, contracts] of byUnderlying) {
    let spot: number | null = null;
    if (underlying === "BANKNIFTY") continue;
    if (underlying === "NIFTY") {
      const nifty = await fetchKotakQuotes(session, ["nse_cm|Nifty 50"]);
      // Index replies key on the index name; take the one row whatever it is called.
      spot = [...nifty.quotes.values()][0]?.ltp ?? null;
    } else {
      const eq = master.equities[underlying];
      spot = eq ? spots.quotes.get(`nse_cm|${eq.token}`)?.ltp ?? null : null;
    }
    if (!spot) continue;
    const expiry = contracts.reduce((min, c) => (c.expiry < min ? c.expiry : min), "9999-12-31");
    const series = contracts.filter((c) => c.expiry === expiry);
    const strikes = [...new Set(series.map((c) => c.strike))].sort(
      (a, b) => Math.abs(a - spot!) - Math.abs(b - spot!)
    );
    const pick = new Set(strikes.slice(0, underlying === "NIFTY" ? 11 : 5));
    for (const c of series) {
      if (!pick.has(c.strike)) continue;
      const kiteTs = kiteSymbol.get(contractKey(c.underlying, c.expiry, c.strike, c.type)) ?? c.tradingsymbol;
      pairs.push({ name: c.tradingsymbol, kiteKey: `NFO:${kiteTs}`, kotakKey: `nse_fo|${c.token}`, kind: "option" });
    }
  }
  return pairs;
}

interface KiteRawQuote {
  last_price?: number;
  volume?: number;
  oi?: number;
  ohlc?: { close?: number };
  depth?: { buy?: { price: number }[]; sell?: { price: number }[] };
}

async function compareQuotes(session: KotakSession, kiteToken: string, pairs: Pair[]): Promise<NonNullable<Stage0Report["quotes"]>> {
  const kc = kiteClient(kiteToken);
  const kiteQuotes = new Map<string, KiteRawQuote>();
  const kotakQuotes = new Map<string, KotakQuote>();
  const failures: { keys: string[]; kind: string; message: string }[] = [];
  let kotakCalls = 0;
  let kotakMs = 0;
  let kiteMs = 0;

  // Chunk by Kite's batch so each Kite call and its Kotak calls run at the same moment.
  for (let start = 0; start < pairs.length; start += KITE_QUOTE_BATCH) {
    const chunk = pairs.slice(start, start + KITE_QUOTE_BATCH);
    const kiteStart = Date.now();
    const kitePromise = kc.getQuote(chunk.map((p) => p.kiteKey)).then((r) => {
      kiteMs += Date.now() - kiteStart;
      return r as Record<string, KiteRawQuote>;
    });
    const kotakStart = Date.now();
    const kotakPromise = fetchKotakQuotes(session, chunk.map((p) => p.kotakKey)).then((r) => {
      kotakMs += Date.now() - kotakStart;
      return r;
    });
    const [kiteReply, kotakReply] = await Promise.all([kitePromise, kotakPromise]);
    for (const [key, value] of Object.entries(kiteReply)) kiteQuotes.set(key, value);
    for (const [key, value] of kotakReply.quotes) kotakQuotes.set(key, value);
    failures.push(...kotakReply.failures);
    kotakCalls += kotakReply.calls;
    if (start + KITE_QUOTE_BATCH < pairs.length) await sleep(1_100); // Kite: 1 quote call per second
  }

  const field = (
    name: string,
    kiteOf: (q: KiteRawQuote) => number | null,
    kotakOf: (q: KotakQuote) => number | null,
    exact: boolean,
    only?: Pair["kind"]
  ): FieldStats => {
    const diffs: { key: string; kite: number; kotak: number; pct: number }[] = [];
    let both = 0;
    let equal = 0;
    let kiteOnly = 0;
    let kotakOnly = 0;
    for (const p of pairs) {
      if (only && p.kind !== only) continue;
      const zq = kiteQuotes.get(p.kiteKey);
      const kq = kotakQuotes.get(p.kotakKey);
      const a = zq ? kiteOf(zq) : null;
      const b = kq ? kotakOf(kq) : null;
      if (a == null && b == null) continue;
      if (a == null) { kotakOnly += 1; continue; }
      if (b == null) { kiteOnly += 1; continue; }
      both += 1;
      const same = exact ? a === b : Math.abs(a - b) < 0.005;
      if (same) equal += 1;
      const pct = a === 0 ? (b === 0 ? 0 : 100) : (Math.abs(a - b) / Math.abs(a)) * 100;
      diffs.push({ key: p.name, kite: a, kotak: b, pct });
    }
    const sorted = diffs.map((d) => d.pct).sort((x, y) => x - y);
    const at = (q: number) => (sorted.length ? sorted[Math.min(sorted.length - 1, Math.floor(q * sorted.length))] : null);
    return {
      field: name,
      both,
      equal,
      kiteOnly,
      kotakOnly,
      medianAbsPct: at(0.5),
      p95AbsPct: at(0.95),
      worst: diffs.sort((x, y) => y.pct - x.pct).slice(0, EXAMPLES),
    };
  };

  const pos = (v: number | undefined) => (typeof v === "number" && v > 0 ? v : null);
  const n = (v: number | undefined) => (typeof v === "number" ? v : null);

  return {
    instruments: pairs.length,
    kotakCalls,
    kotakFailures: groupFailures(failures),
    kotakMissing: pairs.filter((p) => !kotakQuotes.has(p.kotakKey)).length,
    kotakMs,
    kiteMs,
    fields: [
      field("ltp", (q) => pos(q.last_price), (q) => (q.ltp && q.ltp > 0 ? q.ltp : null), false),
      field("prevClose", (q) => pos(q.ohlc?.close), (q) => (q.prevClose && q.prevClose > 0 ? q.prevClose : null), false),
      field("volume", (q) => n(q.volume), (q) => q.volume, true),
      field("bid", (q) => pos(q.depth?.buy?.[0]?.price), (q) => q.bid, false),
      field("ask", (q) => pos(q.depth?.sell?.[0]?.price), (q) => q.ask, false),
      field("oi", (q) => n(q.oi), (q) => q.oi, true, "option"),
    ],
  };
}

function groupFailures(failures: { keys: string[]; kind: string; message: string }[]) {
  const byMessage = new Map<string, { count: number; kind: string; message: string }>();
  for (const f of failures) {
    const key = `${f.kind}|${f.message}`;
    const entry = byMessage.get(key);
    if (entry) entry.count += 1;
    else byMessage.set(key, { count: 1, kind: f.kind, message: f.message });
  }
  return [...byMessage.values()];
}

export function isMarketOpen(now = Date.now()): boolean {
  const ist = new Date(now + IST_OFFSET_MS);
  const day = ist.getUTCDay();
  if (day === 0 || day === 6) return false;
  const minute = ist.getUTCHours() * 60 + ist.getUTCMinutes();
  return minute >= 9 * 60 && minute < 15 * 60 + 50;
}

function istStamp(ms: number): string {
  return new Date(ms + IST_OFFSET_MS).toISOString().slice(0, 16).replace("T", " ");
}

function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

function messageOf(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}
