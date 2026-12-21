/**
 * Kotak Neo Trade API credentials (2026-12-21, Stage 0 of the Kite -> Kotak move).
 *
 * All five live in app/.env.local beside the Kite keys and never leave the server. Read lazily,
 * like the Kite config, so a missing key is a handled "not configured" state instead of an
 * import-time crash.
 *
 * Nothing in this module (or any kotak/ module) may put a value from here into a log line, an
 * error message, a Telegram message or a file other than the session file - the MPIN and the
 * TOTP seed together are a full login.
 */

export interface KotakConfig {
  /** The token from NEO app -> Trade API -> API Dashboard. Sent as-is, no "Bearer". */
  consumerKey: string;
  /** Registered mobile with ISD, e.g. +91XXXXXXXXXX. The env may hold the 10 digits only. */
  mobile: string;
  ucc: string;
  mpin: string;
  /** Base32 seed from the TOTP QR step (an otpauth:// URI is accepted too). */
  totpSecret: string;
}

export const KOTAK_ENV_KEYS = [
  "KOTAK_CONSUMER_KEY",
  "KOTAK_MOBILE",
  "KOTAK_UCC",
  "KOTAK_MPIN",
  "KOTAK_TOTP_SECRET",
] as const;

/** Which of the five are missing - names only, never values. */
export function missingKotakKeys(): string[] {
  return KOTAK_ENV_KEYS.filter((key) => !process.env[key]?.trim());
}

/** The consumer key alone is enough for the data endpoints (quotes, scrip master). */
export function readConsumerKey(): string | null {
  return process.env.KOTAK_CONSUMER_KEY?.trim() || null;
}

export function readKotakConfig(): KotakConfig | null {
  if (missingKotakKeys().length > 0) return null;
  return {
    consumerKey: process.env.KOTAK_CONSUMER_KEY!.trim(),
    mobile: normaliseMobile(process.env.KOTAK_MOBILE!.trim()),
    ucc: process.env.KOTAK_UCC!.trim(),
    mpin: process.env.KOTAK_MPIN!.trim(),
    totpSecret: process.env.KOTAK_TOTP_SECRET!.trim(),
  };
}

export function requireKotakConfig(): KotakConfig {
  const config = readKotakConfig();
  if (!config) {
    throw new Error(
      `Kotak not configured: ${missingKotakKeys().join(", ")} missing. Add to app/.env.local as KEY=value.`
    );
  }
  return config;
}

/** Kotak wants the ISD prefix; a bare 10-digit Indian number gets +91. */
export function normaliseMobile(raw: string): string {
  const digits = raw.replace(/[\s-]/g, "");
  if (digits.startsWith("+")) return digits;
  if (/^91\d{10}$/.test(digits)) return `+${digits}`;
  if (/^\d{10}$/.test(digits)) return `+91${digits}`;
  return digits;
}
