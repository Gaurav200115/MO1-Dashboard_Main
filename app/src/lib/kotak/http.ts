/**
 * One HTTP door for every Kotak call, so error handling is decided once.
 *
 * Kotak reports failure in at least four shapes, often with HTTP 200:
 *   login (docs)     {"status":"error","message":"Invalid MPIN.","errorCode":"401"}
 *   login (observed) {"stCode":401,"errMsg":"Invalid MPIN","status":"failure"}
 *   validation       {"error":[{"code":"400","message":"Missing required field 'Mpin'"}]}
 *   data / orders    {"stat":"Not_Ok","emsg":"Invalid instrument/code","stCode":1009}
 *   history          {"status":"ERROR","fault":{"code":400,"message":"Invalid interval value"}}
 * plus plain HTTP 401/403/429/5xx. `kotakFailure` reads all of them into one KotakError.
 *
 * Error text is Kotak's own message and status code only. Request headers and bodies (the
 * consumer key, tokens, MPIN, TOTP) are never copied into an error.
 */

export type KotakErrorKind =
  /** Login refused the mobile/UCC/TOTP/MPIN. Never retried automatically - repeated wrong MPINs can lock the account. */
  | "credentials"
  /** Session gone or invalid (401/403, 100008): log in again. */
  | "session"
  /** 1037: the session was made from a different IP than this request. */
  | "ip"
  | "rate"
  | "server"
  /** No usable reply: timeout, DNS, reset. The request may or may not have landed. */
  | "network"
  /** Kotak answered and said no, for a reason not covered above. */
  | "rejected";

export class KotakError extends Error {
  constructor(
    readonly kind: KotakErrorKind,
    message: string,
    readonly status: number | null = null,
    readonly code: string | null = null
  ) {
    super(message);
    this.name = "KotakError";
  }
}

/** Replaceable for tests; production uses the global fetch. */
export const kotakHttp: { fetch: typeof fetch } = {
  fetch: (input, init) => fetch(input, init),
};

export interface KotakReply<T = unknown> {
  status: number;
  body: T;
  /** Kotak's Date header in epoch ms, for the clock-skew check. Null if absent. */
  serverDate: number | null;
}

export interface KotakRequest {
  url: string;
  method?: "GET" | "POST";
  headers: Record<string, string>;
  /** JSON body (login). */
  json?: unknown;
  /** Form body (orders: a single `jData` field holding the order as JSON). */
  form?: Record<string, string>;
  timeoutMs?: number;
}

const DEFAULT_TIMEOUT_MS = 15_000;

export async function kotakRequest<T = unknown>(req: KotakRequest): Promise<KotakReply<T>> {
  const headers: Record<string, string> = { accept: "application/json", ...req.headers };
  let body: string | undefined;
  if (req.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(req.json);
  } else if (req.form !== undefined) {
    headers["Content-Type"] = "application/x-www-form-urlencoded";
    body = new URLSearchParams(req.form).toString();
  }

  let res: Response;
  try {
    res = await kotakHttp.fetch(req.url, {
      method: req.method ?? "GET",
      headers,
      body,
      signal: AbortSignal.timeout(req.timeoutMs ?? DEFAULT_TIMEOUT_MS),
      cache: "no-store",
    });
  } catch (err) {
    const reason = err instanceof Error ? `${err.name}: ${err.message}` : String(err);
    throw new KotakError("network", `Kotak unreachable (${hostOf(req.url)}): ${reason}`);
  }

  const text = await res.text();
  let parsed: unknown = null;
  try {
    parsed = text ? JSON.parse(text) : null;
  } catch {
    parsed = null;
  }

  const dateHeader = res.headers.get("date");
  const serverDate = dateHeader ? Date.parse(dateHeader) : NaN;

  const failure = kotakFailure(res.status, parsed, text);
  if (failure) throw failure;
  return { status: res.status, body: parsed as T, serverDate: Number.isFinite(serverDate) ? serverDate : null };
}

/** Null when the reply is a success. */
export function kotakFailure(status: number, body: unknown, rawText = ""): KotakError | null {
  const b = (body && typeof body === "object" ? body : {}) as Record<string, unknown>;

  const firstError = Array.isArray(b.error) ? (b.error[0] as Record<string, unknown> | undefined) : undefined;
  const fault = b.fault && typeof b.fault === "object" ? (b.fault as Record<string, unknown>) : undefined;
  const code = str(b.stCode) ?? str(b.errorCode) ?? str(b.code) ?? str(firstError?.code) ?? str(fault?.code);
  const message =
    str(b.errMsg) ??
    str(b.emsg) ??
    str(b.message) ??
    str(firstError?.message) ??
    str(fault?.message) ??
    str(b.error) ??
    str(b.Error);

  const bodySaysError =
    b.stat === "Not_Ok" ||
    b.status === "error" ||
    b.status === "failure" ||
    b.status === "ERROR" ||
    fault !== undefined ||
    firstError !== undefined ||
    (code !== null && !["200", "1000"].includes(code) && message !== null);

  if (status >= 200 && status < 300 && !bodySaysError) {
    if (body === null && rawText.trim() !== "") {
      return new KotakError("server", `Kotak sent non-JSON (HTTP ${status}): ${rawText.slice(0, 120)}`, status);
    }
    return null;
  }

  const text = message ?? (rawText.trim().slice(0, 200) || `HTTP ${status}`);
  return new KotakError(kindOf(status, code, text), text, status, code);
}

function kindOf(status: number, code: string | null, message: string): KotakErrorKind {
  if (code === "1037" || /session ip/i.test(message)) return "ip";
  if (status === 429 || code === "429" || /rate limit|too many request/i.test(message)) return "rate";
  if (code === "100008" || /invalid session|session expired|re-?login/i.test(message)) return "session";
  if (status === 401 || status === 403 || code === "401" || code === "403") return "session";
  if (status >= 500 || code === "500" || code === "502" || code === "503" || code === "504") return "server";
  return "rejected";
}

function str(value: unknown): string | null {
  if (typeof value === "string" && value.trim() !== "") return value.trim();
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return null;
}

function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return "?";
  }
}
