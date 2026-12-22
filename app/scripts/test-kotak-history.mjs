// Kotak's candle history (Stage 2): spans, Kotak's timestamps, the error shape, the request,
// and the Kite comparison's arithmetic - against a fake Kotak, no network.
//
//   node scripts/test-kotak-history.mjs
import { mkdtempSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

process.env.KITE_RUNTIME_DIR = mkdtempSync(path.join(os.tmpdir(), "kotak-hist-"));
process.env.KOTAK_CONSUMER_KEY = "consumer-key-xyz";
Object.assign(process.env, { KOTAK_MOBILE: "9876543210", KOTAK_UCC: "ABC12", KOTAK_MPIN: "654321", KOTAK_TOTP_SECRET: "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ" });

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const h = await jiti.import(path.join(src, "lib/kotak/history.ts"));
const http = await jiti.import(path.join(src, "lib/kotak/http.ts"));
const cmp = await jiti.import(path.join(src, "lib/kotak/historyCompare.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}

const now = Date.parse("2026-12-22T10:30:00Z"); // 16:00 IST
check("a year of daily: three spans of at most 180 days, no gaps",
  h.spans(now - 365 * 86_400_000, now, "D"), [["2025-12-22", "2026-06-19"], ["2026-06-20", "2026-12-16"], ["2026-12-17", "2026-12-22"]]);
check("a week of 5-minute: one span", h.spans(now - 7 * 86_400_000, now, "5min"), [["2026-12-15", "2026-12-22"]]);
check("Kotak's +0530 offset parses", h.parseStamp("2026-08-20T09:15:00+0530"), Date.parse("2026-08-20T03:45:00Z"));
check("garbage stamp", Number.isNaN(h.parseStamp("yesterday")), true);
check("rows -> candles, bad rows dropped", h.toCandles([
  ["2026-08-20T09:15:00+0530", 12009.9, 12019.35, 12001.25, 12001.5, 163275, 0],
  ["2026-08-20T09:20:00+0530", 0, 0, 0, 0, 0],
  ["bad", 1, 1, 1, 1, 1],
  "x",
]), [{ t: Date.parse("2026-08-20T03:45:00Z"), o: 12009.9, h: 12019.35, l: 12001.25, c: 12001.5, v: 163275 }]);
check("url: pipe kept, interval and dates", h.historyUrl("https://e22", "nse_cm|2885", "2026-12-15", "2026-12-22", "5min"),
  "https://e22/market-data/1.0/historical/details?neosymbol=nse_cm|2885&fromdate=2026-12-15&todate=2026-12-22&interval=5min");
{
  const e = http.kotakFailure(200, { status: "ERROR", fault: { code: 400, message: "Invalid interval value" } });
  check("history error shape is a failure, with its words and code", [e?.kind, e?.message, e?.code], ["rejected", "Invalid interval value", "400"]);
  check("a success is not", http.kotakFailure(200, { status: "success", interval: "D", data: { candles: [] } }), null);
}

// kotakCandles against a fake Kotak: three spans joined, No Data skipped, header.
{
  const calls = [];
  http.kotakHttp.fetch = async (url, init) => {
    calls.push({ url, headers: init.headers });
    const from = new URL(url.replace("|", "%7C")).searchParams.get("fromdate");
    if (from === "2026-06-20") return new Response(JSON.stringify({ stCode: 5203, errMsg: "No Data", stat: "Not_Ok" }));
    const rows = [[`${from}T00:00:00+0530`, 10, 11, 9, 10.5, 100]];
    return new Response(JSON.stringify({ status: "success", interval: "D", data: { candles: rows } }));
  };
  h.kotakHistoryGate.minGapMs = 0;
  const session = { baseUrl: "https://e22" };
  const candles = await h.kotakCandles(session, "nse_cm|2885", "D", now - 365 * 86_400_000, now);
  check("three requests, consumer key only", [calls.length, calls[0].headers.Authorization, calls[0].headers.Auth], [3, "consumer-key-xyz", undefined]);
  check("No Data span skipped, the rest joined oldest first", candles.map((c) => new Date(c.t + 19_800_000).toISOString().slice(0, 10)),
    ["2025-12-22", "2026-12-17"]);
}

// The comparison.
{
  const ist = (s) => Date.parse(`${s}+05:30`);
  const c = (t, o, hh, l, cl, v) => ({ t, o, h: hh, l, c: cl, v });
  const daily = cmp.emptyCompare();
  cmp.compareSeries(daily, "RELIANCE",
    [c(ist("2026-12-18T00:00:00"), 10, 11, 9, 10.5, 100), c(ist("2026-12-19T00:00:00"), 10, 11, 9, 10.5, 100), c(ist("2026-12-22T00:00:00"), 1, 1, 1, 1, 1)],
    [c(ist("2026-12-18T00:00:00"), 10, 11, 9, 10.5, 100.5), c(ist("2026-12-19T00:00:00"), 10, 11.2, 9, 10.5, 300), c(ist("2026-12-22T00:00:00"), 2, 2, 2, 2, 2)],
    "day", ist("2026-12-22T11:00:00"));
  check("daily: today's forming candle left out; one same, one high differs",
    [daily.matched, daily.ohlcSame, daily.closeSame, daily.volumeSame, daily.worst.map((w) => w.at)], [2, 1, 2, 1, ["2026-12-19"]]);

  const five = cmp.emptyCompare();
  const k = [c(ist("2026-12-19T09:15:00"), 1, 2, 1, 1.5, 1), c(ist("2026-12-19T09:20:00"), 1.5, 2, 1, 1.8, 1)];
  const endStamped = [c(ist("2026-12-19T09:20:00"), 1, 2, 1, 1.5, 1), c(ist("2026-12-19T09:25:00"), 1.5, 2, 1, 1.8, 1)];
  cmp.compareSeries(five, "X", k, endStamped, "5min", ist("2026-12-22T11:00:00"));
  check("5-min stamped at the end shows up as matches at -5 min", five.shiftedMatches, { minus5: 2, plus5: 0 });
}

if (failed.length) console.log(failed.map((f) => `FAIL ${f}`).join("\n"));
console.log(`${passed} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
