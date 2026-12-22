/**
 * The 2x account rule (2026-12-11, Gaurav's rule - every backtest, the paper desk and live).
 *
 * The trading account holds twice what the strategy uses: if the strategy trades with ₹20,000, the
 * account holds ₹40,000. The extra half is never used for a trade - it sits in the account as the
 * reserve for the day's M2M. So at every moment the premium held in open trades, plus the new
 * trade's, must fit in half the account. A trade that does not fit is skipped - never made room
 * for by closing another.
 *
 * The account is a number Gaurav sets (for now - reading it from the broker can come later):
 *
 *   PAPER_ACCOUNT_RUPEES         the paper desk's account (forward test)
 *   LIVE_ACCOUNT_RUPEES          the real account, for live orders
 *   KOTAK_LIVE_ACCOUNT_RUPEES    the Kotak account, for the Kotak desk's live orders (2026-12-22);
 *                                unset, it is LIVE_ACCOUNT_RUPEES, as before
 *
 * both in app/.env.local on the VPS. Unset, each falls back to DEFAULT_ACCOUNT_RUPEES and the desk
 * says so: paper ₹70,000 (his pick, 2026-12-11: ₹35,000 usable, ₹70,000 in all); live ₹40,000 (his
 * first example: ₹20,000 traded, ₹40,000 in the account).
 *
 * The backtest's half of the rule is backtest/ledger.py (ACCOUNT_MULTIPLE there too).
 */

/** The account holds this many times what trades may use. */
export const ACCOUNT_MULTIPLE = 2;

export type AccountKind = "paper" | "live" | "kotak";

/** Used when the setting is missing. */
export const DEFAULT_ACCOUNT_RUPEES: Record<AccountKind, number> = { paper: 70_000, live: 40_000, kotak: 40_000 };

const ENV: Record<AccountKind, string> = {
  paper: "PAPER_ACCOUNT_RUPEES",
  live: "LIVE_ACCOUNT_RUPEES",
  kotak: "KOTAK_LIVE_ACCOUNT_RUPEES",
};

/** Where a kind falls back to before the default: the Kotak account is the live one until set apart. */
const FALLBACK: Partial<Record<AccountKind, AccountKind>> = { kotak: "live" };

export interface Account {
  kind: AccountKind;
  /** The money in the account. */
  rupees: number;
  /** What trades may hold at once: the account over ACCOUNT_MULTIPLE. */
  usable: number;
  /** False when the setting is missing or not a positive number and the default is used. */
  set: boolean;
  /** Set when the number is another kind's setting (the Kotak account read from LIVE_ACCOUNT_RUPEES). */
  from?: string;
}

export function accountOf(kind: AccountKind, env: Record<string, string | undefined> = process.env): Account {
  const own = rupeesFrom(env[ENV[kind]]);
  const fallback = FALLBACK[kind];
  if (own == null && fallback) {
    const shared = accountOf(fallback, env);
    return { ...shared, kind, from: shared.set ? ENV[fallback] : undefined };
  }
  const rupees = own ?? DEFAULT_ACCOUNT_RUPEES[kind];
  return { kind, rupees, usable: rupees / ACCOUNT_MULTIPLE, set: own != null };
}

function rupeesFrom(raw: string | undefined): number | null {
  const cleaned = raw?.trim().replace(/[,_\s]/g, "");
  const n = cleaned ? Number(cleaned) : NaN;
  return Number.isFinite(n) && n > 0 ? n : null;
}

export interface CapitalCheck {
  ok: boolean;
  /** Premium already held in open trades. */
  held: number;
  /** The new trade's premium. */
  premium: number;
  usable: number;
  account: number;
}

/** Whether a new premium fits beside what open trades already hold, in half the account. */
export function checkCapital(account: Account, held: number, premium: number): CapitalCheck {
  return {
    ok: held + premium <= account.usable + 1e-9,
    held,
    premium,
    usable: account.usable,
    account: account.rupees,
  };
}

const inr = (v: number) => `₹${Math.round(v).toLocaleString("en-IN")}`;

/** One line for the desk's notes and alerts. */
export function describeCapital(c: CapitalCheck): string {
  return (
    `premium ${inr(c.premium)} + ${inr(c.held)} already open is over ${inr(c.usable)} ` +
    `(half the ${inr(c.account)} account - the other half is the M2M reserve)`
  );
}

/** The boot line: what the account is and where the number came from. */
export function describeAccount(a: Account): string {
  return (
    `${a.kind} account ${inr(a.rupees)} -> trades may hold ${inr(a.usable)} at once (2x account rule)` +
    (a.from ? ` - ${ENV[a.kind]} not set, using ${a.from}` : a.set ? "" : ` - ${ENV[a.kind]} not set, using the default`)
  );
}
