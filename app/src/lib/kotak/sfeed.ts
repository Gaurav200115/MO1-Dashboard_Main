/**
 * Kotak's market-data websocket ("SFeed", native_batch format): the wire protocol only.
 *
 * Pure functions, no socket, so every byte offset is tested on its own
 * (scripts/test-kotak-feed.mjs, including the worked example in Kotak's guide). The layout is
 * Kotak's websocket guide (github.com/Kotak-Neo/Kotak-Neo docs/market-data-apis/websocket.md,
 * read 22 Dec 2026) checked against their Python client's decoder (kotak-neo-python
 * websocket/feed/protocol.py):
 *
 *   - Control plane: JSON text frames - auth, subscribe, acknowledgements.
 *   - Data plane: binary frames, each a batch of packets laid end to end. Every packet starts
 *     with a 9-byte header whose first two bytes are the packet's own total length.
 *   - Little-endian, packed. Prices are integers over a per-exchange divider sent in the auth
 *     reply (100 for NSE cash and F&O); net change % is always over 100.
 *   - Timestamps are Unix seconds; a never-traded instrument sends 0 or a negative 1900 date.
 */

export const HEADER_SIZE = 9;
export const DEFAULT_DIVIDER = 100;

export const MSG_INDEX = 7207;
export const MSG_MARKET_PICTURE = 7208;
export const MSG_MARKET_STATUS = 105;
export const MSG_CAS = 104;
export const MSG_SUBSCRIBE_ACK = 1109;
export const MSG_AUTH_OK = 1117;
export const MSG_CONNECTED = 1119;
export const MSG_AUTH_FAILED = 1120;

/** Data levels: touch line is LTP + OHLC + volume + OI + best bid and offer. */
export const LEVEL_MINI = 1;
export const LEVEL_TOUCH = 4;
export const LEVEL_DEPTH = 8;

const MARKET_PICTURE_FIXED = 144;
const DEPTH_ROW = 16;

/** exchange_id byte -> segment name (guide section 9). */
export const EXCHANGES: Record<number, string> = {
  0: "none",
  1: "nse_cm",
  2: "nse_fo",
  3: "cde_fo",
  4: "nse_com",
  5: "bse_cm",
  6: "bse_fo",
  7: "bse_cd",
  8: "bse_co",
  9: "mcx_fo",
  10: "ncd_co",
};
const EXCHANGE_IDS: Record<string, number> = Object.fromEntries(
  Object.entries(EXCHANGES).map(([id, name]) => [name, Number(id)])
);

/** One instrument's state from a market-picture (level 2/4/8) or mini packet. */
export interface ScripTick {
  kind: "scrip";
  /** "nse_cm|2885" - the same key the subscription and the REST quotes use. */
  key: string;
  exchange: string;
  token: string;
  level: number;
  ltp: number;
  open: number | null;
  high: number | null;
  low: number | null;
  /** The previous session's close. */
  close: number | null;
  atp: number | null;
  volume: number | null;
  oi: number | null;
  /** Epoch ms of the last trade; null when the instrument has not traded. */
  lastTradeAt: number | null;
  /** Epoch ms of the last change to the instrument's state (any field). */
  updatedAt: number | null;
  lastQty: number | null;
  bid: { price: number; qty: number }[];
  ask: { price: number; qty: number }[];
  netChangePct: number | null;
}

export interface IndexTick {
  kind: "index";
  key: string;
  exchange: string;
  token: string;
  name: string;
  value: number;
  open: number;
  high: number;
  low: number;
  close: number;
  lastTradeAt: number | null;
}

export interface StatusTick {
  kind: "status";
  exchange: string;
  code: number;
  status: string;
}

export type SFeedMessage = ScripTick | IndexTick | StatusTick;

/** Splits one binary frame into its packets. Stops at a truncated or garbled tail rather than throwing. */
export function splitBatch(frame: Uint8Array): Uint8Array[] {
  const packets: Uint8Array[] = [];
  const view = new DataView(frame.buffer, frame.byteOffset, frame.byteLength);
  let offset = 0;
  while (offset + 2 <= frame.byteLength) {
    const size = view.getUint16(offset, true);
    if (size < HEADER_SIZE || offset + size > frame.byteLength) break;
    packets.push(frame.subarray(offset, offset + size));
    offset += size;
  }
  return packets;
}

/** Unix seconds (or ms, if a value is ever that large) to epoch ms; 0 and negatives are "never". */
export function epochMs(raw: number | bigint): number | null {
  const n = typeof raw === "bigint" ? Number(raw) : raw;
  if (!Number.isFinite(n) || n <= 0) return null;
  return n < 1e11 ? n * 1000 : n;
}

function text(bytes: Uint8Array): string {
  const end = bytes.indexOf(0);
  return new TextDecoder().decode(end === -1 ? bytes : bytes.subarray(0, end)).trim();
}

function positiveOrNull(x: number): number | null {
  return Number.isFinite(x) && x > 0 ? x : null;
}

/**
 * Decodes one packet. Null for anything the desk does not use (CAS imbalance, unknown codes,
 * a packet too short for its type).
 *
 * `dividers` is keyed by exchange_id, from the auth reply.
 */
export function decodePacket(packet: Uint8Array, dividers: Map<number, number>): SFeedMessage | null {
  if (packet.byteLength < HEADER_SIZE) return null;
  const v = new DataView(packet.buffer, packet.byteOffset, packet.byteLength);
  const length = v.getUint16(0, true);
  const code = v.getUint16(2, true);
  const exchangeId = v.getInt8(4);
  const level = v.getUint8(5);
  const exchange = EXCHANGES[exchangeId] ?? String(exchangeId);
  const div = dividers.get(exchangeId) || DEFAULT_DIVIDER;

  if (code === MSG_INDEX) {
    if (packet.byteLength < 87) return null;
    const token = String(v.getUint32(9, true));
    const name = text(packet.subarray(66, 87));
    return {
      kind: "index",
      key: `${exchange}|${name || token}`,
      exchange,
      token,
      name,
      open: v.getInt32(13, true) / div,
      close: v.getInt32(17, true) / div,
      high: v.getInt32(21, true) / div,
      low: v.getInt32(25, true) / div,
      value: v.getInt32(29, true) / div,
      lastTradeAt: epochMs(v.getBigUint64(33, true)),
    };
  }

  if (code === MSG_MARKET_STATUS) {
    if (packet.byteLength < 16) return null;
    return { kind: "status", exchange, code: v.getUint16(9, true), status: text(packet.subarray(11, 16)) };
  }

  if (code === MSG_CAS) return null;

  if (level === LEVEL_MINI) {
    if (packet.byteLength < 54) return null;
    const token = String(v.getUint32(9, true));
    return {
      kind: "scrip",
      key: `${exchange}|${token}`,
      exchange,
      token,
      level,
      lastTradeAt: epochMs(v.getBigInt64(13, true)),
      ltp: v.getUint32(21, true) / div,
      lastQty: Number(v.getBigInt64(25, true)),
      // Kotak's reference client uses this one price as sent, without the divider (guide 7.4).
      close: positiveOrNull(v.getUint32(33, true)),
      netChangePct: v.getInt32(37, true) / 100,
      open: null,
      high: null,
      low: null,
      atp: null,
      volume: null,
      oi: null,
      updatedAt: null,
      bid: [],
      ask: [],
    };
  }

  if (level === 2 || level === LEVEL_TOUCH || level === LEVEL_DEPTH) {
    if (packet.byteLength < MARKET_PICTURE_FIXED) return null;
    const token = String(v.getUint32(9, true));
    const buyCount = level === LEVEL_TOUCH ? 1 : v.getUint32(89, true);
    const sellCount = level === LEVEL_TOUCH ? 1 : v.getUint32(93, true);
    const limit = Math.min(length, packet.byteLength);
    const bid: { price: number; qty: number }[] = [];
    const ask: { price: number; qty: number }[] = [];
    let offset = MARKET_PICTURE_FIXED;
    for (let i = 0; i < buyCount + sellCount; i += 1) {
      if (offset + DEPTH_ROW > limit) break;
      const row = { qty: Number(v.getBigInt64(offset, true)), price: v.getInt32(offset + 8, true) / div };
      (i < buyCount ? bid : ask).push(row);
      offset += DEPTH_ROW;
    }
    return {
      kind: "scrip",
      key: `${exchange}|${token}`,
      exchange,
      token,
      level,
      volume: Number(v.getBigInt64(29, true)),
      lastTradeAt: epochMs(v.getBigInt64(37, true)),
      updatedAt: epochMs(v.getBigInt64(45, true)),
      open: positiveOrNull(v.getUint32(53, true) / div),
      close: positiveOrNull(v.getUint32(57, true) / div),
      high: positiveOrNull(v.getUint32(61, true) / div),
      low: positiveOrNull(v.getUint32(65, true) / div),
      ltp: v.getUint32(69, true) / div,
      lastQty: Number(v.getBigInt64(73, true)),
      atp: positiveOrNull(v.getUint32(81, true) / div),
      netChangePct: v.getInt32(99, true) / 100,
      oi: v.getUint32(103, true),
      // An empty side arrives as a zero row; the desk treats a missing side as missing.
      bid: bid.filter((r) => r.price > 0),
      ask: ask.filter((r) => r.price > 0),
    };
  }

  return null;
}

/** The dividers from an auth reply, keyed by exchange_id. A missing exchange stays at the default 100. */
export function dividersFrom(reply: { exchanges?: Record<string, { divider?: number; value?: number }> }): Map<number, number> {
  const out = new Map<number, number>();
  for (const [name, info] of Object.entries(reply.exchanges ?? {})) {
    if (!info || typeof info !== "object") continue;
    const id = typeof info.value === "number" ? info.value : EXCHANGE_IDS[name];
    if (id == null) continue;
    out.set(id, typeof info.divider === "number" && info.divider > 0 ? info.divider : DEFAULT_DIVIDER);
  }
  return out;
}

/**
 * The auth frame, as Kotak's Python client sends it: the UCC as `user`, the trade sid as
 * `auth`, the trade token as `token`. Carries the session, never the MPIN or TOTP.
 */
export function authFrame(opts: { ucc: string; sid: string; token: string; now?: number }): string {
  return JSON.stringify({
    user: opts.ucc,
    auth: opts.sid,
    token: opts.token,
    format: "native_batch",
    source: "NEOTRADEAPI",
    platform: "Web",
    version: "1.2.3",
    sdk_version: 2,
    sdk_date: "2026-08-07T09:41:17.667Z",
    conn_req_time: opts.now ?? Date.now(),
    sessionValidation: false,
  });
}

/** Most `exchange|token` keys in one subscribe frame. Kotak sets no number; this keeps frames small. */
export const SUBSCRIBE_CHUNK = 200;

/** Subscribe or unsubscribe frames for touch-line data, chunked. */
export function scripFrames(event: "subscribeScrips" | "unsubscribeScrips", keys: string[]): string[] {
  const frames: string[] = [];
  for (let i = 0; i < keys.length; i += SUBSCRIBE_CHUNK) {
    frames.push(JSON.stringify({ event, inputtoken: keys.slice(i, i + SUBSCRIBE_CHUNK).join(",") }));
  }
  return frames;
}

/** The websocket address: the session's feedUrl with its scheme switched to wss, else Kotak's default. */
export const DEFAULT_FEED_URL = "wss://sfeed.kotaksecurities.com/apifeed";

export function feedAddress(feedUrl: string | null | undefined): string {
  const url = feedUrl?.trim();
  if (!url) return DEFAULT_FEED_URL;
  return url.replace(/^https:/i, "wss:").replace(/^http:/i, "ws:");
}
