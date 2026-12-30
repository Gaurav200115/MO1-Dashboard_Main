// The Swing section (2026-12-30): the range and the cross, the volume profile, the news filter, the
// record of what became of a stock, when a scan is due, and whole scans against stand-ins. No network,
// no database.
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
const record = await jiti.import(path.join(src, "lib/swing/record.ts"));
const { chooseSectors, isWeak } = await jiti.import(path.join(src, "lib/swing/sectors.ts"));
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

// ------------------------------------------------------------ the record

{
  const day = weekdays("2027-01-22", 12), T0 = ist(day[0], "09:30");
  const bar = (d, time, o, h, l, c) => ({ t: ist(day[d], time), o, h, l, c, v: 1 });
  const start = (more = {}) => record.newPick({ symbol: "AAA", name: "A", sector: "Metals", place: 1, weekPct: 1, noTrade: false, startedAt: T0, start: 100, stop: { name: "S1", price: 98 }, facts: null, ...more });
  const base = bar(0, "09:15", 99, 120, 90, 100); // the candle whose close is the start: its own high and low do not count
  const run = (...bars) => record.follow(start(), [base, ...bars], bars.at(-1).t + 900_000);
  const sold = (p) => p.sold && [p.sold.why, p.sold.price, new Date(p.sold.at + 19_800_000).toISOString().slice(5, 16)];
  const on = (d, hhmm) => `${day[d].slice(5)}T${hhmm}`;

  const held = run(bar(0, "09:30", 100, 103.9, 98.1, 103));
  check("under 2R the stop stays", [held.sold, held.stopNow, held.high.price, held.low.price, held.last.price], [null, 98, 103.9, 98.1, 103]);
  check("the first day's row is that whole day", held.days, [{ day: day[0], o: 99, h: 120, l: 90, c: 103 }]);
  check("the stop: at its price, or at the open when that is lower",
    [sold(run(bar(0, "09:30", 100, 101, 98, 99))), sold(run(bar(1, "09:15", 97, 99, 96, 98)))], [["stop", 98, on(0, "09:45")], ["stop", 97, on(1, "09:30")]]);
  check("2R: the stop goes to 1.5R, 3R: to 2.5R, and it never comes down",
    [run(bar(0, "09:30", 100, 104, 100, 103.5)).stopNow, run(bar(0, "09:30", 100, 107.9, 100, 107)).stopNow, run(bar(0, "09:30", 100, 107.9, 100, 107), bar(0, "09:45", 107, 107, 106, 106)).stopNow], [103, 105, 105]);
  check("a raised stop counts from the next candle", [run(bar(0, "09:30", 100, 104, 99, 103.5)).sold, sold(run(bar(0, "09:30", 100, 104, 99, 103.5), bar(0, "09:45", 103.5, 103.6, 102, 102)))],
    [null, ["raised-stop", 103, on(0, "10:00")]]);
  check("a candle that reaches both the stop and 2R is a stop", sold(run(bar(0, "09:30", 100, 105, 97, 104))), ["stop", 98, on(0, "09:45")]);
  const after = run(bar(0, "09:30", 100, 101, 97, 99), bar(1, "09:15", 99, 110, 99, 109));
  check("after a sale the prices are still followed", [sold(after)[0], after.high.price, after.last.price, after.days.length, after.done], ["stop", 110, 109, 2, false]);

  const daily = Array.from({ length: 12 }, (_, d) => [bar(d, "09:30", 100, 101, 99, 100 + d / 10), bar(d, "15:00", 100, 101, 99, 100.5 + d / 10), bar(d, "15:15", 100, 101, 95, 96)]).flat();
  const calm = daily.map((c) => (ist(day[9], "15:15") === c.t ? c : { ...c, l: 99 }));
  const ten = record.follow(start(), [base, ...calm], ist(day[11], "15:45"));
  check("out at 15:15 on the 10th day, the first day being day 1; nothing is read after it", [sold(ten), ten.days.length, ten.done, ten.last.price], [["time", 101.4, on(9, "15:15")], 10, true, 96]);
  const upTo = (d, time) => record.follow(start(), [base, ...calm.filter((c) => c.t + 900_000 <= ist(day[d], time))], ist(day[d], time));
  check("the 10th day is over at its close, not before", [upTo(9, "15:15").sold, upTo(9, "15:30").done, upTo(9, "15:45").done], [null, false, true]);
  check("following again from the stored record changes nothing", record.follow(ten, [base, ...calm], ist(day[11], "15:45")), ten);

  const split = [base, bar(0, "09:30", 100, 101, 99, 100), bar(1, "09:15", 50, 51, 49.5, 50)];
  check("a split Kite has not adjusted ends it at the price before", sold(record.follow(start(), split, ist(day[1], "09:30"))), ["price-jump", 100, on(0, "09:45")]);
  const half = split.map((c, i) => (i === 2 ? c : { ...c, o: c.o / 2, h: c.h / 2, l: c.l / 2, c: c.c / 2 }));
  const adjusted = record.follow(start(), half, ist(day[1], "09:30"));
  check("once adjusted, the record goes on at the scale it began in", [adjusted.sold, adjusted.last.price, adjusted.days[1].h], [null, 100, 102]);

  check("weak is under zero; unknown is not weak", [-0.01, 0, 1, null].map(isWeak), [true, false, false, false]);

  const seen = { symbol: "AAA", sector: "Metals", place: 1, firstSeenAt: T0 + 3_600_000, firstClose: 101, lastSeenAt: 0, lastClose: 0 };
  const card = (crossedAt) => ({ symbol: "AAA", close: 105, crossedAt });
  const asOf = T0 + 7_200_000;
  const next = (stock, noTrade, ...picks) => record.nextStart(seen, stock, noTrade, picks, asOf);
  const ended = (more) => ({ ...start(more), sold: { at: T0 + 5_400_000, price: 98, why: "stop" } });
  const first = { at: T0 + 3_600_000, price: 101 }, now = { at: asOf, price: 105 };
  check("a record starts at the first price on the list, also for a stock that has left it", [next(card(0), false), next(null, false)], [first, first]);
  check("not while it is on record, nor again for the same cross", [next(card(0), false, start()), next(card(0), false, ended())], [null, null]);
  check("again after a sale and a new cross, at the price then", next(card(T0 + 1), false, ended()), now);
  check("No trade, then its sector turns up: a second record; the other way round: none",
    [next(card(0), false, start({ noTrade: true })), next(card(0), true, start()), next(card(0), true, start({ noTrade: true }))], [first, null, null]);
  check("the two have their own names", [start().id, start({ noTrade: true }).id], [`AAA:${T0}`, `AAA:${T0}:no-trade`]);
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
  const stored = new Map();
  let recordDown = false;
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
    loadPicks: async () => { if (recordDown) throw new Error("down"); return structuredClone([...stored.values()]); },
    savePicks: async (list) => { for (const p of list) stored.set(p.id, structuredClone(p)); },
  });
  const onRecord = () => [...stored.values()].map((p) => [p.symbol, p.start, p.noTrade]);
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
  check("a sector's line", [metals.place, metals.read, metals.inRange, metals.returnPct.toFixed(2)], [1, 3, 3, ((1222 / 1096 - 1) * 100).toFixed(2)]); // to Friday the 18th
  check("a stock's facts", [stock.symbol, stock.crossedSessionsAgo, stock.low.toFixed(3), stock.high.toFixed(3), stock.stop?.name, stock.news.length, stock.newsFailed],
    ["META", 1, (100 - 0.382 * 8).toFixed(3), (100 + 0.618 * 8).toFixed(3), "S1", 1, false]);
  check("the sector's week is on the list; all five are up", reply().day.list.sectors.map((s) => [s.weekPct > 0, s.noTrade, s.improving]), Array(5).fill([true, false, false]));
  check("each listed stock is on record from its first price, with its card and its stop", [...stored.values()].map((p) => [p.symbol, p.start === p.facts.close, p.stop, p.place]),
    ["METB", "META", "POWA"].map((s) => { const x = reply().day.list.sectors.flatMap((q) => q.stocks).find((q) => q.symbol === s); return [s, true, x.stop, s === "POWA" ? 3 : 1]; }));
  check("stored under the day", [saved.length, saved[0].day, saved[0].seen.map((s) => s.symbol)], [1, "2026-12-23", ["METB", "META", "POWA"]]);

  await service.swingTick();
  check("the same candle is not read twice", asked.candles, 15);
  const before23 = onRecord();

  // That night the sectors are ranked on the day's own close: a new list, but the day's record stays.
  now = ist("2026-12-23", "21:30");
  seriesTo = "2026-12-23";
  Object.assign(shape, { REAA: turning(0) });
  await service.swingTick();
  check("the night's ranking: the page moves on, the day's record does not", [names()[3], saved.length, onRecord()], [["Realty", ["REAA"]], 1, before23]);
  delete shape.REAA;
  service.resetSwing();
  Object.assign(asked, { candles: 15, minutes: 3, news: 3 });
  service.swingDeps.load = async () => saved.at(-1);

  // Next morning, before the open, after a restart: the same.
  now = ist("2026-12-24", "08:50");
  seriesTo = "2026-12-23";
  await service.swingTick();
  check("a new sector ranking: read again, not stored over yesterday", [asked.candles, saved.length, asked.minutes], [30, 1, 6]);
  check("and no record starts before the day's first candle", onRecord(), before23);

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
  check("a new stock joins the record; the others are not started again", onRecord().map((p) => p[0]), ["METB", "META", "POWA", "POWB"]);
  check("the ones on record get a second day, also when they have left the list", [...stored.values()].map((p) => p.days.map((d) => d.day)),
    [...Array(3).fill(["2026-12-23", "2026-12-24"]), ["2026-12-24"]]);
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

  // A restart: the record is read back. Without it nothing starts, so nothing starts twice.
  service.resetSwing();
  const kept = onRecord();
  recordDown = true;
  Object.assign(shape, { AUTA: turning(1) });
  now = ist("2026-12-24", "10:16");
  await service.swingTick();
  check("the record cannot be read: the list is still made, no record starts", [names()[1][1], reply().detail, onRecord()], [["AUTA"], null, kept]);
  recordDown = false;
  now = ist("2026-12-24", "10:31");
  await service.swingTick();
  check("readable again: the stock starts at the first price it had on the list", [[...stored.values()].pop().symbol, [...stored.values()].pop().startedAt === ist("2026-12-24", "10:15"), stored.size], ["AUTA", true, kept.length + 1]);
  service.resetSwing();
}

// ------------------------------------------------------------ weakening and improving sectors

{
  // 180 sessions. Textiles fell behind for a long time, then came back fast; Pharma turned down this week.
  const names = ["Metals", "Autos", "Power", "Realty", "Pharma", "Textiles", "Media"];
  const dates = weekdays("2026-12-22", 180);
  const walk = (step) => { let level = 1000; return dates.map((date, i) => ({ date, level: (level += step(179 - i) + 0.3 * Math.sin(i)), changePct: 0, priced: 8, members: 8, advances: 4, declines: 4, above50: null, above200: null, turnover: 10 })); };
  const series = { meta: { to: "2026-12-22" }, dates, sectors: {
    "Nifty 200": walk(() => 1), Metals: walk(() => 4), Autos: walk(() => 3.5), Power: walk(() => 3), Realty: walk(() => 2.5), Pharma: walk((ago) => (ago < 5 ? -3 : 4)),
    Textiles: walk((ago) => (ago > 40 ? 1 : ago > 8 ? -3 : 1.5)), Media: walk((ago) => (ago > 60 ? 1 : -3)),
  } };
  const day = weekdays("2026-12-23", 30), stored = [];
  Object.assign(service.swingDeps, {
    now: () => ist("2026-12-23", "11:01"), ready: async () => true, busy: () => false,
    companies: async () => names.map((sector) => ({ symbol: sector.toUpperCase(), name: sector, sector })),
    series: async () => series,
    candles: async () => candles(day, turning(1)),
    daily: async () => weekdays("2026-12-23", 60).map((d) => ({ t: ist(d), o: 100, h: 104, l: 96, c: 100, v: 1 })),
    minutes: async () => candles(day, turning(1)), news: async () => [], save: async () => {}, load: async () => null,
    loadPicks: async () => [], savePicks: async (list) => { stored.push(...list); },
  });
  service.resetSwing();
  await service.swingTick();
  const list = service.swingReply().day.list.sectors;
  check("the top 5 by rank, then an improving sector from outside them; a lagging one is left out",
    list.map((s) => [s.place, s.sector, s.improving, s.noTrade]),
    [[1, "Metals", false, false], [2, "Autos", false, false], [3, "Power", false, false], [4, "Pharma", false, true], [5, "Realty", false, false], [6, "Textiles", true, false]]);
  check("the stock of a weakening sector is recorded as No trade", stored.map((p) => [p.symbol, p.noTrade]),
    [["METALS", false], ["AUTOS", false], ["POWER", false], ["PHARMA", true], ["REALTY", false], ["TEXTILES", false]]);

  // The choice: once a week, on the last close before the week the list is for.
  const cut = (to) => { const n = dates.filter((d) => d <= to); return { meta: { to }, dates: n, sectors: Object.fromEntries(Object.entries(series.sectors).map(([k, bars]) => [k, bars.filter((b) => b.date <= to)])) }; };
  const on = (day, to) => { const c = chooseSectors(cut(to), day); return c && [c.chosenOn, c.checkedOn]; };
  check("chosen on Friday's close for Monday to Friday, checked on last night's", [on("2026-12-14", "2026-12-11"), on("2026-12-16", "2026-12-15"), on("2026-12-18", "2026-12-17")],
    [["2026-12-11", "2026-12-11"], ["2026-12-11", "2026-12-15"], ["2026-12-11", "2026-12-17"]]);
  check("on Friday night, once its close is in, the next week's", [on("2026-12-18", "2026-12-18"), on("2026-12-16", "2026-12-16")], [["2026-12-18", "2026-12-18"], ["2026-12-11", "2026-12-16"]]);
  check("Friday missing in the index: the last close there is", on("2026-12-21", "2026-12-17"), ["2026-12-17", "2026-12-17"]);
  check("no session before the week: no choice", chooseSectors({ ...cut("2026-12-15"), dates: ["2026-12-14", "2026-12-15"] }, "2026-12-16"), null);
  {
    const longer = [...dates, "2026-12-23", "2026-12-24"]; // Friday the 25th is a holiday
    const bars = (b) => [...b, ...longer.slice(-2).map((date) => ({ ...b.at(-1), date }))];
    const holiday = { meta: { to: "2026-12-24" }, dates: longer, sectors: Object.fromEntries(Object.entries(series.sectors).map(([k, b]) => [k, bars(b)])) };
    check("a Friday holiday: Thursday's close, from Thursday night on", ["2026-12-24", "2026-12-28"].map((d) => chooseSectors(holiday, d).chosenOn), ["2026-12-24", "2026-12-24"]);
  }
  {
    // Pharma falls from the 14th on: its place is kept for the week, the mark comes on the day it is lower than 5 sessions before.
    const week = ["2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"].map((to) => chooseSectors({ ...cut(to), sectors: { ...cut(to).sectors,
      Pharma: cut(to).sectors.Pharma.map((b) => ({ ...b, level: b.date < "2026-12-14" ? b.level : b.date === "2026-12-17" ? b.level * 1.2 : b.level * 0.97 })) } }, "2026-12-17" > to ? "2026-12-17" : "2026-12-18"));
    const pharma = week.map((c) => c.sectors.find((x) => x.sector === "Pharma"));
    check("in the week the places stay; No trade comes and goes with the closes", [new Set(week.map((c) => c.sectors.map((x) => [x.place, x.sector, x.returnPct]).join())).size, pharma.map((x) => x.noTrade)],
      [1, [false, true, true, true, false]]);
  }
  {
    const back = (i) => walk((ago) => (ago > 40 ? 1 : ago > 8 ? -3 + i * 0.1 : 1.5));
    const many = { ...series, sectors: { ...series.sectors, Paper: back(1), Chemicals: back(2), Services: back(3) } };
    const picked = chooseSectors(many, "2026-12-23").sectors;
    check("four improving sectors under the top 5: the best 3", [picked.length, picked.slice(5).map((x) => [x.place, x.sector, x.improving])],
      [8, [[6, "Services", true], [7, "Chemicals", true], [8, "Paper", true]]]);
  }

  // The first list after the sectors change: a stock seen earlier in the day in a sector that is out starts no record.
  service.resetSwing();
  stored.length = 0;
  const gone = { symbol: "MEDIA", sector: "Media", place: 2, firstSeenAt: ist("2026-12-23", "09:30"), firstClose: 100, lastSeenAt: ist("2026-12-23", "10:30"), lastClose: 100 };
  service.swingDeps.load = async () => ({ day: "2026-12-23", list: service.swingReply().day?.list, seen: [gone, { ...gone, symbol: "METALS", sector: "Metals" }] });
  await service.swingTick();
  check("a stock of a sector that is no longer chosen starts no record; one that is keeps its first price", [stored.some((p) => p.symbol === "MEDIA"), stored.find((p) => p.symbol === "METALS").startedAt === gone.firstSeenAt], [false, true]);
  service.resetSwing();
}

if (failed.length) console.log(`\nFAILED\n  ${failed.join("\n  ")}`);
console.log(`\n${passed} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
