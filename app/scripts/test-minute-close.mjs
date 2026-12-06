// Ticks into closed 1-minute candles (lib/strategy/minuteClose.ts) - the live desk's v12 / v8.
//
//   node scripts/test-minute-close.mjs
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const { MinuteCloser, minuteStart } = await jiti.import(path.join(src, "lib/strategy/minuteClose.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}

const T = Date.UTC(2026, 11, 7, 4, 30, 0);          // 10:00:00 IST
const s = (sec) => T + sec * 1000;
const closes = [];
const m = new MinuteCloser((symbol, close, start) => closes.push([symbol, close, (start - T) / 60000]));

m.tick("TCS", 100, s(1));
m.tick("TCS", 101, s(20));
m.tick("TCS", 102, s(59));
check("ticks inside a minute decide nothing", closes, []);
m.tick("TCS", 103, s(61));
check("the first tick of the next minute closes the last one on its LAST price", closes, [["TCS", 102, 0]]);
m.tick("INFY", 50, s(70));
m.sweep(s(119));
check("the sweep leaves a minute that has not ended", closes.length, 1);
m.sweep(s(120));
check("then closes every ended minute, each on its last price", closes.slice(1).sort(),
  [["INFY", 50, 1], ["TCS", 103, 1]]);
check("nothing left open", m.size, 0);
m.tick("TCS", 104, s(185));
m.tick("TCS", 99, s(150));
check("a late tick from an earlier minute is ignored", m.size, 1);
m.sweep(s(240));
check("... and the open minute closes on its own last price", closes.at(-1), ["TCS", 104, 3]);
m.tick("TCS", 105, s(300));
m.tick("TCS", 106, s(420));
check("a minute with no tick has no candle: 5 closes, 6 skipped", closes.at(-1), ["TCS", 105, 5]);
m.clear();
check("clear drops the open candle (minute 7) without deciding: still 5 closes", [m.size, closes.length], [0, 5]);
check("minuteStart floors to the minute", (minuteStart(s(59.9)) - T) / 1000, 0);

console.log(`${passed} passed, ${failed.length} failed`);
for (const f of failed) console.log("  FAIL  " + f);
process.exit(failed.length ? 1 : 0);
