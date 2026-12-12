// The ATR the live A/C stop is set from (lib/strategy/atr.ts).
//
//   node scripts/test-atr-ts.mjs
//
//   - the backtest's ATR: true range with the previous close, Wilder, seeded by the mean
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const S = await jiti.import(path.join(src, "lib/strategy/atr.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got);
  const w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}
const near = (x) => (x == null ? x : Math.round(x * 1e6) / 1e6);

// ---- the same numbers as tests/test_atr_stop.py ----
const bar = (h, l, c) => ({ t: 0, o: c, h, l, c, v: 0 });
check("no ATR before `period` bars", S.atrOf([bar(102, 100, 101), bar(106, 105, 105)], 3), null);
check("mean of the first 3 true ranges (2, gap 5, 8)",
  near(S.atrOf([bar(102, 100, 101), bar(106, 105, 105), bar(104, 97, 98)], 3)), near(5));
check("then Wilder: (5 x 2 + 1) / 3",
  near(S.atrOf([bar(102, 100, 101), bar(106, 105, 105), bar(104, 97, 98), bar(99, 99, 99)], 3)), near(11 / 3));
check("14 bars of a steady 6 range: ATR 6", near(S.atrOf(Array(30).fill(bar(103, 97, 100)))), 6);
check("no bars: no ATR", S.atrOf([]), null);

console.log(`${passed} passed, ${failed.length} failed`);
for (const f of failed) console.log("  FAIL  " + f);
process.exit(failed.length ? 1 : 0);
