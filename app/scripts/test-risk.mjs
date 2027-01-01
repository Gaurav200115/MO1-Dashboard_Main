// Value at Risk (lib/strategy/risk.ts) and the dashboard's half of the backtest's daily loss limit
// (lib/backtest/dayLimit.ts, the request checks in api/backtest). No network, no database.
//
//   node scripts/test-risk.mjs
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

// Never reached: every request below is refused before the database is asked for.
process.env.MONGO_CONNECTION_STRING = "mongodb://127.0.0.1:9/none";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const src = path.join(root, "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const { dayRisk, netByDay } = await jiti.import(path.join(src, "lib/strategy/risk.ts"));
const { DAY_LIMIT, dayLimitOf, takesDayLimit } = await jiti.import(path.join(src, "lib/backtest/dayLimit.ts"));
const { listSetups } = await jiti.import(path.join(src, "lib/backtest/setups.ts"));
const { ENTRY_UNTIL, entryUntilFor } = await jiti.import(path.join(src, "lib/backtest/entryUntil.ts"));
const { activeStrategies } = await jiti.import(path.join(src, "lib/strategy/registry.ts"));
const { POST } = await jiti.import(path.join(src, "app/api/backtest/route.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}

const dates = (n) => Array.from({ length: n }, (_, i) => new Date(Date.UTC(2026, 0, 1 + i)).toISOString().slice(0, 10));
const days = (nets) => dates(nets.length).map((date, i) => ({ date, net: nets[i] }));
/** 1..n in a scattered order, as losses. */
const scattered = (n) => Array.from({ length: n }, (_, i) => -(((i * 37) % n) + 1));

// ---------------- the figures ----------------
{
  const r = dayRisk(days(scattered(277)));
  check("277 days: the VaR is the 14th worst day", [r.days, r.cut, r.beyond.days], [277, -264, 14]);
  check("beyond it: the average of the 14 worst, that day included", r.beyond.net, -(277 + 264) / 2);
  check("the worst day", r.worst.net, -277);
  check("its first and last day", [r.from, r.to], ["2026-01-01", dates(277)[276]]);
}
check("100 days: the 5th worst", dayRisk(days(scattered(100).map((x) => x))).cut, -96);
check("20 days: the worst one; 19: none, but the worst day is still known",
  [20, 19].map((n) => { const r = dayRisk(days(scattered(n).map((x, i) => -(i + 1)))); return [r.cut, r.beyond?.days ?? null, r.worst.net]; }), [[-20, 1, -20], [null, null, -19]]);
check("no days", dayRisk([]), null);
check("a rule whose bad days still win keeps its sign", dayRisk(days(Array(20).fill(300))).cut, 300);
check("the input is not reordered", (() => { const d = days([5, -5, ...Array(30).fill(1)]); dayRisk(d); return [d[0].net, d[1].net]; })(), [5, -5]);

// ---------------- the check: the last 100 days' VaR against the next day ----------------
{
  const calm = Array.from({ length: 100 }, (_, i) => -(i + 1)); // VaR 96
  check("under 200 days there is none", dayRisk(days([...calm, ...Array(99).fill(-1)])).check, null);
  // A day of exactly the VaR does not exceed it; a worse one does.
  const next = [...calm, -96, -97, ...Array(98).fill(0)];
  check("exceeded only by a worse day", dayRisk(days(next)).check, { exceeded: 1, days: 100 });
  let s = 7;
  const random = Array.from({ length: 3100 }, () => ((s = (s * 16807) % 2147483647) / 2147483647) * 1000 - 500);
  const { exceeded, days: n } = dayRisk(days(random)).check;
  check("on 3,000 random days it is exceeded about 1 day in 20", Math.abs(exceeded / n - 0.05) < 0.012, true);
}

// ---------------- trades to days ----------------
check("trades are added up by day after charges, oldest day first",
  netByDay([{ date: "2026-12-02", profit: 100, charges: 60 }, { date: "2026-12-01", profit: -500, charges: 50 }, { date: "2026-12-02", profit: -10, charges: 5 }]),
  [{ date: "2026-12-01", net: -550 }, { date: "2026-12-02", net: 25 }]);

// ---------------- the daily loss limit ----------------
check("it is for the desk's day trades: these and no others", listSetups().filter((s) => takesDayLimit([s])).map((s) => s.setup).sort(),
  ["A", "A-ATR600", "A-ATR600U", "A-BATR", "A-NBATR", "B", "B-ATR600", "B-BATR", "B-NBATR", "C", "C-ATR600", "C-ATR600U", "C-BATR", "C-NBATR"]);
{
  const runner = readFileSync(path.join(root, "scripts/backtest/backtest/runner.py"), "utf8");
  const named = (key) => runner.match(new RegExp(`^${key} = "(.+)"`, "m"))[1];
  const run = { sessions: 240, skipped: { [named("DAY_LIMIT_DAYS")]: 53 }, rejected: { [named("DAY_LIMIT_REFUSED")]: 249 } };
  check("a run's own counts are read under the names the replay writes", dayLimitOf({ ...run, dayLossLimitRupees: 2500 }), { rupees: 2500, days: 53, refused: 249, sessions: 240 });
  check("never reached: zeros; no limit: nothing", [dayLimitOf({ dayLossLimitRupees: 2500, sessions: 5 }), dayLimitOf(run)], [{ rupees: 2500, days: 0, refused: 0, sessions: 5 }, null]);
}
{
  const ask = async (body) => {
    const res = await POST(new Request("http://x/api/backtest", { method: "POST", body: JSON.stringify({ setups: ["A"], from: "2026-01-01", to: "2026-02-01", ...body }) }));
    return [res.status, /daily loss limit/.test((await res.json()).error ?? "")];
  };
  check("a limit that is too small, or not a number, is refused", [await ask({ dayLossLimit: DAY_LIMIT.min - 1 }), await ask({ dayLossLimit: "x" })], [[400, true], [400, true]]);
  check("and on a rule that holds for days", await ask({ setups: ["MTF-1M"], dayLossLimit: 2500 }), [400, true]);
}

// ---------------- entries until (lib/backtest/entryUntil.ts) ----------------
{
  const as = (v) => { try { return entryUntilFor(v); } catch { return "refused"; } };
  check("none or empty is 15:00 (every backtest, 2027-01-01); 13:00 and 09:16 to 15:15 kept",
    [null, "", "13:00", "15:15", "14:30", "09:16"].map(as), ["15:00", "15:00", "13:00", "15:15", "14:30", "09:16"]);
  const swing = (v) => { try { return entryUntilFor(v, false); } catch { return "refused"; } };
  check("the swings: no time of their own to set, and one given is refused", [null, "", "15:00"].map(swing),
    [null, null, "refused"]);
  check("after the 15:15 flatten, at the open, or not a time: refused", ["15:16", "15:30", "09:15", "9:30", "25:00", "3pm"].map(as),
    Array(6).fill("refused"));
  check("13:00 is the live desk's cutoff (registry.ts), the one the setting leaves out",
    [...new Set(activeStrategies().map((s) => s.params.entryCutoffIst))], [ENTRY_UNTIL.own]);
  check("every backtest runs till 15:00; 15:15 the latest", [ENTRY_UNTIL.default, ENTRY_UNTIL.latest], ["15:00", "15:15"]);
  const ask = async (body, word) => {
    const res = await POST(new Request("http://x/api/backtest", { method: "POST", body: JSON.stringify({ setups: ["A"], from: "2026-01-01", to: "2026-02-01", ...body }) }));
    return [res.status, new RegExp(word).test((await res.json()).error ?? "")];
  };
  check("a time after 15:15 is refused", await ask({ entryUntil: "15:30" }, "entries until"), [400, true]);
  check("and on the 1-hour swing (its own entry times)", await ask({ setups: ["B-H1"], entryUntil: "15:15" }, "entries until"), [400, true]);
  check("top stocks is refused on NIFTY's legs (one index)", await ask({ setups: ["B-NBATR"], topStocks: 15 }, "top stocks"), [400, true]);
}

console.log(`${passed} passed, ${failed.length} failed`);
for (const f of failed) console.log("  FAIL  " + f);
process.exit(failed.length ? 1 : 0);
