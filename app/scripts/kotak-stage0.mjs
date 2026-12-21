// Stage 0 of the Kite -> Kotak move: Kotak login, instrument master and quotes, compared with
// Kite's for the same instruments at the same moment. Read-only - places no order and does not
// touch the running desk.
//
//   cd <app folder>            (where .env.local is)
//   node scripts/kotak-stage0.mjs              after the close (15:50 IST) - exact comparison
//   node scripts/kotak-stage0.mjs --no-kite    any time - Kotak alone, no Kite calls
//   node scripts/kotak-stage0.mjs --force      with Kite during market hours (see below)
//
// Why after the close by default: Kite allows one quote call per second per account, and the live
// desk uses that same allowance for entry and stop prices. This script's few Kite calls could
// make one of the desk's calls wait or fail. After the close nothing is at stake, and both
// brokers should agree exactly. --no-kite never calls Kite.
//
// Output: a readable summary here, the full report in .kite/kotak/stage0-<date><time>.json, and a
// Telegram line whenever it logs in to Kotak.
import path from "node:path";
import { fileURLToPath } from "node:url";
import nextEnv from "@next/env";
import { createJiti } from "jiti";

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
process.chdir(app);
nextEnv.loadEnvConfig(app, false, { info: () => {}, error: console.error });

const args = new Set(process.argv.slice(2));
const withKite = !args.has("--no-kite");
const withQuotes = !args.has("--no-quotes");

const src = path.join(app, "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const { runStage0, saveStage0, isMarketOpen } = await jiti.import(path.join(src, "lib/kotak/stage0.ts"));

if (withKite && isMarketOpen() && !args.has("--force")) {
  console.log(
    "Market is open: comparing with Kite now would use the live desk's 1-per-second Kite quote allowance.\n" +
      "Run after 15:50 IST, or use --no-kite (Kotak only), or --force if you accept that."
  );
  process.exit(2);
}

console.log(`Kotak Stage 0 - ${withKite ? "with" : "without"} Kite comparison${withQuotes ? "" : ", no quotes"}\n`);
const report = await runStage0({ kite: withKite, quotes: withQuotes });
for (const line of report.summary) console.log(line);
const file = await saveStage0(report);
console.log(`\nFull report: ${file}`);
process.exit(report.login.ok ? 0 : 1);
