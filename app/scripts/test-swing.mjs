// The Swing section (2026-12-30): the range and the cross, the volume profile, the news filter, when
// a scan is due, and a whole scan against stand-ins. No network, no database.
//
//   node scripts/test-swing.mjs
import { mkdtempSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

process.env.KITE_RUNTIME_DIR = mkdtempSync(path.join(os.tmpdir(), "swing-"));
delete process.env.MONGO_CONNECTION_STRING;
delete process.env.MARKET_DATA;

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const setup = await jiti.import(path.join(src, "lib/swing/setup.ts"));
const news = await jiti.import(path.join(src, "lib/swing/news.ts"));
const service = await jiti.import(path.join(src, "lib/swing/service.ts"));
const live = await jiti.import(path.join(src, "lib/liveStart.ts"));
const { fibPivots } = await jiti.import(path.join(src, "lib/eod/pivots.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}
const ist = (day, time = "00:00") => Date.parse(`${day}T${time}:00+05:30`);

// ------------------------------------------------------------ stand-in prices

/** Weekdays ending on `last`, oldest first. */
function weekdays(last, count) {
  const out = [];
  for (let t = Date.parse(`${last}T00:00:00Z`); out.length < count; t -= 86_400_000) {
    const d = new Date(t);
    if (d.getUTCDay() % 6 !== 0) out.unshift(d.toISOString().slice(0, 10));
  }
  return out;
}
/** 25 candles a session; `close(s, k)` is the close of candle k of the session s from the end. */
function candles(days, close) {
  return days.flatMap((day, i) => Array.from({ length: 25 }, (_, k) => {
    const c = close(days.length - 1 - i, k);
    return { t: ist(day, "09:15") + k * 900_000, o: c, h: c + 0.2, l: c - 0.2, c, v: 1000 };
  }));
}
const flat = () => ({ p: 100, r1: 102, r2: 104, r3: 106, s1: 98, s2: 96, s3: 94 });
const DAYS = weekdays("2026-12-23", 30);
// Drifts down inside the range, then up from candle `turn` of the session `ago` sessions back.
const turning = (ago, turn = 0) => (s, k) => {
  const since = (ago - s) * 25 + k - turn;
  if (since < 0) return 101 - 1.5 * Math.min(1, (25 * (29 - s) + k) / 700);
  return Math.min(102.5, 99.5 + since * 0.1);
};

// ------------------------------------------------------------ the setup

{
  const now = setup.readSetup(candles(DAYS, turning(0)), flat);
  check("crossed today inside the range: on the list", [now.inRange, now.fresh?.session, now.crosses.length], [true, 29, 1]);
  check("the range runs from the first candle, the profile from 10 sessions back", [now.rangeFrom, now.rangeSessions, now.fresh.profileFrom], [0, 30, 500]);
  check("crossed 2 sessions ago: still on", setup.readSetup(candles(DAYS, turning(2)), flat).fresh?.session, 27);
  const old = setup.readSetup(candles(DAYS, turning(3)), flat);
  check("crossed 3 sessions ago: off, though still in the range", [old.fresh, old.inRange, old.crosses.length], [null, true, 1]);
}
{
  const broke = candles(DAYS, turning(1));
  broke[broke.length - 1].c = 104.5;
  check("a close over R2 after the cross takes it off", [setup.readSetup(broke, flat).fresh, setup.readSetup(broke, flat).inRange], [null, false]);
  const wick = candles(DAYS, turning(1));
  wick[wick.length - 3].h = 110;
  wick[wick.length - 3].l = 90;
  check("a wick outside does not", setup.readSetup(wick, flat).fresh != null, true);
}
{
  // Outside until the end of the session `out` back: in the range for `out` sessions.
  const since = (out) => candles(DAYS, (s, k) => (s >= out ? 97 : turning(0)(s, k)));
  const five = setup.readSetup(since(5), flat), four = setup.readSetup(since(4), flat);
  check("5 sessions in the range are enough, 4 are not", [five.inRange, five.rangeSessions, four.inRange, four.rangeSessions, four.fresh], [true, 5, false, 4, null]);
}
{
  const back = candles(DAYS, turning(1));
  for (const c of back.slice(-24)) c.c = 98.2;
  check("back under the 144 EMA: off", setup.readSetup(back, flat).fresh, null);
  check("no pivots (first week): outside", setup.readSetup(candles(DAYS, turning(0)), () => null).inRange, false);
  const few = setup.readSetup(candles(DAYS.slice(-5), turning(0)), flat);
  check("too few candles for the 144 EMA: no cross", few.crosses, []);
  const split = candles(DAYS, (s, k) => (s > 3 ? 2 : 1) * turning(0)(s, k));
  check("an unadjusted split restarts the averages and the range", [setup.readSetup(split, flat).crosses, setup.readSetup(split, flat).rangeSessions], [[], 4]);
}
{
  const day = (d, h, l, c) => ({ t: ist(d), o: c, h, l, c, v: 1 });
  const pivots = setup.weeklyPivots([day("2026-12-07", 110, 95, 100), day("2026-12-09", 120, 100, 118), day("2026-12-11", 119, 90, 105), day("2026-12-14", 130, 128, 129)]);
  check("a week's pivots come from the week before: its high, low and last close",
    [pivots("2026-12-14"), pivots("2026-12-18")], [fibPivots(120, 90, 105), fibPivots(120, 90, 105)]);
  check("after a week with no trading, the last week that traded", pivots("2026-12-28"), fibPivots(130, 128, 129));
  check("none before the first week", pivots("2026-12-09"), null);
}
{
  const bar = (l, h, v) => ({ l, h, v });
  check("most traded: the middle of the heaviest of 24 rows", setup.mostTradedPrice([bar(100, 124, 24), bar(110.2, 110.8, 50)], 100), 110.5);
  check("equal rows: the one nearer the price", setup.mostTradedPrice([bar(100, 100, 5), bar(124, 124, 5)], 120), 123.5);
  check("one price, or no volume", [setup.mostTradedPrice([bar(5, 5, 3)], 5), setup.mostTradedPrice([bar(5, 6, 0)], 5)], [5, null]);
  check("stop: second pivot under the price", [setup.stopUnder(flat(), 100), setup.stopUnder(flat(), 101), setup.stopUnder(flat(), 95)],
    [{ name: "S2", price: 96 }, { name: "S1", price: 98 }, null]);
}

// ------------------------------------------------------------ news

{
  const now = Date.parse("2026-12-29T12:00:00Z");
  const item = (title, source, when = "Tue, 29 Dec 2026 04:40:15 GMT", link = `https://news.google.com/${encodeURIComponent(title)}`) =>
    `<item><title>${title} - ${source}</title><link>${link}</link><pubDate>${when}</pubDate><source url="https://x">${source}</source></item>`;
  const titles = (names, ...items) => news.readNews(`<rss>${items.join("")}</rss>`, names, now).map((n) => n.title);
  check("the source is cut from the title and entities are read",
    news.readNews(item("L&amp;T wins &#8377;500 crore order", "Mint"), ["L&T"], now)[0],
    { title: "L&T wins ₹500 crore order", source: "Mint", url: "https://news.google.com/L%26amp%3BT%20wins%20%26%238377%3B500%20crore%20order", at: Date.parse("2026-12-29T04:40:15Z") });
  check("newest first; repeats, other companies and old stories left out",
    titles(["Tata Steel"], item("Tata Steel up", "A", "Mon, 28 Dec 2026 04:00:00 GMT"), item("Tata Steel wins order", "B"), item("TATA STEEL up!", "C", "Sun, 27 Dec 2026 04:00:00 GMT"),
      item("JSW Steel up", "D"), item("Tata Steel old", "E", "Mon, 21 Dec 2026 04:00:00 GMT")), ["Tata Steel wins order", "Tata Steel up"]);
  check("capital names are matched as written", titles(["SAIL"], item("SAIL output rises", "A"), item("Boats sail to Goa", "B")), ["SAIL output rises"]);
  check("NMDC Steel is not NMDC", titles(["NMDC"], item("NMDC Steel wins order", "A"), item("NMDC lifts output", "B")), ["NMDC lifts output"]);
  check("look-alikes", [titles(["SBI"], item("SBI Life premium up", "A"), item("SBI cuts rates", "B")), titles(["Bank of India"], item("State Bank of India cuts rates", "A"), item("Bank of India Q3 profit up", "B"))],
    [["SBI cuts rates"], ["Bank of India Q3 profit up"]]);
  check("price pages and foreign listings are not news",
    titles(["REC share", "Hitachi Energy"], item("REC Share Price - Live NSE: RECLTD Stock Price &amp; Chart", "A"), item("Hitachi Energy (NYSE: XX) jumps", "B"), item("REC share price jumps 5% on results", "C")), ["REC share price jumps 5% on results"]);
  check("only https links", titles(["Tata Steel"], item("Tata Steel x", "A", undefined, "javascript:alert(1)")), []);
  check("names", [news.pressNames("KALYANKJIL", "Kalyan Jewellers India Ltd."), news.pressNames("COALINDIA", "Coal India Ltd."), news.pressNames("UNIONBANK", "Union Bank of India"), news.pressNames("TATAPOWER", "Tata Power Co. Ltd."), news.pressNames("LT", "x")],
    [["Kalyan Jewellers"], ["Coal India"], ["Union Bank of India"], ["Tata Power"], ["Larsen & Toubro", "L&T"]]);
  const query = new URL(news.newsUrl("M&M", "Mahindra & Mahindra Ltd.")).searchParams.get("q");
  check("an & in a name survives the address", query, '("M&M" OR "Mahindra & Mahindra") (share OR shares OR stock) when:7d');
}

// ------------------------------------------------------------ when a scan is due

{
  const label = (ms) => new Date(ms + 19_800_000).toISOString().slice(0, 16);
  const at = (day, time) => label(service.latestClose(ist(day, time)));
  check("the close to read up to", [
    at("2026-12-23", "09:30"), at("2026-12-23", "09:31"), at("2026-12-23", "11:14"), at("2026-12-23", "15:46"), at("2026-12-23", "22:00"),
    at("2026-12-24", "08:45"), at("2026-12-26", "12:00"), at("2026-12-28", "09:00"),
  ], ["2026-12-22T15:45", "2026-12-23T09:30", "2026-12-23T11:00", "2026-12-23T15:45", "2026-12-23T15:45",
    "2026-12-23T15:45", "2026-12-24T15:45", "2026-12-24T15:45"]); // Friday the 25th is a holiday
}
{
  const t = 1_000_000_000;
  live.liveStartBegan(); live.liveStartBegan(); live.liveStartEnded(t);
  const one = live.liveStartBusy(t + 3_600_000);
  live.liveStartEnded(t);
  check("the live start: busy while any run is on, and for 3 minutes after", [one, live.liveStartBusy(t + 179_000), live.liveStartBusy(t + 180_000)], [true, true, false]);
}

// ------------------------------------------------------------ a whole scan

{
  const sectors = ["Metals", "Autos", "Power", "Realty", "Pharma", "Textiles"];
  const chain = (to) => {
    const dates = weekdays(to, 40);
    const line = (slope) => dates.map((date, i) => ({ date, level: 1000 + slope * i, changePct: 0, priced: 8, members: 8, advances: 4, declines: 4, above50: null, above200: null, turnover: 10 }));
    // Metals strongest ... Textiles weakest.
    return { meta: { to }, dates, sectors: { "Nifty 200": line(1), ...Object.fromEntries(sectors.map((name, i) => [name, line(6 - i)])) } };
  };
  const companies = sectors.flatMap((sector) => ["A", "B", "C"].map((x) => ({ symbol: `${sector.slice(0, 3).toUpperCase()}${x}`, name: `${sector} ${x} Ltd.`, sector })));
  const day = weekdays("2026-12-23", 30);
  const shape = { METB: turning(0), META: turning(1), POWA: turning(2), TEXA: turning(0), AUTA: turning(5) };
  let now = ist("2026-12-23", "15:46");
  let seriesTo = "2026-12-22", busy = false, ready = true, broken = new Set(), newsDown = false;
  const saved = [], asked = { candles: 0, minutes: 0, news: 0, daily: 0, ready: 0 };
  Object.assign(service.swingDeps, {
    now: () => now,
    ready: async () => { asked.ready += 1; return ready; },
    busy: () => busy,
    sleep: async () => { busy = false; },
    companies: async () => companies,
    series: async () => chain(seriesTo),
    candles: async (s) => { asked.candles += 1; if (broken.has(s)) throw new Error("no data"); return candles(day, shape[s] ?? (() => 100)); },
    daily: async () => { asked.daily += 1; return weekdays("2026-12-23", 60).map((d) => ({ t: ist(d), o: 100, h: 104, l: 96, c: 100, v: 1 })); },
    minutes: async (s) => { asked.minutes += 1; return candles(day, shape[s]); },
    news: async (s) => { asked.news += 1; if (newsDown) throw new Error("503"); return [{ title: `${s} news`, source: "X", url: "https://x", at: now }]; },
    save: async (d) => { saved.push(structuredClone(d)); },
    load: async () => null,
  });
  const reply = () => service.swingReply();
  const names = () => reply().day?.list.sectors.map((s) => [s.sector, s.stocks.map((x) => x.symbol)]);

  service.resetSwing();
  busy = true;
  await service.swingTick();
  check("nothing is read while the live desk is starting", [asked.candles, asked.ready], [0, 0]);
  busy = false;

  ready = false;
  await service.swingTick();
  await service.swingTick();
  check("no session: says so, and asks again only after 5 minutes", [reply().detail, asked.ready, asked.candles], ["Sign in to Kite first", 1, 0]);
  ready = true;
  now += 5 * 60_000;

  await service.swingTick();
  check("top 5 sectors in order, newest cross first, the 6th sector left out", names(),
    [["Metals", ["METB", "META"]], ["Autos", []], ["Power", ["POWA"]], ["Realty", []], ["Pharma", []]]);
  check("only the 5 sectors' stocks are read; 1-minute candles and news only for the list", [asked.candles, asked.daily, asked.minutes, asked.news], [15, 15, 3, 3]);
  const metals = reply().day.list.sectors[0], stock = metals.stocks[1];
  check("a sector's line", [metals.place, metals.read, metals.inRange, metals.returnPct.toFixed(2)], [1, 3, 3, ((1234 / 1108 - 1) * 100).toFixed(2)]);
  check("a stock's facts", [stock.symbol, stock.crossedSessionsAgo, stock.low.toFixed(3), stock.high.toFixed(3), stock.stop?.name, stock.news.length, stock.newsFailed],
    ["META", 1, (100 - 0.382 * 8).toFixed(3), (100 + 0.618 * 8).toFixed(3), stock.mostTraded > 100 ? "S1" : "S2", 1, false]);
  check("stored under the day", [saved.length, saved[0].day, saved[0].seen.map((s) => s.symbol)], [1, "2026-12-23", ["METB", "META", "POWA"]]);

  await service.swingTick();
  check("the same candle is not read twice", asked.candles, 15);

  // Next morning, before the open: a new ranking makes a new list, yesterday's record stays.
  now = ist("2026-12-24", "08:50");
  seriesTo = "2026-12-23";
  await service.swingTick();
  check("a new sector ranking: read again, not stored over yesterday", [asked.candles, saved.length, asked.minutes], [30, 1, 3]);

  // 09:31: today's first candle. META is gone from the list later in the day.
  now = ist("2026-12-24", "09:31");
  day.push("2026-12-24");
  day.shift();
  Object.assign(shape, { METB: turning(1), META: turning(2), POWA: turning(3), POWB: turning(1) });
  newsDown = true;
  await service.swingTick();
  const first = saved.at(-1);
  check("today's list starts its own record", [first.day, first.seen.map((s) => s.symbol), first.list.asOf === ist("2026-12-24", "09:30")],
    ["2026-12-24", ["METB", "META", "POWB"], true]);
  check("news that fails says so; headlines under an hour old are kept", first.list.sectors.flatMap((s) => s.stocks.map((x) => [x.symbol, x.newsFailed, x.news.length])),
    [["METB", false, 1], ["META", false, 1], ["POWB", true, 0]]);
  shape.META = () => 100;
  now = ist("2026-12-24", "09:46");
  await service.swingTick();
  check("a stock that leaves keeps its line in the day's record", [saved.at(-1).seen.some((s) => s.symbol === "META" && s.lastSeenAt === ist("2026-12-24", "09:30")), names()[0][1].includes("META")], [true, false]);

  broken = new Set(companies.map((c) => c.symbol));
  now = ist("2026-12-24", "10:01");
  const before = names();
  await service.swingTick();
  check("a failed scan keeps the last list and says why", [names(), reply().detail], [before, "Last scan failed: only 0 of 15 stocks could be read"]);
  broken = new Set(["AUTB"]);
  now += 5 * 60_000;
  await service.swingTick();
  check("one unread stock is named, the rest is shown", [reply().detail, reply().day.list.unread], [null, ["AUTB"]]);
  service.resetSwing();
}

if (failed.length) console.log(`\nFAILED\n  ${failed.join("\n  ")}`);
console.log(`\n${passed} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
