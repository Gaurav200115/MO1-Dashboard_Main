import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { RUNTIME_DIR } from "@/lib/kite/config";

/**
 * Whether real orders are on, and the two server settings that bound it.
 *
 * The switch itself lives on disk, set from the desk, so it survives a
 * restart: a desk that came back up after a crash with live orders silently
 * off would leave its open positions unmanaged-looking, and one that came back
 * silently *on* would trade without anyone having just decided it should.
 *
 *   LIVE_ALLOWED=true   in app/.env.local - without it the switch cannot be
 *                       turned on at all, whatever the desk says
 *   LIVE_MAX_OPEN=1     live positions open at once; paper still runs its 3
 */

export type ExecutionMode = "paper" | "live";

export interface ModeState {
  mode: ExecutionMode;
  changedAt: number | null;
  /** Set when the desk stopped taking live entries on its own - a reconciliation mismatch, the kill switch. */
  halted: string | null;
}

const DEFAULT: ModeState = { mode: "paper", changedAt: null, halted: null };

export function liveAllowed(): boolean {
  return process.env.LIVE_ALLOWED?.trim().toLowerCase() === "true";
}

export function liveMaxOpen(): number {
  const n = Number(process.env.LIVE_MAX_OPEN?.trim());
  return Number.isInteger(n) && n > 0 ? n : 1;
}

function file(): string {
  return path.resolve(process.cwd(), RUNTIME_DIR, "live", "mode.json");
}

const globalRef = globalThis as typeof globalThis & { __executionMode?: ModeState };

export async function readMode(): Promise<ModeState> {
  if (globalRef.__executionMode) return globalRef.__executionMode;
  try {
    const stored = JSON.parse(await readFile(file(), "utf8")) as Partial<ModeState>;
    globalRef.__executionMode = {
      mode: stored.mode === "live" ? "live" : "paper",
      changedAt: stored.changedAt ?? null,
      halted: stored.halted ?? null,
    };
  } catch {
    globalRef.__executionMode = { ...DEFAULT };
  }
  return globalRef.__executionMode;
}

export async function writeMode(next: ModeState): Promise<ModeState> {
  globalRef.__executionMode = next;
  await mkdir(path.dirname(file()), { recursive: true });
  await writeFile(file(), JSON.stringify(next, null, 2), { mode: 0o600 });
  return next;
}

/**
 * The setups whose paper entries are sent as real orders (2026-12-30, Gaurav): B only, until a version of A
 * and C holds up on the backtest's check days - 14 months of backtest had both losing. A and C still trade on
 * paper, so their record keeps growing; only the real order is not sent. Both desks (Zerodha and Kotak) read it.
 */
export const LIVE_SETUPS: ReadonlySet<string> = new Set(["B"]);

/** Live entries go out only when all three hold. */
export async function liveEntriesOn(): Promise<boolean> {
  const state = await readMode();
  return liveAllowed() && state.mode === "live" && !state.halted;
}

/**
 * One desk's switch: where it lives on disk and which server setting allows it.
 *
 * The Zerodha desk's store is the functions above, unchanged. The Kotak desk (Stage 1 of the
 * Kotak move, 2026-12-21) has its own: its own file, its own KOTAK_LIVE_ALLOWED, its own cap -
 * so turning one broker on can never turn the other on, and a signal never buys twice by
 * accident once both accounts hold money.
 */
export interface ModeStore {
  /** The server setting that must be "true", by name - for the messages. */
  allowedVar: string;
  allowed: () => boolean;
  read: () => Promise<ModeState>;
  write: (next: ModeState) => Promise<ModeState>;
  entriesOn: () => Promise<boolean>;
  maxOpen: () => number;
}

export const kiteModeStore: ModeStore = {
  allowedVar: "LIVE_ALLOWED",
  allowed: liveAllowed,
  read: readMode,
  write: writeMode,
  entriesOn: liveEntriesOn,
  maxOpen: liveMaxOpen,
};

/**
 * The Kotak desk's switch, in `.kite/live-kotak/mode.json`.
 *
 *   KOTAK_LIVE_ALLOWED=true   without it the Kotak switch cannot be turned on
 *   KOTAK_LIVE_MAX_OPEN=1     Kotak positions open at once
 */
export const kotakModeStore: ModeStore = (() => {
  const ref = globalThis as typeof globalThis & { __kotakExecutionMode?: ModeState };
  const kotakFile = () => path.resolve(process.cwd(), RUNTIME_DIR, "live-kotak", "mode.json");
  const allowed = () => process.env.KOTAK_LIVE_ALLOWED?.trim().toLowerCase() === "true";
  const read = async (): Promise<ModeState> => {
    if (ref.__kotakExecutionMode) return ref.__kotakExecutionMode;
    try {
      const stored = JSON.parse(await readFile(kotakFile(), "utf8")) as Partial<ModeState>;
      ref.__kotakExecutionMode = {
        mode: stored.mode === "live" ? "live" : "paper",
        changedAt: stored.changedAt ?? null,
        halted: stored.halted ?? null,
      };
    } catch {
      ref.__kotakExecutionMode = { ...DEFAULT };
    }
    return ref.__kotakExecutionMode;
  };
  const write = async (next: ModeState): Promise<ModeState> => {
    ref.__kotakExecutionMode = next;
    await mkdir(path.dirname(kotakFile()), { recursive: true });
    await writeFile(kotakFile(), JSON.stringify(next, null, 2), { mode: 0o600 });
    return next;
  };
  return {
    allowedVar: "KOTAK_LIVE_ALLOWED",
    allowed,
    read,
    write,
    entriesOn: async () => {
      const state = await read();
      return allowed() && state.mode === "live" && !state.halted;
    },
    maxOpen: () => {
      const n = Number(process.env.KOTAK_LIVE_MAX_OPEN?.trim());
      return Number.isInteger(n) && n > 0 ? n : 1;
    },
  };
})();
