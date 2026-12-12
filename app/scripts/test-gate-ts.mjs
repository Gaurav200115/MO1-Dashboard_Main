// The Kite rate gates (lib/kite/gate.ts).
//
//   node scripts/test-gate-ts.mjs
//
//   - a call on an idle gate leaves at once, not on the next timer turn
//   - starts stay spaced by the gap
//   - urgent (the entry's quote) goes before foreground (open positions), background last
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const { Gate } = await jiti.import(path.join(src, "lib/kite/gate.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got);
  const w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}

{
  const gate = new Gate(60);
  let started = false;
  const done = gate.run(async () => { started = true; return 1; });
  check("idle gate: the call starts inside run(), before any await", started, true);
  check("and resolves with its result", await done, 1);
}

{
  const gate = new Gate(60);
  const order = [];
  const starts = [];
  const job = (name) => async () => { order.push(name); starts.push(Date.now()); };
  const all = [
    gate.run(job("first")),                       // takes the free slot at once
    gate.run(job("bg"), { background: true }),
    gate.run(job("track")),
    gate.run(job("entry"), { urgent: true }),
  ];
  await Promise.all(all);
  check("queued: urgent, then foreground, then background", order, ["first", "entry", "track", "bg"]);
  const gaps = starts.slice(1).map((t, i) => t - starts[i]);
  check("starts stay spaced by the gap (allowing timer slack)", gaps.every((g) => g >= 55), true);
}

{
  const gate = new Gate(10);
  const err = await gate.run(() => { throw new Error("sync throw"); }).catch((e) => e.message);
  check("a call that throws before returning a promise rejects its own caller", err, "sync throw");
  check("and the gate keeps working", await gate.run(async () => "ok"), "ok");
}

console.log(`${passed} passed, ${failed.length} failed`);
for (const f of failed) console.log("  FAIL  " + f);
process.exit(failed.length ? 1 : 0);
