import { createHash } from "node:crypto";
import { mkdir, readFile, unlink, writeFile } from "node:fs/promises";
import path from "node:path";
import { RUNTIME_DIR } from "@/lib/kite/config";
import { sendTelegram } from "@/lib/notify/telegram";
import { requireKotakConfig, type KotakConfig } from "./config";
import { KotakError, kotakRequest } from "./http";
import { secondsLeft, totp } from "./totp";

/**
 * Kotak Neo login: TOTP + MPIN, fully server-side (no browser redirect, unlike Kite).
 *
 *   1. POST mis.kotaksecurities.com/login/1.0/tradeApiLogin   {mobileNumber, ucc, totp}  -> view token + sid
 *   2. POST mis.kotaksecurities.com/login/1.0/tradeApiValidate {mpin} (sid + Auth = view token) -> trade token,
 *      trade sid and the account's baseUrl, which every later call must use.
 *
 * Safety rules, all deliberate:
 * - A refused login (wrong MPIN/TOTP/UCC) is NEVER retried by itself. Repeated wrong MPINs can lock
 *   the account, so the desk stops trying until the KOTAK_ values in the env change, and says so on
 *   Telegram once. The block is kept on disk (RUNTIME_DIR/kotak/login-guard.json, 2026-12-22), so a
 *   restart, an autodeploy or a script in another process does not try the same keys again.
 * - Other failures (network, 5xx) may be retried, but never faster than kotakLoginTuning.minGapMs - a TOTP
 *   code is also single-use per 30 s window - and each failure in a row doubles the gap, up to 15 min.
 *   Telegram is told at the third.
 * - At most kotakLoginTuning.maxPerHour logins an hour, across every process: anything asking for more
 *   is a loop, and is refused (with one Telegram line) rather than obeyed.
 * - Every successful login sends a Telegram line (time, IP, data centre) so an unexpected login is
 *   noticed. No secret, token or code ever appears in a message, log line or error.
 * - The session file is 0600 under RUNTIME_DIR/kotak, like Kite's session.json.
 */

export const LOGIN_HOST = "https://mis.kotaksecurities.com";
const NEO_FIN_KEY = "neotradeapi";
/** Login pacing. Mutable only so tests need not wait. */
export const kotakLoginTuning = { minGapMs: 30_000, maxBackoffMs: 15 * 60_000, maxPerHour: 6 };
const HOUR_MS = 3_600_000;
/** Failures in a row (not refusals) after which Telegram is told. */
const FAILURE_ALERT_AT = 3;
const IST_OFFSET_MS = 5.5 * 3_600_000;
const DAY_MS = 86_400_000;

export interface KotakSession {
  /** Trade token - sent as the `Auth` header after login. */
  token: string;
  /** Trade sid - sent as the `Sid` header. */
  sid: string;
  /** Per-account API host from tradeApiValidate, e.g. https://e22.kotaksecurities.com. No trailing slash. */
  baseUrl: string;
  dataCenter: string | null;
  /** The account's market-data websocket (https form, from tradeApiValidate). Absent on sessions from before 22 Dec. */
  feedUrl?: string | null;
  mintedAt: number;
  /** Earlier of the token's own `exp` and the end of the IST day it was minted on. */
  expiresAt: number;
  /** Fingerprint of the credentials it was minted with, so a changed env forces a new login. */
  configHash: string;
}

export interface LoginResult {
  session: KotakSession;
  clientIp: string | null;
  /** Server clock minus ours, ms. Large values break TOTP. */
  clockSkewMs: number | null;
}

interface LoginReply {
  data?: { token?: string; sid?: string; baseUrl?: string; dataCenter?: string; feedUrl?: string; kType?: string };
}

interface State {
  session: KotakSession | null;
  inflight: Promise<LoginResult> | null;
  lastAttemptAt: number;
  /** Set after a credentials refusal; cleared only when the env changes. */
  blocked: { configHash: string; reason: string } | null;
}

const globalRef = globalThis as typeof globalThis & { __kotakSession?: State };
function state(): State {
  globalRef.__kotakSession ??= { session: null, inflight: null, lastAttemptAt: 0, blocked: null };
  return globalRef.__kotakSession;
}

/** Test hook: forget everything held in memory. */
export function resetKotakSessionState(): void {
  globalRef.__kotakSession = undefined;
}

function sessionFile(): string {
  return path.resolve(process.cwd(), RUNTIME_DIR, "kotak", "session.json");
}

/** What every process must respect before logging in: kept on disk, not in memory. */
interface LoginGuard {
  /** A credentials refusal for these exact keys (their hash): no login until the keys change. */
  blocked: { configHash: string; reason: string; at: number } | null;
  lastAttemptAt: number;
  /** Failed attempts in a row that were not refusals (network, 5xx, timeouts). */
  failures: number;
  /** Attempt times in the last hour. */
  attempts: number[];
  /** When the "logins paused" Telegram last went out. */
  pausedAlertAt: number;
}

function guardFile(): string {
  return path.resolve(process.cwd(), RUNTIME_DIR, "kotak", "login-guard.json");
}

/** The guard file as a person would type it (relative to the app folder unless the runtime dir is absolute). */
function guardFileShown(): string {
  return path.join(RUNTIME_DIR, "kotak", "login-guard.json");
}

async function readGuard(): Promise<LoginGuard> {
  const empty: LoginGuard = { blocked: null, lastAttemptAt: 0, failures: 0, attempts: [], pausedAlertAt: 0 };
  try {
    const raw = JSON.parse(await readFile(guardFile(), "utf8")) as Partial<LoginGuard>;
    return {
      blocked: raw.blocked && typeof raw.blocked.configHash === "string" ? raw.blocked : null,
      lastAttemptAt: Number(raw.lastAttemptAt) || 0,
      failures: Number(raw.failures) || 0,
      attempts: Array.isArray(raw.attempts) ? raw.attempts.filter((t) => typeof t === "number") : [],
      pausedAlertAt: Number(raw.pausedAlertAt) || 0,
    };
  } catch {
    return empty;
  }
}

async function writeGuard(guard: LoginGuard): Promise<void> {
  try {
    await mkdir(path.dirname(guardFile()), { recursive: true });
    await writeFile(guardFile(), JSON.stringify(guard, null, 2), { mode: 0o600 });
  } catch (err) {
    // The in-memory block still holds for this process.
    console.warn(`[kotak] login guard not saved: ${err instanceof Error ? err.message : String(err)}`);
  }
}

/** Forgets the saved block and pacing (tests; or by hand once the keys are known to be right). */
export async function clearKotakLoginGuard(): Promise<void> {
  try {
    await unlink(guardFile());
  } catch {
    // none
  }
}

/** The wait owed after `failures` failed attempts in a row. */
export function loginGap(failures: number): number {
  const { minGapMs, maxBackoffMs } = kotakLoginTuning;
  return failures <= 0 ? minGapMs : Math.min(maxBackoffMs, minGapMs * 2 ** failures);
}

export function configHash(config: KotakConfig): string {
  return createHash("sha256")
    .update([config.consumerKey, config.mobile, config.ucc, config.mpin, config.totpSecret].join("\n"))
    .digest("hex")
    .slice(0, 16);
}

function usable(session: KotakSession | null, hash: string, now = Date.now()): session is KotakSession {
  return !!session && session.configHash === hash && now < session.expiresAt && !!session.token && !!session.baseUrl;
}

/** A valid session from memory or disk, without logging in. */
export async function readKotakSession(): Promise<KotakSession | null> {
  const config = requireKotakConfig();
  const hash = configHash(config);
  const s = state();
  if (usable(s.session, hash)) return s.session;
  try {
    const onDisk = JSON.parse(await readFile(sessionFile(), "utf8")) as KotakSession;
    if (usable(onDisk, hash)) {
      s.session = onDisk;
      return onDisk;
    }
  } catch {
    // none on disk
  }
  return null;
}

/** A valid session, logging in when there is none. */
export async function ensureKotakSession(opts?: { notify?: boolean }): Promise<KotakSession> {
  const existing = await readKotakSession();
  if (existing) return existing;
  return (await loginKotak(opts)).session;
}

/** Drop the session after Kotak said it is no longer valid. */
export async function dropKotakSession(): Promise<void> {
  state().session = null;
  try {
    await unlink(sessionFile());
  } catch {
    // already gone
  }
}

/**
 * Run a call with a session; if Kotak says the session is dead (or was made from another IP),
 * log in once more and retry once. Credentials refusals and everything else go straight back.
 */
export async function withKotakSession<T>(
  work: (session: KotakSession) => Promise<T>,
  opts?: { notify?: boolean; relogin?: boolean }
): Promise<T> {
  const session = await ensureKotakSession(opts);
  try {
    return await work(session);
  } catch (err) {
    // relogin: false - calls authorised by the consumer key alone (quotes, history, the contract
    // list) use the session only for its baseUrl; a 401/403 from them is not a dead session, and
    // logging in again would not fix it (2026-12-22: one blocked morning could have meant dozens).
    if (opts?.relogin === false) throw err;
    if (!(err instanceof KotakError) || (err.kind !== "session" && err.kind !== "ip")) throw err;
    await dropKotakSession();
    const fresh = (await loginKotak(opts)).session;
    return work(fresh);
  }
}

/** Single-flight login. */
export function loginKotak(opts?: { notify?: boolean }): Promise<LoginResult> {
  const s = state();
  if (s.inflight) return s.inflight;
  s.inflight = doLogin(opts?.notify ?? true).finally(() => {
    s.inflight = null;
  });
  return s.inflight;
}

async function doLogin(notify: boolean): Promise<LoginResult> {
  const config = requireKotakConfig();
  const hash = configHash(config);
  const s = state();

  const guard = await readGuard();
  // This process may know of a refusal the file lost (a failed write): the stricter one wins.
  if (!guard.blocked && s.blocked) guard.blocked = { ...s.blocked, at: 0 };
  if (guard.blocked) {
    if (guard.blocked.configHash === hash) {
      s.blocked = { configHash: hash, reason: guard.blocked.reason };
      throw new KotakError(
        "credentials",
        `Kotak login stopped after a refusal (${guard.blocked.reason}). Fix the KOTAK_ values in .env.local and restart ` +
          `(if they are right, delete ${guardFileShown()} and restart).`
      );
    }
    // The keys changed since the refusal: a new attempt is allowed.
    guard.blocked = null;
    guard.failures = 0;
  }
  s.blocked = null;

  // Pacing, across every process: an hourly ceiling, then the gap owed after failures.
  let now = Date.now();
  guard.attempts = guard.attempts.filter((t) => now - t < HOUR_MS);
  if (guard.attempts.length >= kotakLoginTuning.maxPerHour) {
    const next = istClock(Math.min(...guard.attempts) + HOUR_MS);
    if (notify && now - guard.pausedAlertAt > HOUR_MS) {
      guard.pausedAlertAt = now;
      await writeGuard(guard);
      await sendTelegram(
        `Kotak: logins PAUSED - ${guard.attempts.length} in the last hour, which means something keeps asking. ` +
          `Next allowed after ${next} IST. Check the app log for what is failing.`
      );
    }
    throw new KotakError("rate", `Kotak login paused: ${guard.attempts.length} logins in the last hour; next after ${next} IST`);
  }
  const wait = Math.max(guard.lastAttemptAt, s.lastAttemptAt) + loginGap(guard.failures) - now;
  if (wait > 0) {
    if (wait > kotakLoginTuning.minGapMs) {
      throw new KotakError(
        "rate",
        `Kotak login paused after ${guard.failures} failed attempts in a row; next try after ${istClock(now + wait)} IST`
      );
    }
    await sleep(wait);
  }
  // A code about to roll over can expire in transit; wait for a fresh one.
  if (secondsLeft() < 3) await sleep(secondsLeft() * 1000 + 250);
  now = Date.now();
  s.lastAttemptAt = now;
  guard.lastAttemptAt = now;
  guard.attempts.push(now);
  // Recorded before Kotak is asked, so another process starting now sees this attempt.
  await writeGuard(guard);

  try {
    const step1 = await kotakRequest<LoginReply>({
      url: `${LOGIN_HOST}/login/1.0/tradeApiLogin`,
      method: "POST",
      headers: { Authorization: config.consumerKey, "neo-fin-key": NEO_FIN_KEY },
      json: { mobileNumber: config.mobile, ucc: config.ucc, totp: totp(config.totpSecret) },
    });
    const view = step1.body?.data;
    if (!view?.token || !view.sid) throw new KotakError("rejected", "Kotak login step 1 returned no token/sid");

    const step2 = await kotakRequest<LoginReply>({
      url: `${LOGIN_HOST}/login/1.0/tradeApiValidate`,
      method: "POST",
      headers: {
        Authorization: config.consumerKey,
        "neo-fin-key": NEO_FIN_KEY,
        sid: view.sid,
        Auth: view.token,
      },
      json: { mpin: config.mpin },
    });
    const trade = step2.body?.data;
    if (!trade?.token || !trade.sid || !trade.baseUrl) {
      throw new KotakError("rejected", "Kotak login step 2 returned no token/sid/baseUrl");
    }

    const mintedAt = Date.now();
    const session: KotakSession = {
      token: trade.token,
      sid: trade.sid,
      baseUrl: trade.baseUrl.replace(/\/+$/, ""),
      dataCenter: trade.dataCenter ?? null,
      feedUrl: trade.feedUrl ?? null,
      mintedAt,
      expiresAt: sessionExpiry(trade.token, mintedAt),
      configHash: hash,
    };
    await writeSessionFile(session);
    s.session = session;
    guard.failures = 0;
    await writeGuard(guard);

    const clientIp = await fetchClientIp(config, session).catch(() => null);
    const clockSkewMs = step2.serverDate != null ? step2.serverDate - Date.now() : null;
    if (notify) {
      await sendTelegram(
        `Kotak: desk logged in at ${istClock(mintedAt)} IST` +
          `${clientIp ? ` from ${clientIp}` : ""}${session.dataCenter ? `, data centre ${session.dataCenter}` : ""}. ` +
          `If this was not expected, change the Kotak keys.`
      );
    }
    return { session, clientIp, clockSkewMs };
  } catch (err) {
    const error = err instanceof KotakError ? err : new KotakError("network", String(err));
    const refused =
      error.kind === "rejected" ||
      (error.kind === "session" && (error.status === 401 || error.code === "401" || error.code === "422"));
    if (refused) {
      const credentialError = new KotakError("credentials", error.message, error.status, error.code);
      s.blocked = { configHash: hash, reason: error.message };
      guard.blocked = { configHash: hash, reason: error.message, at: Date.now() };
      await writeGuard(guard);
      if (notify) {
        await sendTelegram(
          `Kotak: login REFUSED (${error.message}). The desk will not retry, not even after a restart - a wrong ` +
            `MPIN repeated can lock the account. Check the KOTAK_ values in .env.local, then restart. ` +
            `If they are right, delete ${guardFileShown()} (in the app folder), then restart.`
        );
      }
      throw credentialError;
    }
    guard.failures += 1;
    await writeGuard(guard);
    if (notify && guard.failures === FAILURE_ALERT_AT) {
      await sendTelegram(
        `Kotak: login failing - ${guard.failures} attempts in a row (${error.kind}: ${error.message}). ` +
          `The desk keeps trying, more slowly: next in ${Math.round(loginGap(guard.failures) / 60_000)} min.`
      );
    }
    throw error;
  }
}

/** The IP Kotak sees us calling from - must be the registered static IP for orders. */
export async function fetchClientIp(config: KotakConfig, session: KotakSession): Promise<string | null> {
  const reply = await kotakRequest<{ data?: { ip?: string }[] }>({
    url: `${LOGIN_HOST}/login/1.0/get-client-ip`,
    headers: { Authorization: config.consumerKey, Sid: session.sid, Auth: session.token },
    timeoutMs: 8_000,
  });
  return reply.body?.data?.[0]?.ip ?? null;
}

/**
 * Kotak publishes no session lifetime; its NSE note says sessions end before the next trading
 * day. So: the token's own `exp` if it has one, never past the end of the IST day it was minted.
 */
export function sessionExpiry(token: string, mintedAt: number): number {
  const istMidnight = Math.floor((mintedAt + IST_OFFSET_MS) / DAY_MS) * DAY_MS + DAY_MS - IST_OFFSET_MS;
  const exp = jwtExp(token);
  return exp != null ? Math.min(exp, istMidnight) : istMidnight;
}

/** `exp` (epoch ms) from a JWT payload, without verifying it. Null if absent or unreadable. */
export function jwtExp(token: string): number | null {
  const part = token.split(".")[1];
  if (!part) return null;
  try {
    const payload = JSON.parse(Buffer.from(part, "base64url").toString("utf8")) as { exp?: unknown };
    return typeof payload.exp === "number" && payload.exp > 0 ? payload.exp * 1000 : null;
  } catch {
    return null;
  }
}

async function writeSessionFile(session: KotakSession): Promise<void> {
  await mkdir(path.dirname(sessionFile()), { recursive: true });
  await writeFile(sessionFile(), JSON.stringify(session, null, 2), { mode: 0o600 });
}

function istClock(ms: number): string {
  return new Date(ms + IST_OFFSET_MS).toISOString().slice(11, 16);
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}
