import { createHmac } from "node:crypto";

/**
 * RFC 6238 TOTP - the 6-digit code an authenticator app shows, computed from the seed in
 * KOTAK_TOTP_SECRET so the desk can log in without a phone. SHA-1, 30 s steps, 6 digits:
 * what Kotak's QR (and Google/Microsoft Authenticator) use.
 *
 * Depends on the server clock. A VPS that drifts more than ~30 s produces codes Kotak refuses
 * ("Invalid credentials or TOTP"); the Stage 0 report prints the skew against Kotak's own
 * Date header so drift is visible before it costs a login.
 */

const STEP_SECONDS = 30;
const DIGITS = 6;
const BASE32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";

/**
 * The seed as bytes. Accepts what people actually paste: lower case, spaces or dashes between
 * groups, `=` padding, or the whole otpauth://totp/...?secret=... URI the QR encodes.
 */
export function decodeSecret(raw: string): Buffer {
  let text = raw.trim();
  if (/^otpauth:\/\//i.test(text)) {
    const secret = new URL(text).searchParams.get("secret");
    if (!secret) throw new Error("TOTP secret: otpauth URI has no secret= parameter");
    text = secret;
  }
  const clean = text.replace(/[\s-]/g, "").replace(/=+$/, "").toUpperCase();
  if (clean.length === 0) throw new Error("TOTP secret is empty");

  let bits = 0;
  let value = 0;
  const out: number[] = [];
  for (const char of clean) {
    const index = BASE32.indexOf(char);
    // Never echo the character - it is part of the secret.
    if (index < 0) throw new Error("TOTP secret is not valid base32 (letters A-Z and digits 2-7)");
    value = (value << 5) | index;
    bits += 5;
    if (bits >= 8) {
      out.push((value >>> (bits - 8)) & 0xff);
      bits -= 8;
    }
  }
  return Buffer.from(out);
}

/** RFC 4226 HOTP for one counter value. */
export function hotp(key: Buffer, counter: number, digits = DIGITS): string {
  const message = Buffer.alloc(8);
  message.writeBigUInt64BE(BigInt(counter));
  const hmac = createHmac("sha1", key).update(message).digest();
  const offset = hmac[hmac.length - 1] & 0x0f;
  const code =
    ((hmac[offset] & 0x7f) << 24) |
    (hmac[offset + 1] << 16) |
    (hmac[offset + 2] << 8) |
    hmac[offset + 3];
  return String(code % 10 ** digits).padStart(digits, "0");
}

export function totp(secret: string, nowMs = Date.now(), digits = DIGITS): string {
  return hotp(decodeSecret(secret), Math.floor(nowMs / 1000 / STEP_SECONDS), digits);
}

/** Seconds left before the current code rolls over. */
export function secondsLeft(nowMs = Date.now()): number {
  return STEP_SECONDS - (Math.floor(nowMs / 1000) % STEP_SECONDS);
}
