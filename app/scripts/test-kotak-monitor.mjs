// The Kotak Telegram watch (lib/kotak/monitor.ts, 2026-12-22): 09:10 desk ready, feed down/back,
// the 21:30 scan check, the option book's limit. A fake clock and fake desk parts; nothing is sent.
//
//   node scripts/test-kotak-monitor.mjs
import { mkdtempSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

const runtime = mkdtempSync(path.join(os.tmpdir(), "kotak-monitor-"));
process.env.KITE_RUNTIME_DIR = runtime;
process.env.MARKET_DATA = "kotak";
delete process.env.TELEGRAM_BOT_TOKEN;
delete process.env.TELEGRAM_CHAT_ID;

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const monitor = await jiti.import(path.join(src, "lib/kotak/monitor.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got);
  const w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got:  ${g}\n      want: ${w}`);
}

const IST = 5.5 * 3_600_000;
const at = (iso) => Date.parse(`${iso}Z`) - IST; // an IST wall-clock time as epoch ms

let clock = at("2026-12-22T09:05:00"); // a Tuesday
const sent = [];
const feed = {
  state: { status: "live", detail: null, subscribed: 180, unresolved: [], lastTickAt: null },
  snapshot: [
    { symbol: "RELIANCE", ltp: 1300, ts: at("2026-12-22T09:08:00") },
    { symbol: "TCS", ltp: 3500, ts: at("2026-12-22T09:09:00") },
    { symbol: "OLDCO", ltp: 10, ts: at("2026-12-19T15:29:00") },
  ],
};
let book = { stocks: 178, subscribed: 1068, inWindow: 1068, held: 0, warm: 0, ticks: 0, recentres: 0, capped: 0 };
let report = { basedOn: "2026-12-21", computedFor: "2026-12-22", stats: { qualified: 34, oiLevelsFound: 210, failed: [] } };
let scanRunning = false;
const engines = [
  { strategyName: "A", status: "running", detail: null, watching: 32, emaReady: 30 },
  { strategyName: "B", status: "running", detail: null, watching: 10, emaReady: 10 },
  { strategyName: "C", status: "idle", detail: "No stock clears the skew", watching: 0, emaReady: 0 },
];
Object.assign(monitor.kotakMonitorDeps, {
  now: () => clock,
  send: async (text) => { sent.push(text); },
  feed: () => feed,
  book: () => book,
  engines: async () => engines,
  report: async () => report,
  scanRunning: () => scanRunning,
  desk: async () => ({ mode: "paper", allowed: true, halted: null, maxOpen: 1 }),
});
const tickAt = async (iso) => {
  clock = at(iso);
  await monitor.kotakMonitorTick();
};

// ---- 09:10 desk ready
await tickAt("2026-12-22T09:05:00");
check("09:05: nothing yet", sent.length, 0);
await tickAt("2026-12-22T09:10:00");
check("09:10: one desk-ready message", sent.length, 1);
const ready = sent[0] ?? "";
for (const [name, part] of [
  ["time", "Kotak desk ready check, 09:10 IST:"],
  ["feed", "Feed: live, 180 stocks subscribed, 2 priced today"],
  ["book", "Option book: 178 stocks, 1068 contracts subscribed"],
  ["levels", "Levels: from 2026-12-21, for 2026-12-22; 34 stocks qualified, 210 OI levels"],
  ["A short of its warm-up", "A: running, EMA ready 30/32 - warm-up incomplete"],
  ["B warm", "B: running, EMA ready 10/10\n"],
  ["C idle, with why", "C: idle (No stock clears the skew)"],
  ["Kotak desk", "Kotak live desk: paper, max 1 open"],
]) check(`ready message: ${name}`, ready.includes(part), true);
check("no secret-looking text in it", /token|mpin|totp|consumer/i.test(ready), false);
await tickAt("2026-12-22T09:11:00");
check("sent once a day", sent.length, 1);
monitor.resetKotakMonitor();
await tickAt("2026-12-22T09:12:00");
check("not again after a restart (remembered on disk)", sent.length, 1);

// ---- feed down / back in market hours
sent.length = 0;
await tickAt("2026-12-22T10:00:00");
feed.state = { ...feed.state, status: "reconnecting", detail: "socket closed (1006) - retrying in 2s" };
await tickAt("2026-12-22T10:00:10");
await tickAt("2026-12-22T10:01:00");
check("down 50 s: no alert yet", sent.length, 0);
await tickAt("2026-12-22T10:01:15");
check("down over a minute: one DOWN alert with the feed's own reason",
  [sent.length, sent[0]?.startsWith("Kotak feed DOWN since 10:00 IST (reconnecting - socket closed (1006)")], [1, true]);
await tickAt("2026-12-22T10:02:00");
check("no repeat while still down", sent.length, 1);
feed.state = { ...feed.state, status: "live", detail: null };
await tickAt("2026-12-22T10:04:15");
check("back: one line with how long", sent[1], "Kotak feed back at 10:04 IST, after about 4 min down.");
feed.state = { ...feed.state, status: "reconnecting" };
await tickAt("2026-12-22T10:10:00");
feed.state = { ...feed.state, status: "live" };
await tickAt("2026-12-22T10:10:30");
check("a 30 s blip: nothing sent", sent.length, 2);

// ---- outside market hours, a stopped feed is normal
sent.length = 0;
feed.state = { ...feed.state, status: "stopped", detail: "Outside market hours" };
await tickAt("2026-12-22T15:45:00");
await tickAt("2026-12-22T15:50:00");
check("after 15:30: a stopped feed raises nothing", sent.length, 0);

// ---- the option book's limit
book = { ...book, capped: 3 };
await tickAt("2026-12-22T16:00:00");
check("book refused subscriptions: one alert",
  [sent.length, sent[0]?.startsWith("Kotak: option book at the subscription limit - 3 subscription(s) refused today")], [1, true]);
await tickAt("2026-12-22T16:05:00");
check("once a day", sent.length, 1);
book = { ...book, capped: 0 };

// ---- 21:30 scan check
sent.length = 0;
await tickAt("2026-12-22T21:29:00");
check("21:29: not yet", sent.length, 0);
scanRunning = true;
await tickAt("2026-12-22T21:30:00");
check("scan still running at 21:30: wait, say nothing", sent.length, 0);
scanRunning = false;
await tickAt("2026-12-22T21:31:00");
check("no report for today: alert", sent[0]?.startsWith("Kotak: tonight's scan did not write a report for 2026-12-22 - the latest is from 2026-12-21."), true);
await tickAt("2026-12-22T21:45:00");
check("checked once a night", sent.length, 1);

sent.length = 0;
report = { basedOn: "2026-12-23", computedFor: "2026-12-24", stats: { qualified: 30, oiLevelsFound: 0, failed: ["X"] } };
await tickAt("2026-12-23T21:30:00");
check("a report with no OI levels: alert",
  sent[0], "Kotak: tonight's scan found 0 OI levels (30 stocks qualified, 1 failed). Kotak's OI quotes may have failed; check the app log for [eod].");

sent.length = 0;
report = { basedOn: "2026-12-24", computedFor: "2026-12-28", stats: { qualified: 31, oiLevelsFound: 190, failed: [] } };
await tickAt("2026-12-24T21:30:00");
check("a good report: nothing sent", sent.length, 0);

// ---- a holiday (Christmas) is quiet
feed.state = { ...feed.state, status: "stopped" };
await tickAt("2026-12-25T09:10:00");
await tickAt("2026-12-25T10:00:00");
await tickAt("2026-12-25T10:05:00");
await tickAt("2026-12-25T21:30:00");
check("25 Dec (NSE holiday): no ready message, no feed alert, no scan check", sent.length, 0);

// ---- levels not for today, a scan stuck past 23:00
feed.state = { ...feed.state, status: "live" };
report = { basedOn: "2026-12-24", computedFor: "2026-12-25", stats: { qualified: 31, oiLevelsFound: 190, failed: [] } };
await tickAt("2026-12-28T09:10:00");
check("ready message flags levels that are not for today", sent[0]?.includes("for 2026-12-25 - NOT today (2026-12-28)"), true);
sent.length = 0;
scanRunning = true;
await tickAt("2026-12-28T21:30:00");
await tickAt("2026-12-28T22:59:00");
check("scan still running before 23:00: still waiting", sent.length, 0);
await tickAt("2026-12-28T23:00:00");
check("still running at 23:00: alert", sent[0], "Kotak: tonight's scan is still running at 23:00 IST. Check the app log for [eod].");

// ---- a failing part does not stop the other checks
sent.length = 0;
monitor.kotakMonitorDeps.engines = async () => { throw new Error("engine registry broken"); };
feed.state = { ...feed.state, status: "reconnecting" };
await tickAt("2026-12-29T09:10:00");
check("a broken engine read still sends the ready message", [sent.length, sent[0]?.includes("Strategies: none running.")], [1, true]);

monitor.resetKotakMonitor();
rmSync(runtime, { recursive: true, force: true });
if (failed.length) console.log(failed.map((f) => `FAIL ${f}`).join("\n"));
console.log(`${passed} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
