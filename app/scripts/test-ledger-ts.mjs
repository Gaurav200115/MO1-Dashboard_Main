// The dashboard's half of the capital-ledger run id (lib/backtest/key.ts).
//
//   node scripts/test-ledger-ts.mjs
//
// Must match backtest/runner.py run_key exactly - tests/test_ledger.py pins the
// same id from the Python side.
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const { runKey } = await jiti.import(path.join(src, "lib/backtest/key.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  if (got === want) passed += 1;
  else failed.push(`${name}\n      got  ${got}\n      want ${want}`);
}
const legs = ["C-ATR600", "A-ATR600", "B-ATR600"];
check("with Rs 35,000 (2x account rule): the id the Python side pins", runKey(legs, "2025-10-23", "2026-11-12", 35000), "95f5d65b743a32a7");
check("without a capital: unchanged from before the ledger",
  runKey(legs, "2025-10-23", "2026-11-12"), runKey(legs, "2025-10-23", "2026-11-12", null));
check("a different capital is a different run",
  runKey(legs, "2025-10-23", "2026-11-12", 50000) !== runKey(legs, "2025-10-23", "2026-11-12", 35000), true);
check("lots growing (Rs 35,000 a lot): the id the Python side pins (test_lot_growth.py)",
  runKey(legs, "2025-10-23", "2026-11-12", 35000, 35000), "57530115f08b2164");
check("no lot step: the capital-only id", runKey(legs, "2025-10-23", "2026-11-12", 35000, null), "95f5d65b743a32a7");
check("realistic costs + fixed capital: the id the Python side pins (test_costs.py)",
  runKey(legs, "2025-10-23", "2026-11-12", 35000, null, 1, true), "53b0c9b66fae9e3b");
check("spread 0 / fixed without capital: unchanged ids",
  runKey(legs, "2025-10-23", "2026-11-12", 35000, null, 0, false), "95f5d65b743a32a7");
check("a daily loss limit: the id the Python side pins (test_day_loss_limit.py)",
  runKey(legs, "2025-10-23", "2026-11-12", 35000, null, 1, true, 2500), "04eb98cff1796997");
check("no daily loss limit: unchanged", runKey(legs, "2025-10-23", "2026-11-12", 35000, null, 1, true, null), "53b0c9b66fae9e3b");
check("top 15 stocks: the id the Python side pins (test_top_stocks.py)",
  runKey(legs, "2025-10-23", "2026-11-12", 35000, null, 1, true, null, 15), "d799f8b9cb2d6c22");
check("top 15 with a daily loss limit: the limit first (test_top_stocks.py)",
  runKey(legs, "2025-10-23", "2026-11-12", 35000, null, 1, true, 2500, 15), "7b76a94ec32adaca");
check("no top stocks: unchanged", runKey(legs, "2025-10-23", "2026-11-12", 35000, null, 1, true, null, null), "53b0c9b66fae9e3b");
// Entries until (lib/backtest/entryUntil.ts): tests/test_entry_until.py pins the same ids.
const desk = ["A", "B", "C"];
check("entries until 15:15: the id the Python side pins (test_entry_until.py)",
  runKey(desk, "2025-10-23", "2026-11-12", 35000, null, 1, true, null, null, "15:15"), "82491163ed69e0e3");
check("with top 15 and a daily limit: the limit, top, then the time (test_entry_until.py)",
  runKey(desk, "2025-10-23", "2026-11-12", 35000, null, 1, true, 2500, 15, "15:15"), "5160cf1cd2bf9a6f");
check("entries until 15:00 (every backtest's default): the id the Python side pins",
  runKey(desk, "2025-10-23", "2026-11-12", 35000, null, 1, true, null, null, "15:00"), "1456bfaa797c0a6d");
check("no time, and the desk's own 13:00: the id the runs before the setting had",
  [null, "13:00"].map((u) => runKey(desk, "2025-10-23", "2026-11-12", 35000, null, 1, true, null, null, u)).join(),
  Array(2).fill(runKey(desk, "2025-10-23", "2026-11-12", 35000, null, 1, true)).join());
console.log(`${passed} passed, ${failed.length} failed`);
for (const f of failed) console.log("  FAIL  " + f);
process.exit(failed.length ? 1 : 0);
