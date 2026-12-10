// The live desk's long v13 / short v9 (2026-12-10): ATR600U for setups A and C, B unchanged - and
// long v14 / short v10 (same day): the break and way 1's re-break need the whole 1-minute candle past
// the level, close and wick (uWickClear).
//
//   node scripts/test-atr600u-live.mjs
//
//   - the registry: A's and C's legRisk, B on the plain 550, the entry params
//   - the stop: the 5-min ATR in premium points, capped at 1,000 for the lot, floored to the tick
//   - sizing, the 600 ladder, the move to cost at +900 and its "breakeven" exit; B's ladder as before
//   - the real order: 0.3R of the new risk as entry room, the exchange stop at the ATR stop
//   - the signal machine: way 1, way 2 with "a real pullback first", no kill, the cutoff, C mirrored
//   - the wick rule: a close past the level with the wick still on it is neither the break nor the re-break
//   - parity: the same random 1-minute candles (close, low, high) through this machine and the
//     backtest's (signals.py) give the same entries, minute for minute - A, B and C
import path from "node:path";
import { spawnSync } from "node:child_process";
import { writeFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

const here = path.dirname(fileURLToPath(import.meta.url));
const src = path.resolve(here, "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const R = await jiti.import(path.join(src, "lib/strategy/registry.ts"));
const P = await jiti.import(path.join(src, "lib/strategy/position.ts"));
const S = await jiti.import(path.join(src, "lib/strategy/signals.ts"));
const O = await jiti.import(path.join(src, "lib/execution/orderMath.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}
const r2 = (x) => Math.round(x * 100) / 100;

// ---------------- the registry ----------------
const LONG = R.BREAKOUT_RETRACE_21EMA, SHORT = R.BREAKDOWN_RETRACE_21EMA;
check("live is long v14 / short v10", [LONG.version, SHORT.version], [14, 10]);
check("A and C carry the ATR stop, B does not", [Object.keys(LONG.legRisk), Object.keys(SHORT.legRisk)], [["A"], ["C"]]);
const A = P.riskFor(LONG, "A"), B = P.riskFor(LONG, "B"), C = P.riskFor(SHORT, "C");
check("B: the 550 exactly as before", B, LONG.risk);
check("B has no ATR stop", [B.rupeesPerTrade, B.stopBasis, B.breakevenAtR], [550, undefined, undefined]);
check("A: ATR stop, full ATR, cap 1,000, 600 ladder, cost at 1.5 units",
  [A.stopBasis, A.atrPeriod, A.atrIntervalMinutes, A.atrStopDivisor, A.atrMaxRiskRupees, A.ladderBasis, A.rupeesPerTrade, A.breakevenAtR],
  ["atr", 14, 5, 1, 1000, "fixed", 600, 1.5]);
check("A keeps the 1:2 then +1R ladder shape", [A.rewardMultiple, A.trailStartMultiple, A.trailLockMultiple, A.trail, A.lots], [2, 2, 1, "ladder", 1]);
check("C the same as A", C, A);
check("entry params on both", [LONG.params.uEntry, LONG.params.uZonePct, LONG.params.uPullbackFirst, LONG.params.uWickClear,
  SHORT.params.uEntry, SHORT.params.uZonePct, SHORT.params.uPullbackFirst, SHORT.params.uWickClear],
  [true, 0.15, true, true, true, 0.15, true, true]);
check("still minute closes, liquid top-100, 13:00 cutoff, 1 a stock", [LONG.params.signalOn, LONG.params.liquidUniverseOnly,
  LONG.params.entryCutoffIst, LONG.params.maxTradesPerSymbolPerDay], ["minute-close", true, "13:00", 1]);

// ---------------- the stop ----------------
let s = P.planAtrStop(12, 300, A);
check("ATR 12 x lot 300 = 3,600 > 1,000: 1,000 / 300 = 3.33 -> 3.30 (990)", [s.points, r2(s.rupees), s.capped, s.atrPoints, s.ladderRupees],
  [3.3, 990, true, 12, 600]);
s = P.planAtrStop(12, 300, A, 0.01);
check("a one-paisa contract: 3.33 (999)", [s.points, r2(s.rupees)], [3.33, 999]);
s = P.planAtrStop(3, 300, A);
check("ATR 3 x 300 = 900: the ATR itself", [s.points, s.rupees, s.capped], [3, 900, false]);
s = P.planAtrStop(4, 250, A);
check("exactly 1,000: not capped", [s.points, s.rupees, s.capped], [4, 1000, false]);
check("no ATR: no stop", [P.planAtrStop(null, 250, A), P.planAtrStop(0, 250, A)], [null, null]);
check("a lot so large 1,000 buys under a tick: 0 points (the engine skips it)", P.planAtrStop(5, 71475, A).points, 0);

// ---------------- sizing, ladder, move to cost ----------------
const atrStop = P.planAtrStop(6, 250, A);              // 1,500 -> capped to 4.00
const sz = P.sizeAtrTrade(25, 250, A, atrStop);
check("sizing: SL 4.00 under 25, R per unit 4.00, first target +1,200 (2 x 2.40)",
  [sz.qty, sz.riskPerUnit, sz.stop, r2(sz.target), sz.riskCapped], [250, 4, 21, 29.8, false]);
const trade = { buy: { price: 25, at: 0 }, qty: 250, step: 1, stop: sz.stop, target: sz.target, riskPerUnit: sz.riskPerUnit,
  status: "open", trigger: { atrStop }, breakevenAt: null };
check("the ladder unit is 600 / 250, not the stop", P.ladderUnit(trade), 2.4);
check("+800: nothing", [P.evaluateTrade(trade, 28.2, A, 1).action, P.breakevenStop(trade, 28.2, A)], ["hold", null]);
check("+900 (28.60): hold, and the stop goes to cost", [P.evaluateTrade(trade, 28.6, A, 1).action, P.breakevenStop(trade, 28.6, A)],
  ["hold", 25]);
const atCost = { ...trade, stop: 25, breakevenAt: 1 };
check("stopped at cost: a breakeven exit", P.evaluateTrade(atCost, 24.95, A, 2), { action: "exit", reason: "breakeven" });
check("stopped on the ATR stop: a stop", P.evaluateTrade(trade, 20.9, A, 2), { action: "exit", reason: "stop" });
let v = P.evaluateTrade(atCost, 29.8, A, 3);
check("+1,200: first rung - stop to +600 (27.40), next at +1,800 (32.20), locks 600",
  [v.action, v.advance.step, r2(v.advance.stop), r2(v.advance.target), v.advance.steps[0].locked], ["trail", 2, 27.4, 32.2, 600]);
v = P.evaluateTrade({ ...atCost, step: 2, stop: 27.4, target: 32.2 }, 32.2, A, 4);
check("+1,800: stop to +1,200 (29.80), locks 1,200", [v.advance.step, r2(v.advance.stop), v.advance.steps[0].locked], [3, 29.8, 1200]);
check("once the rung has it at +600, the move to cost does nothing", P.breakevenStop({ ...atCost, stop: 27.4 }, 30, A), null);
check("a trailed stop hit is a trail-stop", P.evaluateTrade({ ...atCost, step: 2, stop: 27.4, target: 32.2 }, 27.3, A, 5),
  { action: "exit", reason: "trail-stop" });
// B: the old ladder, untouched - 550 on 250 is 2.20; first move at +1,100.
const bt = { buy: { price: 30, at: 0 }, qty: 250, step: 1, stop: 27.8, target: 34.4, riskPerUnit: 2.2, status: "open",
  trigger: {}, breakevenAt: undefined };
check("B: no move to cost", P.breakevenStop(bt, 33.5, B), null);
v = P.evaluateTrade(bt, 34.4, B, 1);
check("B: +1,100 moves the stop to +550 as always", [v.advance.step, r2(v.advance.stop), r2(v.advance.target), v.advance.steps[0].locked],
  [2, 32.2, 36.6, 550]);
check("B: the same verdict as the plain evaluate", P.evaluateTrade(bt, 34.4, B, 1), P.evaluate(bt, 34.4, B, 1));

// ---------------- the real order ----------------
check("entry room: 0.3 x 4.00 = 1.20 over the ask", O.entryLimit(25, 4, 0.05), 26.2);
check("0.3 x 3.30 = 0.99 -> 0.95 on five paise (285 on lot 300, under 300)", O.entryLimit(25, 3.3, 0.05), 25.95);
check("the 550 trade's room is unchanged (0.3 x 2.20 = 0.66 -> 0.65)", O.entryLimit(30, 2.2, 0.05), 30.65);
check("the exchange stop sits the ATR stop under the fill", O.stopPrices(25.1, 4, 0.05), { trigger: 21.1, limit: 19.1 });

// ---------------- the signal machine ----------------
const lvl = (pivot, kind, value) => ({ pivot, pivotValue: value, kind, strike: value, callOi: 1000, putOi: 100, ratio: null,
  gapPct: 0.1, precious: false, reachPct: 0.5 });
const R1 = lvl("R1", "resistance", 1000), R2 = lvl("R2", "resistance", 1015), S1 = lvl("S1", "support", 980);
const plan = { symbol: "T", name: "T", sector: "X", close: 995, sessionDate: "2026-12-09", majorResistance: R1,
  majorSupport: S1, marked: [S1, R1, R2], adrPct: null };
const T0 = Date.UTC(2026, 11, 10, 3, 45);              // 09:15 IST
const MIN = 60000;

/** [[close, ema, entriesOpen?, low?, high?], ...] one per minute -> [[index, setup, path], ...]. */
function drive(rule, setups, rows, p = plan) {
  const state = S.initialState(p);
  const out = [];
  rows.forEach(([ltp, ema, open = true, low = null, high = null], i) => {
    const sig = S.evaluateSymbol({ plan: p, state, params: rule.params, ltp, low, high, ema,
      lastBarClose: i ? rows[i - 1][0] : null, at: T0 + i * MIN, entriesOpen: open, setups: new Set(setups) });
    if (sig) {
      state.tradesToday += 1;
      out.push([i, sig.setup, sig.path ?? null]);
    }
  });
  return out;
}

// A on R1 = 1,000.
check("way 1: break, back under and within 0.15% of the EMA, re-break -> entry",
  drive(LONG, ["A"], [[995, 990], [1004, 992], [998, 997], [1001, 998]]), [[3, "A", "re-break"]]);
check("way 1: under the level but 0.3% over the EMA - not the zone - no entry",
  drive(LONG, ["A"], [[995, 990], [1004, 992], [998, 995], [1001, 996]]), []);
check("way 1: in either order - the zone first (still over the level), then under, then the re-break",
  drive(LONG, ["A"], [[995, 990], [1004, 1001], [1002, 1001], [998, 999], [1003, 1000]]), [[4, "A", "re-break"]]);
check("way 1: a close exactly on the level is not above it", drive(LONG, ["A"], [[995, 990], [1004, 992], [998, 997], [1000, 998]]), []);
check("no kill: far under the EMA, then the re-break still enters",
  drive(LONG, ["A"], [[995, 990], [1004, 992], [985, 995], [990, 994], [1001, 995]]), [[4, "A", "re-break"]]);
check("way 2: broke over the EMA, never back under the level, a close at the EMA -> entry",
  drive(LONG, ["A"], [[995, 990], [1010, 1002], [1008, 1004], [1005, 1005]]), [[3, "A", "ema-close"]]);
check("way 2: within 0.15% but still over the EMA is not a close at it",
  drive(LONG, ["A"], [[995, 990], [1010, 1002], [1005.5, 1005]]), []);
check("way 2 needs a real pullback: broke under the EMA and stayed under it - no entry (BEL 1 Dec)",
  drive(LONG, ["A"], [[995, 990], [1004, 1010], [1003, 1009], [1003, 1008], [1002, 1007]]), []);
check("... then a close over the EMA, and the close back at it enters",
  drive(LONG, ["A"], [[995, 990], [1004, 1010], [1003, 1009], [1012, 1009], [1008, 1009]]), [[4, "A", "ema-close"]]);
check("the cutoff: no entry while closed, and the setup is still there after (no kill)",
  drive(LONG, ["A"], [[995, 990], [1004, 992], [998, 997], [1001, 998, false], [1002, 998]]), [[4, "A", "re-break"]]);
check("one trade a stock: nothing after the entry", drive(LONG, ["A"], [[995, 990], [1004, 992], [998, 997], [1001, 998],
  [998, 997], [1002, 998]]), [[3, "A", "re-break"]]);
check("a gap open over the level counts as the break (from the previous close)",
  drive(LONG, ["A"], [[1010, 1002], [1012, 1003], [1004, 1004]]), [[2, "A", "ema-close"]]);

// C on S1 = 980: the mirror (2 x 1,000 - p around... use 1,960 - p, so 1,000 -> 960 etc. mirrored about 980).
const mir = (rows) => rows.map(([p, e, o]) => (o === undefined ? [1960 - p, 1960 - e] : [1960 - p, 1960 - e, o]));
const splan = { ...plan, close: 965, majorResistance: lvl("R1", "resistance", 1100), marked: [S1] };
const cases = [
  ["way 1", [[995, 990], [1004, 992], [998, 997], [1001, 998]], [[3, "C", "re-break"]]],
  ["no kill", [[995, 990], [1004, 992], [985, 995], [990, 994], [1001, 995]], [[4, "C", "re-break"]]],
  ["way 2", [[995, 990], [1010, 1002], [1008, 1004], [1005, 1005]], [[3, "C", "ema-close"]]],
  ["way 2 without a real rally", [[995, 990], [1004, 1010], [1003, 1009], [1003, 1008], [1002, 1007]], []],
  ["way 2 after one", [[995, 990], [1004, 1010], [1003, 1009], [1012, 1009], [1008, 1009]], [[4, "C", "ema-close"]]],
];
for (const [name, rows, want] of cases) {
  // Mirrored about 980: a long's 1,000 level is the short's 960 - shift so the short's level is S1 = 980.
  const shifted = mir(rows).map((r) => [r[0] + 20, r[1] + 20, ...(r.length > 2 ? [r[2]] : [])]);
  check(`C mirror - ${name}`, drive(SHORT, ["C"], shifted, splan), want);
}

// ---------------- the wick rule (v14 / v10) ----------------
// [close, ema, open, low, high]. A on R1 = 1,000: the 1,004 close with its low at 999 is not the break.
const V13 = { ...LONG, params: { ...LONG.params, uWickClear: false } };
const WICK_A = [[995, 990], [1004, 992, true, 999, 1005], [1004, 993, true, 1001, 1005], [998, 997],
  [1001, 998, true, 999.5, 1002], [1001, 998, true, 1000.5, 1002]];
check("A: wicky break waits, the next whole candle breaks; wicky re-break waits, the whole one enters",
  drive(LONG, ["A"], WICK_A), [[5, "A", "re-break"]]);
check("without the rule (v13) the wicky re-break at 4 entered", drive(V13, ["A"], WICK_A), [[4, "A", "re-break"]]);
check("a low exactly on the level touches it: no entry",
  drive(LONG, ["A"], [...WICK_A.slice(0, 4), [1001, 998, true, 1000, 1002]]), []);
check("a break made only of wicky candles never arms",
  drive(LONG, ["A"], [[995, 990], [1004, 992, true, 999, 1005], [998, 997], [1001, 998, true, 999, 1002]]), []);
check("way 2 does not read the wick",
  drive(LONG, ["A"], [[995, 990], [1010, 1002, true, 1001, 1011], [1005, 1005, true, 990, 1006]]), [[2, "A", "ema-close"]]);
check("B does not read it: crosses R1 with its low under it and enters",
  drive(LONG, ["B"], [[995, 990], [1004, 992, true, 990, 1005]]), drive(V13, ["B"], [[995, 990], [1004, 992, true, 990, 1005]]));
// C on S1 = 980: the mirror - the candle's high.
const WICK_C = [[990, 995], [976, 990, true, 975, 981], [976, 989, true, 975, 979], [982, 983],
  [979, 982, true, 978, 980.5], [979, 982, true, 978, 979.5]];
const splanW = { ...plan, close: 990, majorResistance: lvl("R1", "resistance", 1100), marked: [S1] };
check("C: the mirror - waits for a whole candle under S1 to break and to re-break",
  drive(SHORT, ["C"], WICK_C, splanW), [[5, "C", "re-break"]]);
check("without the rule (v9) the wicky re-break at 4 entered",
  drive({ ...SHORT, params: { ...SHORT.params, uWickClear: false } }, ["C"], WICK_C, splanW), [[4, "C", "re-break"]]);

// ---------------- parity with the backtest's machine ----------------
// The same random paths (closes and EMAs, with the cutoff partway) through signals.ts and signals.py.
let seed = 20261210;
const rnd = () => ((seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648);
const scenarios = [];
for (let n = 0; n < 300; n++) {
  let price = 985 + rnd() * 30, ema = price + (rnd() - 0.5) * 10;
  const rows = [];
  const cut = 60 + Math.floor(rnd() * 60);
  for (let i = 0; i < 120; i++) {
    price = Math.max(940, Math.min(1060, price + (rnd() - 0.5) * 6 + (rnd() < 0.05 ? (rnd() - 0.5) * 20 : 0)));
    ema = ema + (price - ema) * (0.05 + rnd() * 0.1);
    // Wicks of up to 4 either side, so candles keep closing past a level with the wick still on it.
    rows.push([r2(price), r2(ema), i < cut, r2(price - rnd() * 4), r2(price + rnd() * 4)]);
  }
  scenarios.push({ close: r2(980 + rnd() * 30), rows });
}
const ts = scenarios.map((sc) => ({
  long: drive(LONG, ["A", "B"], sc.rows, { ...plan, close: sc.close }),
  short: drive(SHORT, ["C"], sc.rows, { ...plan, close: sc.close }),
}));

const dir = mkdtempSync(path.join(tmpdir(), "atr600u-"));
const file = path.join(dir, "scenarios.json");
writeFileSync(file, JSON.stringify({ scenarios, long: LONG.params, short: SHORT.params }));
const py = `
import json, sys, datetime as dt
sys.path.insert(0, sys.argv[2])
from backtest.levels import ConfirmedLevel, SymbolPlan
from backtest.signals import evaluate_symbol, initial_state
from backtest import strategies as S
data = json.load(open(sys.argv[1]))
def lv(p, k, v): return ConfirmedLevel(p, v, k, v, 1000.0, 100.0, 0.1, 0.5)
R1, R2, S1 = lv("R1", "resistance", 1000.0), lv("R2", "resistance", 1015.0), lv("S1", "support", 980.0)
t0 = dt.datetime(2026, 12, 10, 9, 15, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
def drive(rule, setups, rows, close):
    plan = SymbolPlan("T", close, 250, 10.0, R1, S1, [S1, R1, R2])
    state, out = initial_state(plan), []
    for i, (ltp, ema, open_, low, high) in enumerate(rows):
        sig = evaluate_symbol(plan, state, rule["params"], ltp, ema, rows[i - 1][0] if i else None,
                              t0 + dt.timedelta(minutes=i), open_, set(setups), low=low, high=high)
        if sig is not None:
            state.trades_today += 1
            out.append([i, sig.setup, (sig.retracement or {}).get("path")])
    return out
res = [{"long": drive(S.BREAKOUT_RETRACE_21EMA, ["A", "B"], sc["rows"], sc["close"]),
        "short": drive(S.BREAKDOWN_RETRACE_21EMA, ["C"], sc["rows"], sc["close"])} for sc in data["scenarios"]]
print(json.dumps({"res": res, "paramsMatch": [data["long"].get(k) == v for k, v in S.U_ENTRY_PARAMS.items()]}))
`;
// Which Python: $PYTHON if set (the VPS: /opt/backtest/venv/bin/python), else the Windows launcher
// on Windows and python3 elsewhere.
const [pyCmd, ...pyArgs] = process.env.PYTHON
  ? [process.env.PYTHON]
  : process.platform === "win32" ? ["py", "-3.12"] : ["python3"];
const run = spawnSync(pyCmd, [...pyArgs, "-c", py, file, path.resolve(here, "backtest")],
  { encoding: "utf-8", maxBuffer: 64 << 20 });
if (run.error || run.status !== 0) {
  failed.push(`python parity run failed (${pyCmd}): ${run.error ? run.error.message : (run.stderr ?? "").slice(-800)}`);
} else {
  const out = JSON.parse(run.stdout);
  check("both read the same entry params", out.paramsMatch, [true, true, true, true]);
  const differ = ts.map((t, i) => (JSON.stringify(t) === JSON.stringify(out.res[i]) ? null : i)).filter((i) => i != null);
  check("300 random sessions with wicks: the same entries, minute for minute, in both machines", differ.slice(0, 5), []);
  const counts = { A: 0, B: 0, C: 0, "re-break": 0, "ema-close": 0 };
  for (const t of ts) for (const [, setup, p] of [...t.long, ...t.short]) { counts[setup] += 1; if (p) counts[p] += 1; }
  check("and the paths exercise every leg and both ways", [counts.A > 20, counts.B > 20, counts.C > 20,
    counts["re-break"] > 10, counts["ema-close"] > 10], [true, true, true, true, true]);
  console.log(`  parity sample: ${JSON.stringify(counts)}`);
}

console.log(`${passed} passed, ${failed.length} failed`);
for (const f of failed) console.log("  FAIL  " + f);
process.exit(failed.length ? 1 : 0);
