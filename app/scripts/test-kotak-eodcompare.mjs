// Kotak move, P2: the nightly scan on Kotak vs Kite's, compared (lib/kotak/eodCompare.ts).
//
//   node scripts/test-kotak-eodcompare.mjs
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

const runtime = mkdtempSync(path.join(os.tmpdir(), "kotak-eodcompare-"));
process.env.KITE_RUNTIME_DIR = runtime;
const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const { compareEodReports, saveEodDryRun } = await jiti.import(path.join(src, "lib/kotak/eodCompare.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got);
  const w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got:  ${g}\n      want: ${w}`);
}

const level = (kind, pivot, strike) => ({ pivot, pivotValue: strike, kind, strike, callOi: 0, putOi: 0, ratio: null, gapPct: 0, precious: false, reachPct: 1 });
const stock = (symbol, o = {}) => ({
  symbol, name: symbol, sector: "X",
  session: { date: "2026-12-22", high: 110, low: 90, close: 100, ...(o.session ?? {}) },
  pivots: { p: 100, r1: 105, r2: 110, r3: 115, s1: 95, s2: 90, s3: 85 },
  expiry: o.expiry ?? "2026-12-29", atmStrike: o.atm ?? 100,
  levels: o.levels ?? [],
  chain: o.chain ?? [{ strike: 95, callOi: 1000, putOi: 5000 }, { strike: 100, callOi: 3000, putOi: 3000 }, { strike: 105, callOi: 6000, putOi: 900 }],
  adr: o.adr === undefined ? { pct: 2.0, period: 14, from: "2026-12-03", to: "2026-12-22" } : o.adr,
});
const report = (stocks, o = {}) => ({
  basedOn: o.basedOn ?? "2026-12-22", computedFor: "2026-12-23", generatedAt: 0, verifiedAt: o.verifiedAt ?? null, revised: 0,
  params: {}, stats: { withOptions: stocks.length, scanned: stocks.length, qualified: stocks.filter((s) => s.levels.length).length,
    oiLevelsFound: 9, failed: o.failed ?? [], durationMs: 240_000 },
  stocks,
});

const kite = report([
  stock("AAA", { levels: [level("support", "s1", 95), level("resistance", "r1", 105)] }),
  stock("BBB"),
  stock("CCC", { levels: [level("support", "s2", 90)] }),
  stock("KITEONLY"),
]);
const kotak = report([
  stock("AAA", {
    levels: [level("support", "s1", 95), level("resistance", "r2", 110)],
    chain: [{ strike: 95, callOi: 1000, putOi: 5100 }, { strike: 100, callOi: 3000, putOi: 3000 }, { strike: 105, callOi: 6000, putOi: 900 }],
  }),
  stock("BBB", { session: { close: 100.4 }, levels: [level("resistance", "r1", 105)], adr: { pct: 2.1, period: 14, from: "x", to: "y" } }),
  stock("CCC", { expiry: "2027-01-26", atm: 90, levels: [level("support", "s2", 90)] }),
  stock("KOTAKONLY"),
], { failed: ["ZZZ"] });

const c = compareEodReports(kite, kotak);
check("stocks: in both, only Kite, only Kotak", [c.stocks.both, c.stocks.onlyKite, c.stocks.onlyKotak], [3, ["KITEONLY"], ["KOTAKONLY"]]);
check("levels: same / only Kite / only Kotak, by side + pivot + strike",
  [c.levels.kite, c.levels.kotak, c.levels.same, c.levels.onlyKite, c.levels.onlyKotak],
  [3, 4, 2, [{ symbol: "AAA", level: "resistance r1 @ 105" }], [{ symbol: "AAA", level: "resistance r2 @ 110" }, { symbol: "BBB", level: "resistance r1 @ 105" }]]);
check("qualified stocks", [c.qualified.both, c.qualified.onlyKite, c.qualified.onlyKotak], [2, [], ["BBB"]]);
check("day candle: BBB's close differs", [c.ohlc.same, c.ohlc.differ.map((d) => d.symbol)], [2, ["BBB"]]);
check("chain read on: CCC on another expiry and ATM", [c.chainOn.sameExpiry, c.chainOn.sameAtm, c.chainOn.differ.map((d) => d.symbol)], [2, 2, ["CCC"]]);
check("OI: only strikes on the same expiry compared; one side 2% off",
  [c.oi.sides, c.oi.same, c.oi.within1pct, c.oi.medianRatio, c.oi.worst], [12, 11, 11, 1, [{ symbol: "AAA", strike: 95, side: "PE", kite: 5000, kotak: 5100 }]]);
check("ADR: median absolute difference", [c.adr.compared, Math.round(c.adr.medianAbsDiffPct * 1000) / 1000], [3, 0]);
const text = c.summary.join("\n");
for (const [name, part] of [
  ["session line", "Session 2026-12-22; Kite's report provisional (evening candles)"],
  ["levels line", "CONFIRMED LEVELS: 2 the same; Kite 3, Kotak 4 (50% agree); only Kite 1, only Kotak 2"],
  ["OI line", "Option OI: 12 strike sides; same 91.7%, within 1% 91.7%; median Kotak/Kite 1.000"],
  ["Kotak failures listed", "- failed on Kotak: ZZZ"],
  ["duration", "Kotak took 240s"],
]) check(`summary: ${name}`, text.includes(part), true);
check("same units: no warning", text.includes("UNITS DIFFER"), false);

// Kotak's OI in lots, not units: flagged.
const lots = report([stock("AAA", { chain: [{ strike: 95, callOi: 2, putOi: 10 }, { strike: 100, callOi: 6, putOi: 6 }, { strike: 105, callOi: 12, putOi: 1.8 }] })]);
check("OI in other units: flagged", compareEodReports(report([stock("AAA")]), lots).summary.some((l) => l.includes("UNITS DIFFER")), true);
check("different sessions: said first",
  compareEodReports(kite, report([], { basedOn: "2026-12-19" })).summary[0], "SESSIONS DIFFER: Kite 2026-12-22, Kotak 2026-12-19 - nothing below is like for like");

const files = await saveEodDryRun(kotak, c);
check("saved under RUNTIME_DIR/kotak, named by session",
  [path.basename(files.report), path.basename(files.compare), JSON.parse(readFileSync(files.compare, "utf8")).levels.same],
  ["eod-dryrun-2026-12-22.json", "eod-compare-2026-12-22.json", 2]);
check("no Kite report: only Kotak's saved", (await saveEodDryRun(kotak, null)).compare, null);

rmSync(runtime, { recursive: true, force: true });
if (failed.length) console.log(failed.map((f) => `FAIL ${f}`).join("\n"));
console.log(`${passed} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
