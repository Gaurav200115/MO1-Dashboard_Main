// Kotak Neo Stage 0 modules (lib/kotak/*): TOTP, error shapes, scrip master parsing, quotes,
// session expiry, and the login flow against a fake Kotak.
//
//   node scripts/test-kotak-ts.mjs
//
// Fixture rows are real lines from Kotak's 2026-12-21 scrip master (public files).
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";

const runtime = mkdtempSync(path.join(os.tmpdir(), "kotak-test-"));
process.env.KITE_RUNTIME_DIR = runtime;
delete process.env.TELEGRAM_BOT_TOKEN;
delete process.env.TELEGRAM_CHAT_ID;
const FAKE = {
  KOTAK_CONSUMER_KEY: "consumer-key-xyz",
  KOTAK_MOBILE: "9876543210",
  KOTAK_UCC: "ABC12",
  KOTAK_MPIN: "654321",
  KOTAK_TOTP_SECRET: "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
};
Object.assign(process.env, FAKE);

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const jiti = createJiti(import.meta.url, { alias: { "@": src } });
const totpMod = await jiti.import(path.join(src, "lib/kotak/totp.ts"));
const configMod = await jiti.import(path.join(src, "lib/kotak/config.ts"));
const http = await jiti.import(path.join(src, "lib/kotak/http.ts"));
const inst = await jiti.import(path.join(src, "lib/kotak/instruments.ts"));
const quotes = await jiti.import(path.join(src, "lib/kotak/quotes.ts"));
const sess = await jiti.import(path.join(src, "lib/kotak/session.ts"));

let passed = 0;
const failed = [];
function check(name, got, want) {
  const g = JSON.stringify(got);
  const w = JSON.stringify(want);
  if (g === w) passed += 1;
  else failed.push(`${name}\n      got  ${g}\n      want ${w}`);
}

// ---- TOTP: RFC 6238 appendix B (SHA-1, seed "12345678901234567890") ----
{
  const seed = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ";
  check("rfc6238 t=59", totpMod.totp(seed, 59_000, 8), "94287082");
  check("rfc6238 t=1111111109", totpMod.totp(seed, 1_111_111_109_000, 8), "07081804");
  check("rfc6238 t=1234567890", totpMod.totp(seed, 1_234_567_890_000, 8), "89005924");
  check("rfc6238 t=2000000000", totpMod.totp(seed, 2_000_000_000_000, 8), "69279037");
  check("6 digits = last 6 of the 8", totpMod.totp(seed, 59_000), "287082");
  check("lower case, spaces, padding accepted", totpMod.totp("gezd gnbv gy3t qojq gezd gnbv gy3t qojq==", 59_000), "287082");
  check(
    "otpauth URI accepted",
    totpMod.totp(`otpauth://totp/Kotak:ABC12?secret=${seed}&issuer=Kotak`, 59_000),
    "287082"
  );
  let msg = "";
  try { totpMod.decodeSecret("ABC1XYZ"); } catch (e) { msg = e.message; }
  check("bad base32 refused without echoing the secret", msg.includes("ABC1") || msg.includes("XYZ"), false);
  check("bad base32 refused", msg.length > 0, true);
  check("seconds left at t=59", totpMod.secondsLeft(59_000), 1);
}

// ---- config ----
{
  check("mobile 10 digits -> +91", configMod.normaliseMobile("98765 43210"), "+919876543210");
  check("mobile 91 prefix -> +91", configMod.normaliseMobile("919876543210"), "+919876543210");
  check("mobile + kept", configMod.normaliseMobile("+919876543210"), "+919876543210");
  check("nothing missing", configMod.missingKotakKeys(), []);
  const saved = process.env.KOTAK_MPIN;
  delete process.env.KOTAK_MPIN;
  check("missing lists names only", configMod.missingKotakKeys(), ["KOTAK_MPIN"]);
  check("config null when one is missing", configMod.readKotakConfig(), null);
  process.env.KOTAK_MPIN = saved;
}

// ---- error shapes ----
{
  const f = http.kotakFailure;
  check("login data = success", f(200, { data: { token: "t" } }), null);
  check("quotes array = success", f(200, [{ ltp: "1" }]), null);
  check("order ok stCode 200 = success", f(200, { stat: "Ok", nOrdNo: "1", stCode: 200 }), null);
  check("client ip stCode 1000 = success", f(200, { data: [{ ip: "1.2.3.4" }], stCode: 1000 }), null);
  const kind = (s, b) => { const e = f(s, b); return e && [e.kind, e.message, e.code]; };
  check("docs login error", kind(401, { status: "error", message: "Invalid MPIN.", errorCode: "401" }), ["session", "Invalid MPIN.", "401"]);
  check("observed login error with HTTP 200", kind(200, { stCode: 401, errMsg: "Invalid MPIN", status: "failure" }), ["session", "Invalid MPIN", "401"]);
  check("validation error array", kind(400, { error: [{ code: "400", message: "Missing required field 'Mpin'" }] }), ["rejected", "Missing required field 'Mpin'", "400"]);
  check("Not_Ok data error", kind(200, { stat: "Not_Ok", emsg: "Invalid instrument/code", stCode: 1009 }), ["rejected", "Invalid instrument/code", "1009"]);
  check("100008 = session", kind(401, { stat: "Not_Ok", emsg: "unauthorized", stCode: 100008 })?.[0], "session");
  check("1037 = ip", kind(200, { stat: "Not_Ok", emsg: "session ip doesnt match with reqest ip", stCode: 1037 })?.[0], "ip");
  check("429 = rate", kind(429, { code: 429, error: "Rate limit exceeded", message: "too many request received" })?.[0], "rate");
  check("502 = server", kind(502, null)?.[0], "server");
  check("HTML on 200 = server", f(200, null, "<html>WAF</html>")?.kind, "server");
}

// ---- scrip master ----
const CM_HEADER =
  "pSymbol,pGroup,pExchSeg,pInstType,pSymbolName,pTrdSymbol,pOptionType,pScripRefKey,pISIN,pAssetCode,pSubGroup,pCombinedSymbol,pDesc,pAmcCode,pContractId,dTickSize ,lLotSize,lExpiryDate ,lMultiplier ,lPrecision,dStrikePrice;,pExchange,pInstName,pExpiryDate,pIssueDate,pMaturityDate,pListingDate,pNoDelStartDate,pNoDelEndDate,pBookClsStartDate,pBookClsEndDate,pRecordDate,pCreditRating,pReAdminDate,pExpulsionDate,pLocalUpdateTime,pDeliveryUnits,pPriceUnits,pLastTradingDate,pTenderPeridEndDate,pTenderPeridStartDate,pSellVarMargin,pBuyVarMargin,pInstrumentInfo,pRemarksText,pSegment,pNav,pNavDate,pMfAmt,pSipSecurity,pFaceValue,pTrdUnits,pExerciseStartDate,pExerciseEndDate,pElmMargin,pVarMargin,pTotProposedLimitValue,pScripBasePrice,pSettlementType,pCurrectionTime,iPermittedToTrade,iBoardLotQty ,iMaxOrderSize ,iLotSize,dOpenInterest ,dHighPriceRange ,dLowPriceRange ,dPriceNum   ,dGenDen,dGenNum,dPriceQuatation ,dIssuerate ,dPriceDen,dWarningQty ,dIssueCapital ,dExposureMargin ,dMinRedemptionQty ,lFreezeQty,surveillanceMessage,CASEligible,readableExpiryDate";
const FO_HEADER = CM_HEADER.replace(",surveillanceMessage", "");
const FO_ROWS = [
  "127081,XX,nse_fo,OPTSTK,INDHOTEL,INDHOTEL26DEC1000CE,CE,INDHOTEL29DEC261000.00CE,,1512,,,,,,5,1000,1483021800,-1,2,100000,NSE,OPTSTK,1483021800,1475193600,1483021800,1475193600,0,0,0,0,0,,0,0,1482079845,,,,,,,,,,FO,,,,,,,1482969600,1483021800,,,,95.0000,Physical,,0,1,30001.00,1000,847000,2095,5,1,1,1,0,0,1,0,1.42343e+09,1,0,30001,false,29-DEC-2026",
  "144259,XX,nse_fo,OPTSTK,RELIANCE,RELIANCE26DEC1300CE,CE,RELIANCE29DEC261300.00CE,,2885,,,,,,5,500,1483021800,-1,2,130000,NSE,OPTSTK,1483021800,1475193600,1483021800,1475193600,0,0,0,0,0,,0,0,1482079850,,,,,,,,,,FO,,,,,,,1482969600,1483021800,,,,365.0000,Physical,,0,1,20001.00,500,1.35765e+07,2365,5,1,1,1,0,0,1,0,1.35325e+10,1,0,20001,false,29-DEC-2026",
  "61975,XX,nse_fo,OPTIDX,NIFTY,NIFTY26DEC18400CE,CE,NIFTY29DEC2618400.00CE,,26000,,,,,,5,65,1483021800,-1,2,1.84e+06,NSE,OPTIDX,1483021800,1475193600,1483021800,1475193600,0,0,0,0,0,,0,0,1482079836,,,,,,,,,,FO,,,,,,,1482969600,1483021800,,,,736785.0000,Cash,,1,1,1801.00,65,0,804055,669515,1,1,1,0,0,1,0,1e+12,1,0,1801,false,29-DEC-2026",
  "55121,XX,nse_fo,FUTSTK,RELIANCE,RELIANCE27JANFUT,XX,RELIANCE25JAN27FUT,,2885,,,,,,10,500,1485354600,-1,2,-1,NSE,FUTSTK,1485354600,1477612800,1485354600,1477612800,0,0,0,0,0,,0,0,1482079290,,,,,,,,,,FO,,,,,,,,,,,,126120.0000,Physical,,0,1,20001.00,500,7.81165e+07,138730,113510,1,1,1,0,0,1,0,1.35325e+10,1,0,20001,false,25-JAN-2027",
];
const CM_ROWS = [
  "26000,,nse_cm,,NIFTY,NIFTY,,NIFTY,,,,,NIFTY,,,-1,1,-1,-1,2,-1,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,0,1,0,1,0,0,0,1,1,1,0,0,1,0,-1,0,0,0,FALSE,false,",
  "2885,EQ,nse_cm,,RELIANCE,RELIANCE-EQ,,RELIANCE,INE002A01018,,,,RELIANCE INDUSTRIES LTD,,,10,1,-1,-1,2,-1,NSE,,,467424000,,502070400,0,0,0,0,1465084800,1121.40-1370.60,0,0,1482086378,,,,,,,,,,CASH,,,,,1000,,,,0,20,,0.0000,T+1,315513000,0,1,67662.00,1,0,137060,112140,1,1,1,0,0,1,0,1.35325e+10,0,0,67662,true,false,",
  '2031,EQ,nse_cm,,M&M,M&M-EQ,,M&M,INE101A01026,,,,"MAHINDRA & MAHINDRA, LTD",,,10,1,-1,-1,2,-1,NSE,,,467424000,,505094400,0,0,0,0,1467504000,3115.80-3808.20,0,0,1482086378,,,,,,,,,,CASH,,,,,500,,,,0,20,,0.0000,T+1,315513000,0,1,28601.00,1,0,380820,311580,1,1,1,0,0,1,0,1.24353e+09,0,0,28601,true,false,',
];
{
  check("expiry: lExpiryDate + offset, IST", inst.kotakExpiry("1483021800"), "2026-12-29");
  check("expiry: next month future", inst.kotakExpiry("1485354600"), "2027-01-25");
  check("strike x100", inst.kotakStrike("130000"), 1300);
  check("strike in scientific notation", inst.kotakStrike("1.84e+06"), 18400);
  check("strike -1 (futures) -> null", inst.kotakStrike("-1"), null);
  check("tick in paise", [inst.paiseToRupees("5"), inst.paiseToRupees("1"), inst.paiseToRupees("10"), inst.paiseToRupees("-1")], [0.05, 0.01, 0.1, 0]);
  check("readable expiry", inst.readableToIso("29-DEC-2026"), "2026-12-29");

  const fo = [FO_HEADER, ...FO_ROWS].join("\r\n") + "\r\n";
  const cm = [CM_HEADER, ...CM_ROWS].join("\n");
  const master = inst.buildMaster(fo, cm, ["RELIANCE", "M&M", "INDHOTEL", "NEWCO"], "2026-12-21");
  check("equities mapped by pSymbolName", master.equities, {
    RELIANCE: { token: "2885", tradingsymbol: "RELIANCE-EQ", tickSize: 0.1 },
    "M&M": { token: "2031", tradingsymbol: "M&M-EQ", tickSize: 0.1 },
  });
  check("unresolved desk symbols listed", master.unresolved, ["INDHOTEL", "NEWCO"]);
  check("options only (future dropped), desk + NIFTY", master.options.map((o) => o.tradingsymbol), [
    "INDHOTEL26DEC1000CE",
    "RELIANCE26DEC1300CE",
    "NIFTY26DEC18400CE",
  ]);
  check("contract fields", master.options[1], {
    token: "144259", tradingsymbol: "RELIANCE26DEC1300CE", underlying: "RELIANCE", instType: "OPTSTK",
    type: "CE", strike: 1300, expiry: "2026-12-29", lotSize: 500, tickSize: 0.05,
  });
  check("stats", master.stats, { foRows: 4, cmRows: 3, optionRows: 3, expiryMismatches: 0, unparsed: 0 });
  check("quoted field with a comma survives", [...inst.csvRows([CM_HEADER, CM_ROWS[2]].join("\n"))][0].pDesc, "MAHINDRA & MAHINDRA, LTD");
}

// ---- quotes ----
{
  check(
    "quote url keeps | and , and escapes spaces",
    quotes.quoteUrl("https://e22.kotaksecurities.com", ["nse_cm|Nifty 50", "nse_fo|144259"]),
    "https://e22.kotaksecurities.com/script-details/1.0/quotes/neosymbol/nse_cm|Nifty%2050,nse_fo|144259/all"
  );
  const q = quotes.parseKotakQuote(
    {
      exchange_token: "144259", exchange: "nse_fo", lstup_time: "1766313000", ltp: "28.4500",
      last_volume: "125000", open_int: "4512500",
      ohlc: { open: "30.0000", high: "33.1000", low: "26.0000", close: "29.9000" },
      depth: { buy: [{ price: "28.4000", quantity: "1000", orders: "2" }], sell: [{ price: "28.5500", quantity: "500", orders: "1" }] },
    },
    1
  );
  check("parsed quote", q, {
    key: "nse_fo|144259", ltp: 28.45, bid: 28.4, ask: 28.55, bidQty: 1000, askQty: 500, oi: 4512500,
    volume: 125000, open: 30, high: 33.1, low: 26, prevClose: 29.9, updatedAt: 1766313000000, at: 1,
  });
  const empty = quotes.parseKotakQuote({ exchange_token: "1", exchange: "nse_fo", ltp: "0", depth: { buy: [{ price: "0" }], sell: [] } }, 1);
  check("empty book -> null bid/ask", [empty.bid, empty.ask], [null, null]);
  check("row without token ignored", quotes.parseKotakQuote({ ltp: "1" }), null);
  check("update time: epoch seconds", quotes.kotakUpdateTime("1766313000"), 1766313000000);
  check("update time: 1900 placeholder -> null", quotes.kotakUpdateTime("-2209008600"), null);
  check(
    "update time: JS Date string",
    quotes.kotakUpdateTime("Fri Oct 30 2026 05:30:00 GMT+0530 (India Standard Time)"),
    Date.UTC(2026, 9, 30, 0, 0, 0)
  );
  check("update time: garbage -> null", quotes.kotakUpdateTime("yesterday"), null);
}

// ---- session expiry ----
{
  const jwt = (payload) => `h.${Buffer.from(JSON.stringify(payload)).toString("base64url")}.s`;
  const minted = Date.UTC(2026, 11, 21, 3, 15); // 08:45 IST
  const istMidnight = Date.UTC(2026, 11, 21, 18, 30); // 00:00 IST on the 22nd
  check("exp read from JWT", sess.jwtExp(jwt({ exp: 1766400000 })), 1766400000000);
  check("no exp -> null", sess.jwtExp(jwt({ sub: "x" })), null);
  check("not a JWT -> null", sess.jwtExp("opaque"), null);
  check("expiry capped at IST midnight", sess.sessionExpiry(jwt({ exp: istMidnight / 1000 + 3600 }), minted), istMidnight);
  check("earlier exp wins", sess.sessionExpiry(jwt({ exp: minted / 1000 + 600 }), minted), minted + 600_000);
  check("no exp -> IST midnight", sess.sessionExpiry("opaque", minted), istMidnight);
}

// ---- login flow against a fake Kotak ----
{
  sess.kotakLoginTuning.minGapMs = 0;
  const calls = [];
  const replies = [];
  const fakeKotak = async (url, init) => {
    calls.push({ url, method: init.method, headers: init.headers, body: init.body ? JSON.parse(init.body) : null });
    const next = replies.shift();
    if (!next) throw new Error("unexpected call " + url);
    return new Response(JSON.stringify(next.body), { status: next.status ?? 200, headers: { date: new Date().toUTCString() } });
  };
  http.kotakHttp.fetch = fakeKotak;
  const tradeToken = `h.${Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url")}.s`;
  const ok = () => {
    replies.push({ body: { data: { token: "view-token", sid: "view-sid", kType: "View" } } });
    replies.push({ body: { data: { token: tradeToken, sid: "trade-sid", baseUrl: "https://e22.kotaksecurities.com/", dataCenter: "E22", kType: "Trade" } } });
    replies.push({ body: { data: [{ ip: "203.0.113.7", time: "x" }], stCode: 1000 } });
  };

  sess.resetKotakSessionState();
  ok();
  const result = await sess.loginKotak({ notify: false });
  check("step 1 url", calls[0].url, "https://mis.kotaksecurities.com/login/1.0/tradeApiLogin");
  check("step 1 headers", [calls[0].headers.Authorization, calls[0].headers["neo-fin-key"]], ["consumer-key-xyz", "neotradeapi"]);
  check("step 1 body", [calls[0].body.mobileNumber, calls[0].body.ucc, /^\d{6}$/.test(calls[0].body.totp)], ["+919876543210", "ABC12", true]);
  check("step 2 headers carry the view sid/token", [calls[1].headers.sid, calls[1].headers.Auth], ["view-sid", "view-token"]);
  check("step 2 body", calls[1].body, { mpin: "654321" });
  check("client ip uses trade sid/token", [calls[2].headers.Sid, calls[2].headers.Auth === tradeToken], ["trade-sid", true]);
  check("session", [result.session.baseUrl, result.session.dataCenter, result.session.sid, result.clientIp], [
    "https://e22.kotaksecurities.com", "E22", "trade-sid", "203.0.113.7",
  ]);
  check("session reused from memory without a call", (await sess.ensureKotakSession({ notify: false })).sid, "trade-sid");
  check("no extra calls", calls.length, 3);

  // A fresh process finds it on disk.
  sess.resetKotakSessionState();
  check("session read back from disk", (await sess.readKotakSession())?.sid, "trade-sid");

  // Changed credentials invalidate the saved session.
  process.env.KOTAK_MPIN = "111111";
  sess.resetKotakSessionState();
  check("changed env -> saved session not used", await sess.readKotakSession(), null);
  process.env.KOTAK_MPIN = FAKE.KOTAK_MPIN;

  // Session dies mid-call: log in once more and retry once.
  sess.resetKotakSessionState();
  ok();
  let attempts = 0;
  const value = await sess.withKotakSession(async (s) => {
    attempts += 1;
    if (attempts === 1) throw new http.KotakError("session", "Invalid session, please re-login", 403);
    return s.sid;
  }, { notify: false });
  check("re-login and retry after a dead session", [attempts, value], [2, "trade-sid"]);

  // Wrong MPIN: refused once, then never retried by itself.
  calls.length = 0;
  await sess.dropKotakSession();
  sess.resetKotakSessionState();
  replies.push({ body: { data: { token: "view-token", sid: "view-sid" } } });
  replies.push({ status: 200, body: { stCode: 401, errMsg: "Invalid MPIN", status: "failure" } });
  let err = null;
  try { await sess.loginKotak({ notify: false }); } catch (e) { err = e; }
  check("wrong MPIN -> credentials error", [err?.kind, err?.message], ["credentials", "Invalid MPIN"]);
  check("error never contains the MPIN or consumer key", /654321|consumer-key-xyz/.test(err?.message ?? ""), false);
  err = null;
  try { await sess.loginKotak({ notify: false }); } catch (e) { err = e; }
  check("second attempt blocked without calling Kotak", [err?.kind, calls.length], ["credentials", 2]);
  // ...and not after a restart either: the block is kept on disk (2026-12-22).
  sess.resetKotakSessionState();
  err = null;
  try { await sess.loginKotak({ notify: false }); } catch (e) { err = e; }
  check("block survives a fresh process", [err?.kind, calls.length], ["credentials", 2]);
  check("block message says how to clear it", /login-guard\.json/.test(err?.message ?? ""), true);
  // Fixing the env lifts the block.
  process.env.KOTAK_MPIN = "222222";
  replies.length = 0;
  ok();
  const after = await sess.loginKotak({ notify: false });
  check("new credentials -> login allowed again", after.session.sid, "trade-sid");
  process.env.KOTAK_MPIN = FAKE.KOTAK_MPIN;

  // Network failure is not a credentials refusal.
  sess.resetKotakSessionState();
  http.kotakHttp.fetch = async () => { throw new TypeError("fetch failed"); };
  err = null;
  try { await sess.loginKotak({ notify: false }); } catch (e) { err = e; }
  check("network failure -> network, not blocked", err?.kind, "network");

  const guardPath = path.join(runtime, "kotak", "login-guard.json");
  const guardText = () => readFileSync(guardPath, "utf8");
  const guard = () => JSON.parse(guardText());
  check("network failure counted on disk, no block", [guard().failures, guard().blocked], [1, null]);
  check("guard file holds no secret", /654321|222222|consumer-key-xyz|GEZDGNBVGY3TQOJQ|9876543210/.test(guardText()), false);

  // Backoff: each failure in a row doubles the wait; a wait longer than the normal gap is refused, not slept.
  sess.kotakLoginTuning.minGapMs = 1_000;
  sess.kotakLoginTuning.maxBackoffMs = 60_000;
  check("backoff doubles, capped", [0, 1, 3, 10].map((n) => sess.loginGap(n)), [1000, 2000, 8000, 60000]);
  sess.resetKotakSessionState();
  let fetches = 0;
  const down = async () => { fetches += 1; throw new TypeError("fetch failed"); };
  http.kotakHttp.fetch = down;
  err = null;
  try { await sess.loginKotak({ notify: false }); } catch (e) { err = e; }
  check("after a failure the next try waits 2x the gap: refused at once, Kotak not called",
    [err?.kind, /next try after \d\d:\d\d IST/.test(err?.message ?? ""), fetches], ["rate", true, 0]);

  // A success clears the failure count.
  sess.kotakLoginTuning.minGapMs = 0;
  sess.resetKotakSessionState();
  http.kotakHttp.fetch = fakeKotak;
  replies.length = 0;
  ok();
  await sess.loginKotak({ notify: false });
  check("success resets failures on disk", guard().failures, 0);

  // Hourly ceiling, across processes.
  await sess.clearKotakLoginGuard();
  sess.resetKotakSessionState();
  sess.kotakLoginTuning.maxPerHour = 2;
  fetches = 0;
  http.kotakHttp.fetch = down;
  for (let i = 0; i < 2; i += 1) {
    try { await sess.loginKotak({ notify: false }); } catch { /* network */ }
  }
  err = null;
  try { await sess.loginKotak({ notify: false }); } catch (e) { err = e; }
  check("hourly cap: third login refused without calling Kotak",
    [fetches, err?.kind, /2 logins in the last hour/.test(err?.message ?? "")], [2, "rate", true]);
  sess.resetKotakSessionState();
  err = null;
  try { await sess.loginKotak({ notify: false }); } catch (e) { err = e; }
  check("hourly cap holds in a fresh process", [fetches, err?.kind], [2, "rate"]);
  sess.kotakLoginTuning.maxPerHour = 6;

  // relogin: false - a 401/403 from a consumer-key call comes straight back, no new login.
  await sess.clearKotakLoginGuard();
  sess.resetKotakSessionState();
  http.kotakHttp.fetch = fakeKotak;
  calls.length = 0;
  replies.length = 0;
  ok();
  await sess.loginKotak({ notify: false });
  let tries = 0;
  err = null;
  try {
    await sess.withKotakSession(async () => {
      tries += 1;
      throw new http.KotakError("session", "Forbidden", 403);
    }, { notify: false, relogin: false });
  } catch (e) { err = e; }
  check("relogin:false -> error straight back, no new login", [tries, err?.kind, calls.length], [1, "session", 3]);
}

rmSync(runtime, { recursive: true, force: true });
console.log(`${passed} passed, ${failed.length} failed`);
for (const f of failed) console.log("  FAIL  " + f);
process.exit(failed.length ? 1 : 0);
