import { KiteConnect } from "kiteconnect";
import { requireConfig } from "./config";

type Kite = InstanceType<typeof KiteConnect>;

const globalRef = globalThis as typeof globalThis & { __kiteClient?: { token: string; kc: Kite } };

/**
 * One KiteConnect client per access token, reused by every order and quote call (2026-12-12).
 * Building a fresh client per call cost a little each time on the order path for nothing - the
 * client holds only the key and the token. A new token (the morning sign-in) builds a new one.
 */
export function kiteClient(accessToken: string): Kite {
  const cached = globalRef.__kiteClient;
  if (cached && cached.token === accessToken) return cached.kc;
  const kc = new KiteConnect({ api_key: requireConfig().apiKey });
  kc.setAccessToken(accessToken);
  globalRef.__kiteClient = { token: accessToken, kc };
  return kc;
}
