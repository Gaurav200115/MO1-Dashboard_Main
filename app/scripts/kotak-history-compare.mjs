// Stage 2 of the Kite -> Kotak move: Kotak's candle history against Kite's, for every desk
// stock - a year of daily candles and a week of 5-minute ones. Read-only.
//
//   cd <app folder>                                 (where .env.local is)
//   node scripts/kotak-history-compare.mjs           after the close (15:50 IST), ~12 minutes
//   node scripts/kotak-history-compare.mjs --limit 10   the first 10 stocks only, ~1 minute
//   node scripts/kotak-history-compare.mjs --force  during market hours (see below)
//
// Why after the close by default: the live desk reads Kite's candle history too, and this
// script's ~400 Kite calls share that allowance. After the close nothing is at stake.
//
// Output: a summary here and the full report in .kite/kotak/history-compare-<date>-<time>.json.
import path from "node:path";
import { fileURLToPath } from "node:url";
import nextEnv from "@next/env";
import { createJiti } from "jiti";

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
process.chdir(app);
nextEnv.loadEnvConfig(app, false, { info: () => {}, error: console.error });
// The Kite side is read through the desk's history function, which follows MARKET_DATA: pinned
// to Kite for this process only (the running app is not affected), or it would compare Kotak
// with itself. Needs a Kite sign-in today.
process.env.MARKET_DATA = "kite";

const argv = process.argv.slice(2);
const limitAt = argv.indexOf("--limit");
const limit = limitAt >= 0 ? Number(argv[limitAt + 1]) : undefined;

const src = path.join(app, "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const { isMarketOpen } = await jiti.import(path.join(src, "lib/kotak/stage0.ts"));
const { runHistoryCompare, saveHistoryCompare } = await jiti.import(path.join(src, "lib/kotak/historyCompare.ts"));

if (isMarketOpen() && !argv.includes("--force")) {
  console.log(
    "Market is open: this would share the live desk's Kite history allowance.\n" +
      "Run after 15:50 IST, or use --force if you accept that."
  );
  process.exit(2);
}

console.log(`Kotak vs Kite candle history${limit ? ` (first ${limit} stocks)` : ""}\n`);
const report = await runHistoryCompare({ limit, say: (line) => console.log(line) });
console.log("");
for (const line of report.summary) console.log(line);
const file = await saveHistoryCompare(report);
console.log(`\nFull report: ${file}`);
process.exit(0);
