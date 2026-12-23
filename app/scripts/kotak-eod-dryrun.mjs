// Kotak move, P2: the nightly scan run on Kotak's data, beside the desk's own (Kite) scan, and
// the two reports compared stock by stock. Read-only for the desk: the desk's report
// (.kite/eod/latest.json) and the Mongo archive are not touched.
//
//   cd <app folder>                               (where .env.local is)
//   node scripts/kotak-eod-dryrun.mjs              after the desk's 21:00 scan, ~5 minutes
//   node scripts/kotak-eod-dryrun.mjs --limit 10   the first 10 desk stocks only, ~30 s
//   node scripts/kotak-eod-dryrun.mjs --force      during market hours (see below)
//
// Best run between 21:15 and 09:00 IST: Kite's report for the session is there by then, and
// the OI both read is the closing OI. During market hours OI is still moving, so the two would
// not be like for like - refused unless --force.
//
// Uses the Kotak session the app already holds (no new login if it is valid) and respects the
// shared login guard. Output: a summary here; Kotak's report and the comparison in
// .kite/kotak/eod-dryrun-<session>.json and .kite/kotak/eod-compare-<session>.json.
import path from "node:path";
import { fileURLToPath } from "node:url";
import nextEnv from "@next/env";
import { createJiti } from "jiti";

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
process.chdir(app);
nextEnv.loadEnvConfig(app, false, { info: () => {}, error: console.error });
// The scan follows MARKET_DATA: pinned to Kotak for this process only (the running app is not affected).
process.env.MARKET_DATA = "kotak";

const argv = process.argv.slice(2);
const limitAt = argv.indexOf("--limit");
const limit = limitAt >= 0 ? Number(argv[limitAt + 1]) : undefined;
if (limitAt >= 0 && !(limit > 0)) {
  console.log("--limit needs a number, e.g. --limit 10");
  process.exit(2);
}

const src = path.join(app, "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const { isMarketOpen } = await jiti.import(path.join(src, "lib/kotak/stage0.ts"));
if (isMarketOpen() && !argv.includes("--force")) {
  console.log(
    "Market is open: option OI is still moving, so Kotak's numbers would not match Kite's evening report.\n" +
      "Run after the desk's 21:00 scan (21:15 IST onwards), or use --force if you accept that."
  );
  process.exit(2);
}

const { computeEodReport } = await jiti.import(path.join(src, "lib/eod/job.ts"));
const { readReport } = await jiti.import(path.join(src, "lib/eod/report.ts"));
const { compareEodReports, saveEodDryRun } = await jiti.import(path.join(src, "lib/kotak/eodCompare.ts"));

console.log(`Nightly scan on Kotak's data${limit ? ` (first ${limit} desk stocks)` : ""} - the desk's report is not touched\n`);
const result = await computeEodReport({ limit });
if (!result.report) {
  console.log(`Kotak scan did not run: ${result.reason}${result.detail ? ` - ${result.detail}` : ""}`);
  process.exit(1);
}
const kotak = result.report;
if (result.failedBatches > 0) console.log(`(${result.failedBatches} Kotak OI batches failed - see the lines above)`);

const kite = await readReport(kotak.basedOn);
let compare = null;
if (!kite) {
  console.log(
    `\nKite's report for ${kotak.basedOn} is not there yet (the desk's scan runs at 21:00 IST). ` +
      `Kotak's report is saved; run again after 21:15 to compare.`
  );
} else {
  if (limit) {
    // Compare only the stocks Kotak scanned.
    const scanned = new Set(kotak.stocks.map((s) => s.symbol));
    kite.stocks = kite.stocks.filter((s) => scanned.has(s.symbol));
  }
  compare = compareEodReports(kite, kotak);
  console.log("");
  for (const line of compare.summary) console.log(line);
  if (compare.levels.onlyKite.length || compare.levels.onlyKotak.length) {
    console.log("\nLevels that differ (first 10 each):");
    for (const d of compare.levels.onlyKite.slice(0, 10)) console.log(`  only Kite   ${d.symbol}: ${d.level}`);
    for (const d of compare.levels.onlyKotak.slice(0, 10)) console.log(`  only Kotak  ${d.symbol}: ${d.level}`);
  }
  if (compare.ohlc.differ.length) {
    console.log("\nDay candles that differ (first 10):");
    for (const d of compare.ohlc.differ.slice(0, 10)) console.log(`  ${d.symbol}: Kite ${d.kite} | Kotak ${d.kotak}`);
  }
  if (compare.oi.worst.length) {
    console.log("\nLargest OI differences (first 10):");
    for (const d of compare.oi.worst.slice(0, 10)) console.log(`  ${d.symbol} ${d.strike} ${d.side}: Kite ${d.kite} | Kotak ${d.kotak}`);
  }
}

const files = await saveEodDryRun(kotak, compare);
console.log(`\nKotak's report: ${files.report}${files.compare ? `\nComparison:     ${files.compare}` : ""}`);
process.exit(0);
