"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import type { ArchiveCoverage, BacktestRun } from "@/lib/backtest/store";
import { DAY_LIMIT, takesDayLimit } from "@/lib/backtest/dayLimit";
import { ENTRY_UNTIL, ENTRY_UNTIL_CHOICES } from "@/lib/backtest/entryUntil";
import {
  bookFamily,
  instrumentOf,
  legOf,
  type Instrument,
  type SetupOption,
} from "@/lib/backtest/setups";

/**
 * Asking for a backtest, watching it run, and finding one that was already run.
 *
 * Nothing is replayed here. Pressing Run writes a queued row; the worker on the
 * VPS — the only process with the archive in reach — picks it up within its
 * poll interval. So the button does not "start" anything it can report on
 * immediately, and the panel is honest about that: a run sits at "Queued" until
 * the worker takes it.
 *
 * A run's id comes from the strategies and the dates alone, so asking twice for
 * the same thing lands on the row that already exists. That is the whole point
 * of the screen — the second ask shows the first answer instead of spending
 * twenty minutes reproducing it.
 */

interface Reply {
  configured: boolean;
  runs?: BacktestRun[];
  coverage?: { coverage: ArchiveCoverage; updatedAt: string } | null;
  setups?: SetupOption[];
  error?: string;
}

const DEFAULT_ACCOUNT = 70000;

/** While something is queued or running the worker is moving; look more often. */
const POLL_IDLE_MS = 30_000;
const POLL_BUSY_MS = 4_000;

const STATUS_TONE: Record<string, string> = {
  queued: "border-linestrong text-muted",
  running: "border-accent text-accent",
  done: "border-pos text-pos",
  failed: "border-neg text-neg",
};

export default function Backtest({ onOpenRun }: { onOpenRun?: (runId: string) => void }) {
  const [reply, setReply] = useState<Reply | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [instrument, setInstrument] = useState<Instrument>("STOCKS");
  const [picked, setPicked] = useState<string[]>([]);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  // The capital ledger's starting amount. Empty runs without a ledger, as before.
  // ₹70,000 in the account = ₹35,000 usable under the 2x account rule (his default, 2026-12-11).
  const [capital, setCapital] = useState(String(DEFAULT_ACCOUNT));
  // Lots grow with the balance: 1 lot per ₹35,000 (₹70,000 = 2 ...), never down.
  const [growLots, setGrowLots] = useState(false);
  // Realistic costs (backtest/costs.py): ticks of spread each way - 1 by default since the audit of
  // 2026-12-06 - and profits not traded with.
  const [spreadTicks, setSpreadTicks] = useState(1);
  const [fixedCapital, setFixedCapital] = useState(true);
  // No new trade once the day's closed trades have lost this much. Off unless ticked.
  const [limitOn, setLimitOn] = useState(false);
  const [dayLimit, setDayLimit] = useState(String(DAY_LIMIT.default));
  // Only the month's N most liquid option stocks, re-picked each month. Empty = every stock in the list.
  const [topStocks, setTopStocks] = useState("");
  // New entries until this time: 15:00 for every backtest, 13:00 to compare with live (lib/backtest/entryUntil.ts).
  const [entryUntil, setEntryUntil] = useState<string>(ENTRY_UNTIL.default);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await fetch("/api/backtest", { cache: "no-store" });
      const body: Reply = await res.json();
      if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
      setReply(body);
      setError(null);
    } catch (err) {
      setError((err as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const working = useMemo(
    () => (reply?.runs ?? []).some((r) => r.status === "queued" || r.status === "running"),
    [reply]
  );

  useEffect(() => {
    const id = setInterval(() => void load(), working ? POLL_BUSY_MS : POLL_IDLE_MS);
    return () => clearInterval(id);
  }, [load, working]);

  // Default to every leg the desk runs. One leg at a time is how you find out
  // which of them is carrying the result — but note the cap is desk-wide, so a
  // single leg on its own gets all three slots and had more room than it really
  // had. Backtest-only rules (ORB, the ADR legs) are never picked for you.
  useEffect(() => {
    if (reply?.setups && picked.length === 0) {
      setPicked(defaultPicks(reply.setups, instrument));
    }
  }, [reply, picked.length, instrument]);

  // Switching instrument starts that instrument's default legs and its own date
  // range (NIFTY's options and the stocks' are archived over different spans).
  function chooseInstrument(next: Instrument) {
    if (next === instrument) return;
    setInstrument(next);
    choose(defaultPicks(reply?.setups ?? [], next));
    setFrom("");
    setTo("");
    setNote(null);
  }

  // A rule made for an account of its own (the MTF swing: ₹1,20,000) fills it in when it is picked, and
  // the desk's default comes back when it is dropped. An amount typed by hand is left alone.
  function choose(ids: string[]) {
    const accountOf = (list: string[]) =>
      String((reply?.setups ?? []).find((s) => s.account && list.includes(s.setup))?.account ?? DEFAULT_ACCOUNT);
    if (capital === accountOf(picked)) setCapital(accountOf(ids));
    setPicked(ids);
  }

  const coverage = reply?.coverage?.coverage ?? null;
  // A NIFTY run reads NIFTY's options, so its dates are bounded by those.
  const nifty = instrument === "NIFTY";
  const options = (nifty ? coverage?.indexOptions : coverage?.options) ?? null;
  const range = useMemo(
    () => (options ? { from: options.from, to: options.to } : null),
    [options]
  );
  const bounds = boundsFor(reply?.setups ?? [], picked, coverage) ?? range;
  // The instruments with a rule to run (NIFTY: -NBATR since 2026-12-31; with none, its switch hides).
  const instruments = useMemo(
    () => INSTRUMENTS.filter((i) => (reply?.setups ?? []).some((s) => instrumentOf(s) === i.value)),
    [reply]
  );

  useEffect(() => {
    if (range && !from && !to) {
      setFrom(range.from);
      setTo(range.to);
    }
  }, [range, from, to]);

  const limitFits = takesDayLimit((reply?.setups ?? []).filter((s) => picked.includes(s.setup)));

  const outOfRange =
    bounds && from && to && (from < bounds.from || to > bounds.to);

  async function submit() {
    setBusy(true);
    setNote(null);
    try {
      const res = await fetch("/api/backtest", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          setups: picked,
          from,
          to,
          capital: capital.trim() === "" ? null : Number(capital),
          growLots: capital.trim() !== "" && growLots,
          spreadTicks,
          fixedCapital: capital.trim() !== "" && fixedCapital,
          dayLossLimit: limitOn && limitFits ? Number(dayLimit) : null,
          topStocks: limitFits && !nifty && topStocks.trim() !== "" ? Number(topStocks) : null,
          entryUntil: limitFits ? entryUntil : null,
        }),
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
      setNote(
        (body.created
          ? "Queued. The worker picks it up within half a minute."
          : body.run?.status === "done"
            ? "Already run — its result is below."
            : `Already ${body.run?.status}.`)
      );
      await load();
    } catch (err) {
      setNote(`Could not queue it: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="rounded-[7px] border border-line bg-surface">
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
        <h2 className="font-display text-[13px] font-bold tracking-[0.02em] text-ink">Backtest</h2>
        <p className="ml-auto max-w-[56ch] text-[10.5px] leading-snug text-faint">
          Replays the desk&rsquo;s own rules over the archived minute data on the VPS, priced on real
          option prices. Every run is kept, so asking the same question twice answers from the
          record instead of running again.
        </p>
      </div>

      {error ? (
        <p className="px-4 py-4 text-[12px] text-neg">Could not load runs: {error}</p>
      ) : !reply ? (
        <p className="px-4 py-4 text-[12px] text-muted">Loading…</p>
      ) : !reply.configured ? (
        <p className="px-4 py-4 text-[12px] text-muted">
          MongoDB is not configured, so there is nowhere to keep runs.
        </p>
      ) : (
        <div className="flex flex-col gap-5 px-4 py-4">
          <Ask
            instrument={instrument}
            instruments={instruments}
            onInstrument={chooseInstrument}
            setups={(reply.setups ?? []).filter((s) => instrumentOf(s) === instrument)}
            picked={picked}
            onPick={choose}
            from={from}
            to={to}
            onFrom={setFrom}
            onTo={setTo}
            capital={capital}
            onCapital={setCapital}
            growLots={growLots}
            onGrowLots={setGrowLots}
            spreadTicks={spreadTicks}
            onSpreadTicks={setSpreadTicks}
            fixedCapital={fixedCapital}
            onFixedCapital={setFixedCapital}
            limitOn={limitOn}
            onLimitOn={setLimitOn}
            dayLimit={dayLimit}
            onDayLimit={setDayLimit}
            limitFits={limitFits}
            topStocks={topStocks}
            onTopStocks={setTopStocks}
            entryUntil={entryUntil}
            onEntryUntil={setEntryUntil}
            coverage={coverage}
            outOfRange={!!outOfRange}
            busy={busy}
            note={note}
            onRun={submit}
          />
          <Runs runs={reply.runs ?? []} onOpenRun={onOpenRun} onChanged={load} />
        </div>
      )}
    </section>
  );
}

/**
 * The legs picked when an instrument is chosen: the desk's own live legs for
 * the stocks. Backtest-only rules are never picked for you.
 */
function defaultPicks(setups: SetupOption[], instrument: Instrument): string[] {
  if (instrument === "NIFTY") return [];
  return setups.filter((s) => !s.backtestOnly && instrumentOf(s) === "STOCKS").map((s) => s.setup);
}

/**
 * Strategy groups kept visible in the picker however old: every backtest rule
 * still in the code.
 */
const PINNED_BOOKS = ["atr-stop-600", "atr600-u", "desk-b-atr", "nifty-b-atr", "h1-option", "pm-afternoon"];
const isPinned = (book: string) => PINNED_BOOKS.includes(book) || book.startsWith("mtf-");

/** The MTF swing reads stock prices, which go back further than the options: their dates, else null. */
function boundsFor(setups: SetupOption[], picked: string[], coverage: ArchiveCoverage | null) {
  const chosen = setups.filter((s) => picked.includes(s.setup));
  return chosen.length > 0 && chosen.every((s) => s.trades) ? (coverage?.spot ?? null) : null;
}

/** What a leg buys, as shown beside it. */
function sideText(s: SetupOption): string {
  if (s.trades === "stock") return s.side === "SHORT" ? "short · stock" : "long · stock";
  return s.side === "LONG" ? "long · CE" : s.side === "SHORT" ? "short · PE" : "CE or PE";
}

const INSTRUMENTS: { value: Instrument; label: string; hint: string }[] = [
  { value: "STOCKS", label: "Stocks", hint: "NIFTY 200 stock options (the top 100 archived each month)" },
  { value: "NIFTY", label: "NIFTY", hint: "NIFTY's own weekly options" },
];

function Ask({
  instrument,
  instruments,
  onInstrument,
  setups,
  picked,
  onPick,
  from,
  to,
  onFrom,
  onTo,
  capital,
  onCapital,
  growLots,
  onGrowLots,
  spreadTicks,
  onSpreadTicks,
  fixedCapital,
  onFixedCapital,
  limitOn,
  onLimitOn,
  dayLimit,
  onDayLimit,
  limitFits,
  topStocks,
  onTopStocks,
  entryUntil,
  onEntryUntil,
  coverage,
  outOfRange,
  busy,
  note,
  onRun,
}: {
  instrument: Instrument;
  instruments: typeof INSTRUMENTS;
  onInstrument: (i: Instrument) => void;
  setups: SetupOption[];
  picked: string[];
  onPick: (ids: string[]) => void;
  from: string;
  to: string;
  onFrom: (v: string) => void;
  onTo: (v: string) => void;
  capital: string;
  onCapital: (v: string) => void;
  growLots: boolean;
  onGrowLots: (v: boolean) => void;
  spreadTicks: number;
  onSpreadTicks: (v: number) => void;
  fixedCapital: boolean;
  onFixedCapital: (v: boolean) => void;
  limitOn: boolean;
  onLimitOn: (v: boolean) => void;
  dayLimit: string;
  onDayLimit: (v: string) => void;
  /** False for the rules that hold for days or trade once: they have no such limit. */
  limitFits: boolean;
  /** Top stocks: the same rules as the limit (the desk's day replay) take it. */
  topStocks: string;
  onTopStocks: (v: string) => void;
  /** Entries until: the same rules as the limit take it; the desk's own 13:00 is the rule as live. */
  entryUntil: string;
  onEntryUntil: (v: string) => void;
  coverage: ArchiveCoverage | null;
  outOfRange: boolean;
  busy: boolean;
  note: string | null;
  onRun: () => void;
}) {
  const nifty = instrument === "NIFTY";
  const options = (nifty ? coverage?.indexOptions : coverage?.options) ?? null;
  const spotBounds = boundsFor(setups, picked, coverage);
  const bounds = spotBounds ?? options;
  const limited = limitOn && limitFits;
  // Top stocks picks among the month's stocks: NIFTY's legs trade the one index.
  const topFits = limitFits && !nifty;
  const top = topFits && topStocks.trim() !== "" ? Number(topStocks) : null;
  const topOk = top === null || (Number.isInteger(top) && top >= 1 && top <= 200);
  const ready =
    picked.length > 0 && !!from && !!to && from <= to && !busy && (!limited || Number(dayLimit) >= DAY_LIMIT.min) && topOk;

  // By default only the live legs, the two newest strategy groups and ATR600;
  // everything older sits behind "Show older". A picked leg always stays visible.
  const [showOlder, setShowOlder] = useState(false);
  const shown = useMemo(() => {
    const books = [...new Set(setups.filter((s) => s.backtestOnly).map((s) => s.book))];
    const keep = new Set(books.slice(-2));
    return setups.filter((s) => !s.backtestOnly || keep.has(s.book) || isPinned(s.book) || picked.includes(s.setup));
  }, [setups, picked]);
  const hidden = setups.length - shown.length;
  const listed = showOlder ? setups : shown;

  return (
    <div className="rounded-[5px] border border-line bg-sunken p-3">
      {instruments.length > 1 ? (
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <span className="text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
          Instrument
        </span>
        <div className="flex gap-1" role="radiogroup" aria-label="Instrument">
          {instruments.map((i) => (
            <button
              key={i.value}
              type="button"
              role="radio"
              aria-checked={instrument === i.value}
              title={i.hint}
              onClick={() => onInstrument(i.value)}
              className={`rounded-[4px] border px-2.5 py-1 text-[12px] ${
                instrument === i.value
                  ? "border-accent bg-accentsoft font-semibold text-accent"
                  : "border-line text-ink2 hover:bg-surface2"
              }`}
            >
              {i.label}
            </button>
          ))}
        </div>
        <span className="text-[11px] text-faint">
          {INSTRUMENTS.find((i) => i.value === instrument)?.hint}
        </span>
      </div>
      ) : null}
      <div className="mb-3 flex flex-wrap items-end gap-4">
        <fieldset className="flex flex-col gap-1.5">
          <legend className="mb-1 text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
            Setups
          </legend>
          {listed.map((s) => (
            <label
              key={s.setup}
              title={s.description}
              className="flex items-center gap-2 text-[12.5px] text-ink2"
            >
              <input
                type="checkbox"
                checked={picked.includes(s.setup)}
                onChange={(e) =>
                  onPick(
                    !e.target.checked
                      ? picked.filter((id) => id !== s.setup)
                      : // A run holds one book: ticking a leg drops any picked
                        // leg from another book (desk / ATR600 / NIFTY). ATR600 and
                        // ATR600U are one family: their legs stay, one version of
                        // each leg - ticking A-ATR600U drops A-ATR600.
                        [
                          ...picked.filter((id) => {
                            const book = setups.find((o) => o.setup === id)?.book;
                            if (book === s.book) return true;
                            return bookFamily(book) === bookFamily(s.book) && legOf(id) !== legOf(s.setup);
                          }),
                          s.setup,
                        ]
                  )
                }
              />
              <span className="font-mono font-semibold">{s.setup}</span>
              {s.label}
              <span
                className={`rounded-[3px] border px-1 py-px font-mono text-[9.5px] uppercase ${
                  s.side === "LONG"
                    ? "border-pos text-pos"
                    : s.side === "SHORT"
                      ? "border-neg text-neg"
                      : "border-linestrong text-muted"
                }`}
              >
                {sideText(s)}
              </span>
              <span className="font-mono text-[11px] text-faint">v{s.version}</span>
              {s.tag ? (
                <span className="rounded-[3px] border border-accent px-1 py-px font-mono text-[9.5px] font-semibold text-accent">
                  {s.tag}
                </span>
              ) : null}
              {s.backtestOnly ? (
                <span className="rounded-[3px] border border-accent px-1 py-px font-mono text-[9.5px] uppercase text-accent">
                  backtest only · own run
                </span>
              ) : null}
            </label>
          ))}
          {hidden > 0 || showOlder ? (
            <button
              type="button"
              onClick={() => setShowOlder((v) => !v)}
              className="mt-1 self-start rounded-[4px] border border-line px-2 py-0.5 text-[11px] text-muted hover:bg-surface2"
            >
              {showOlder ? "Hide older strategies" : `Show ${hidden} older strategies`}
            </button>
          ) : null}
        </fieldset>

        <label className="flex flex-col gap-1 text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
          From
          <input
            type="date"
            value={from}
            min={bounds?.from}
            max={bounds?.to}
            onChange={(e) => onFrom(e.target.value)}
            className="rounded-[4px] border border-line bg-surface px-2 py-1 font-mono text-[12px] font-normal normal-case tracking-normal text-ink"
          />
        </label>
        <label className="flex flex-col gap-1 text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
          To
          <input
            type="date"
            value={to}
            min={bounds?.from}
            max={bounds?.to}
            onChange={(e) => onTo(e.target.value)}
            className="rounded-[4px] border border-line bg-surface px-2 py-1 font-mono text-[12px] font-normal normal-case tracking-normal text-ink"
          />
        </label>

        <label
          className="flex flex-col gap-1 text-[10px] font-bold uppercase tracking-[0.13em] text-muted"
          title="Capital ledger: the money in the trading account. Trades may use only half of it - the other half stays in the account as the M2M reserve (the 2x account rule). A trade is taken only if its premium fits in that half less what open trades hold. Leave empty to run without a ledger."
        >
          Account ₹ (half used)
          <input
            type="number"
            min={1000}
            step={1000}
            value={capital}
            placeholder="no ledger"
            onChange={(e) => onCapital(e.target.value)}
            className="w-28 rounded-[4px] border border-line bg-surface px-2 py-1 font-mono text-[12px] font-normal normal-case tracking-normal text-ink"
          />
        </label>

        <label
          className={`flex items-center gap-1.5 self-end pb-1 text-[11.5px] ${capital.trim() === "" ? "text-faint" : "text-ink2"}`}
          title="1 lot per ₹35,000 of the usable half - ₹70,000 in the account (₹1,40,000 = 2 lots, ₹2,10,000 = 3 ...), read at each entry. Never comes down after a loss. Stop and ladder stay the same per lot (₹600 ladder = ₹600 a lot). Needs a capital."
        >
          <input
            type="checkbox"
            checked={growLots && capital.trim() !== ""}
            disabled={capital.trim() === ""}
            onChange={(e) => onGrowLots(e.target.checked)}
          />
          Lots grow with balance (1 per ₹70k account)
        </label>

        <label
          className={`flex items-center gap-1.5 self-end pb-1 text-[11.5px] ${capital.trim() === "" ? "text-faint" : "text-ink2"}`}
          title="Profits are not traded with: trades may use half the starting capital at most, however high the balance has run. A loss still shrinks what is available."
        >
          <input
            type="checkbox"
            checked={fixedCapital && capital.trim() !== ""}
            disabled={capital.trim() === ""}
            onChange={(e) => onFixedCapital(e.target.checked)}
          />
          Fixed capital
        </label>

        <label
          className="flex flex-col gap-1 text-[10px] font-bold uppercase tracking-[0.13em] text-muted"
          title="Realistic costs: every trade pays this many ticks (₹0.05) over the last price on entry and gets as many under it on exit - the bid/ask the archive cannot see - and the desk's step-cost check applies to every option rule. 0 = the old, cost-free fills."
        >
          Spread
          <select
            value={spreadTicks}
            onChange={(e) => onSpreadTicks(Number(e.target.value))}
            className="rounded-[4px] border border-line bg-surface px-2 py-1 font-mono text-[12px] font-normal normal-case tracking-normal text-ink"
          >
            <option value={0}>0 ticks</option>
            <option value={1}>1 tick each way</option>
            <option value={2}>2 ticks each way</option>
          </select>
        </label>

        <div
          className={`flex items-center gap-1.5 self-end pb-1 text-[11.5px] ${limitFits ? "text-ink2" : "text-faint"}`}
          title={
            limitFits
              ? "Once the day's closed trades have lost this much after charges, no new trade that day. Open trades run on to their own exits. Backtest only: paper and live have no such limit."
              : "For the desk's day trades only (A/B/C and their variants)"
          }
        >
          <label className="flex items-center gap-1.5">
            <input type="checkbox" checked={limited} disabled={!limitFits} onChange={(e) => onLimitOn(e.target.checked)} />
            Daily loss limit ₹
          </label>
          <input
            type="number"
            aria-label="Daily loss limit in rupees"
            min={DAY_LIMIT.min}
            step={500}
            value={dayLimit}
            disabled={!limited}
            onChange={(e) => onDayLimit(e.target.value)}
            className="w-20 rounded-[4px] border border-line bg-surface px-2 py-0.5 font-mono text-[12px] text-ink disabled:text-faint"
          />
        </div>

        <label
          className={`flex flex-col gap-1 text-[10px] font-bold uppercase tracking-[0.13em] ${topFits ? "text-muted" : "text-faint"}`}
          title={
            topFits
              ? "Only the N most liquid option stocks of each month, in the month's own liquidity ranking (the list its options were downloaded for), re-picked every month. Empty = every stock in the month's list. Backtest only."
              : "For the desk's day trades on stocks only (A/B/C and their variants)"
          }
        >
          <span>
            Top stocks <span className="font-normal normal-case tracking-normal">(by option liquidity, monthly)</span>
          </span>
          <input
            type="number"
            min={1}
            max={200}
            step={1}
            value={topStocks}
            placeholder="all"
            disabled={!topFits}
            onChange={(e) => onTopStocks(e.target.value)}
            className="w-20 rounded-[4px] border border-line bg-surface px-2 py-1 font-mono text-[12px] font-normal normal-case tracking-normal text-ink disabled:text-faint"
          />
        </label>

        <label
          className={`flex flex-col gap-1 text-[10px] font-bold uppercase tracking-[0.13em] ${limitFits ? "text-muted" : "text-faint"}`}
          title={
            limitFits
              ? "New entries until this time (the last on the minute before it): 15:00 for every backtest, or the desk's 13:00 to compare with live. Every trade is still closed at 15:15. Backtest only: paper and live keep 13:00."
              : "For the desk's day trades only (A/B/C and their variants) - the 1-hour swing and the MTF swing keep their own entry times"
          }
        >
          Entries until
          <select
            value={entryUntil}
            disabled={!limitFits}
            onChange={(e) => onEntryUntil(e.target.value)}
            className="rounded-[4px] border border-line bg-surface px-2 py-1 font-mono text-[12px] font-normal normal-case tracking-normal text-ink disabled:text-faint"
          >
            {ENTRY_UNTIL_CHOICES.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
        </label>

        <button
          type="button"
          disabled={!ready}
          onClick={onRun}
          className={`rounded-[4px] border px-3 py-1.5 text-[12.5px] font-semibold ${
            ready
              ? "border-accent bg-accentsoft text-accent hover:bg-accent hover:text-accentink"
              : "cursor-not-allowed border-line text-faint"
          }`}
        >
          {busy ? "Queueing…" : "Run"}
        </button>
      </div>

      {nifty ? (
        <IndexCoverage coverage={coverage} outOfRange={outOfRange} />
      ) : (
        <Coverage coverage={coverage} outOfRange={outOfRange} />
      )}
      {spotBounds ? (
        <p className="mt-2 text-[11.5px] text-muted">
          This one reads stock prices, so any dates from{" "}
          <span className="font-mono">{spotBounds.from}</span> to{" "}
          <span className="font-mono">{spotBounds.to}</span> can be picked. When the run is done, press{" "}
          <strong className="font-semibold text-ink2">Check</strong> on its row to see whether it passed.
        </p>
      ) : picked.length === 1 && !nifty ? (
        <p className="mt-2 text-[11.5px] text-muted">
          One leg on its own gets all three position slots. Run together, the legs compete for
          them and a stock already traded by one cannot be taken by another the same day — so the
          separate runs will not add up to the combined one.
        </p>
      ) : null}
      {note ? <p className="mt-2 text-[12px] text-ink2">{note}</p> : null}
    </div>
  );
}

/**
 * What the archive actually holds.
 *
 * Options are the binding constraint and the one worth saying out loud: spot
 * and the NSE files cover all ~200 stocks, options only the ~100 most liquid,
 * re-chosen every month. A range outside this comes back empty, and without
 * this line there is nothing on screen to explain why.
 */
function Coverage({
  coverage,
  outOfRange,
}: {
  coverage: ArchiveCoverage | null;
  outOfRange: boolean;
}) {
  if (!coverage) {
    return (
      <p className="text-[11.5px] text-muted">
        The worker has not reported what the archive holds yet. It publishes this when it starts,
        so this line fills in once <code className="font-mono text-[11px]">backtest-worker</code> is
        running on the VPS.
      </p>
    );
  }

  const o = coverage.options;
  if (!o) {
    return (
      <p className="text-[11.5px] text-neg">
        The archive holds no option minute data at all, so nothing can be backtested yet.
      </p>
    );
  }

  const months = coverage.months.slice(-6);
  return (
    <div className="flex flex-col gap-1">
      <p className={`text-[11.5px] ${outOfRange ? "text-neg" : "text-muted"}`}>
        Options cover <strong className="font-semibold text-ink2">{o.stocks}</strong> stocks from{" "}
        <span className="font-mono">{o.from}</span> to <span className="font-mono">{o.to}</span>
        {coverage.spot ? (
          <>
            {" "}
            · spot covers {coverage.spot.symbols} symbols from{" "}
            <span className="font-mono">{coverage.spot.from}</span>
          </>
        ) : null}
        {outOfRange ? " — the dates picked fall outside this." : ""}
      </p>
      {months.length > 0 ? (
        <p className="font-mono text-[10.5px] text-faint">
          {months
            .map((m) => `${m.month.slice(0, 7)} ${m.stocks} stocks / ${fmt(m.stockDays)} days`)
            .join("   ·   ")}
        </p>
      ) : null}
    </div>
  );
}

/** What the archive holds for the NIFTY runs (A/B/C on NIFTY, the opening range): NIFTY's own weekly options. */
function IndexCoverage({
  coverage,
  outOfRange,
}: {
  coverage: ArchiveCoverage | null;
  outOfRange: boolean;
}) {
  const o = coverage?.indexOptions ?? null;
  if (!o) {
    return (
      <p className="text-[11.5px] text-muted">
        No NIFTY option data has been reported yet. The downloader fetches it nightly as{" "}
        <code className="font-mono text-[11px]">index_options_1min</code>; this line fills in once
        the worker has seen it.
      </p>
    );
  }
  return (
    <p className={`text-[11.5px] ${outOfRange ? "text-neg" : "text-muted"}`}>
      NIFTY weekly options cover <strong className="font-semibold text-ink2">{fmt(o.days)}</strong>{" "}
      days from <span className="font-mono">{o.from}</span> to{" "}
      <span className="font-mono">{o.to}</span>
      {outOfRange ? " — the dates picked fall outside this." : ""}
    </p>
  );
}

function Runs({
  runs,
  onOpenRun,
  onChanged,
}: {
  runs: BacktestRun[];
  onOpenRun?: (runId: string) => void;
  onChanged: () => void;
}) {
  if (runs.length === 0) {
    return <p className="text-[12px] text-muted">No runs yet.</p>;
  }

  return (
    <div className="flex flex-col gap-2">
      <h3 className="text-[10px] font-bold uppercase tracking-[0.13em] text-muted">Past runs</h3>
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-[12px]">
          <thead>
            <tr className="border-b border-linestrong text-left text-[10px] uppercase tracking-[0.1em] text-muted">
              <th className="py-1 pr-3 font-bold">Range</th>
              <th className="py-1 pr-3 font-bold">Setups</th>
              <th className="py-1 pr-3 font-bold">State</th>
              <th className="py-1 pr-3 text-right font-bold">Trades</th>
              <th className="py-1 pr-3 text-right font-bold" title="Profit after estimated charges; before charges in small text under it">Net after charges</th>
              <th className="py-1 pr-3 text-right font-bold">Win</th>
              <th className="py-1 pr-3 text-right font-bold">PF</th>
              <th className="py-1 pr-3 text-right font-bold">Max DD</th>
              <th className="py-1 pr-3 font-bold">Gate</th>
              <th className="py-1" />
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <RunRow key={run._id} run={run} onOpenRun={onOpenRun} onChanged={onChanged} />
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function RunRow({
  run,
  onOpenRun,
  onChanged,
}: {
  run: BacktestRun;
  onOpenRun?: (runId: string) => void;
  onChanged: () => void;
}) {
  const s = run.summary;
  // The real result: after charges where the run stored them, before charges otherwise.
  const real = s ? (s.netAfterCharges ?? s.net) : null;
  const gate = run.gateCounts ?? {};
  const approx = gate.approx ?? 0;
  const [openDetail, setOpenDetail] = useState(false);
  const [openCheck, setOpenCheck] = useState(false);

  async function remove() {
    if (!window.confirm(`Delete this run (${run.from} to ${run.to}) and its trades?`)) return;
    await fetch(`/api/backtest?run=${encodeURIComponent(run._id)}`, { method: "DELETE" });
    onChanged();
  }

  return (
    <>
    <tr className="border-b border-line align-top">
      <td className="py-1.5 pr-3 font-mono text-[11.5px] text-ink2">
        {run.from} → {run.to}
      </td>
      <td className="py-1.5 pr-3 font-mono text-[11.5px] text-ink2">
        {(run.setups ?? []).join(" ") || run.strategyIds.map(short).join(", ")}
        {run.spreadTicks ? (
          <span
            className="ml-2 rounded-[3px] border border-line px-1 py-px text-[9.5px] text-ink2"
            title={`Realistic costs: ${run.spreadTicks} tick(s) of spread each way and the step-cost check on every option rule`}
          >
            spread {run.spreadTicks}t
          </span>
        ) : null}
        {run.capitalRupees ? (
          <span
            className="ml-2 rounded-[3px] border border-accent px-1 py-px text-[9.5px] text-accent"
            title={run.ledger ? `Ledger: ₹${Math.round(run.ledger.capital).toLocaleString("en-IN")} → ₹${Math.round(run.ledger.final).toLocaleString("en-IN")}, ${run.ledger.skipped} trades skipped for capital` : "Capital ledger"}
          >
            ₹{Math.round(run.capitalRupees / 1000)}k ledger{run.lotStepRupees ? " · lots grow" : ""}
            {run.fixedCapital ? " · fixed" : ""}
          </span>
        ) : null}
        {run.dayLossLimitRupees ? (
          <span
            className="ml-2 rounded-[3px] border border-line px-1 py-px text-[9.5px] text-ink2"
            title="No new trade once the day's closed trades had lost this much after charges"
          >
            day limit ₹{fmt(run.dayLossLimitRupees)}
          </span>
        ) : null}
        {run.topStocks ? (
          <span
            className="ml-2 rounded-[3px] border border-line px-1 py-px text-[9.5px] text-ink2"
            title={`Only the ${run.topStocks} most liquid option stocks of each month${Object.entries(run.topStocksByMonth ?? {})
              .map(([month, stocks]) => `\n${month}: ${stocks.length} - ${stocks.join(", ")}`)
              .join("")}`}
          >
            top {run.topStocks}
          </span>
        ) : null}
        {run.entryUntilIst ? (
          <span
            className="ml-2 rounded-[3px] border border-line px-1 py-px text-[9.5px] text-ink2"
            title={`New entries until ${run.entryUntilIst}${run.entryUntilIst === ENTRY_UNTIL.own ? " - the desk's own time" : " instead of the desk's 13:00"}; every trade closed at 15:15`}
          >
            till {run.entryUntilIst}
          </span>
        ) : null}
      </td>
      <td className="py-1.5 pr-3">
        <span
          className={`rounded-[3px] border px-1.5 py-px text-[10px] uppercase tracking-[0.1em] ${
            STATUS_TONE[run.status] ?? "border-line text-muted"
          }`}
        >
          {run.status}
        </span>
        {run.status === "running" && run.progress?.total ? (
          <span className="ml-2 font-mono text-[10.5px] text-faint">
            {run.progress.done}/{run.progress.total} · {run.progress.day}
          </span>
        ) : null}
        {run.status === "failed" && run.error ? (
          <span className="ml-2 text-[10.5px] text-neg">{run.error.slice(0, 80)}</span>
        ) : null}
      </td>
      <td className="py-1.5 pr-3 text-right font-mono">{s ? fmt(s.trades) : "—"}</td>
      <td
        className={`py-1.5 pr-3 text-right font-mono ${
          s ? (real! > 0 ? "text-pos" : real! < 0 ? "text-neg" : "text-muted") : "text-muted"
        }`}
        title={
          s?.netAfterCharges != null
            ? `${run.chargesBroker ?? "Zerodha"} estimated charges: ₹${Math.round(s.charges ?? 0)}. Profit factor after charges ${s.profitFactorAfterCharges != null ? s.profitFactorAfterCharges.toFixed(2) : "—"}, drawdown ${money(s.maxDrawdownAfterCharges ?? 0)}`
            : "This run was made before charges were stored — the figure is before charges"
        }
      >
        {s ? money(real!) : "—"}
        {s ? (
          <div className="text-[10px] text-muted">
            {s.netAfterCharges != null
              ? `${money(s.net)} before charges · ${run.chargesBroker ?? "Zerodha"}`
              : "before charges (none stored)"}
          </div>
        ) : null}
      </td>
      <td className="py-1.5 pr-3 text-right font-mono">
        {s?.winRate != null ? `${Math.round(s.winRate * 100)}%` : "—"}
      </td>
      <td className="py-1.5 pr-3 text-right font-mono">
        {s?.profitFactor != null ? s.profitFactor.toFixed(2) : "—"}
      </td>
      <td className="py-1.5 pr-3 text-right font-mono text-neg">
        {s ? money(s.maxDrawdown) : "—"}
      </td>
      <td className="py-1.5 pr-3 font-mono text-[10.5px] text-faint">
        {run.status === "done" ? (
          <span title="Trades the live book gate would almost certainly have allowed / that rested on the liquidity approximation / signals refused">
            {gate.clear ?? 0}c {approx}a {gate.rejected ?? 0}r
          </span>
        ) : (
          "—"
        )}
      </td>
      <td className="py-1.5 text-right">
        {run.status === "done" && run.bySetup && Object.keys(run.bySetup).length > 1 ? (
          <button
            type="button"
            onClick={() => setOpenDetail((v) => !v)}
            title="Each leg's own figures"
            className="mr-1 rounded-[4px] border border-line px-2 py-0.5 text-[11.5px] text-ink2 hover:bg-surface2"
          >
            {openDetail ? "Hide legs" : "Legs"}
          </button>
        ) : null}
        {run.status === "done" && run.ideaCheck?.length ? (
          <button
            type="button"
            onClick={() => setOpenCheck((v) => !v)}
            title="Did this idea pass its marks?"
            className="mr-1 rounded-[4px] border border-accent px-2 py-0.5 text-[11.5px] text-accent hover:bg-accentsoft"
          >
            {openCheck ? "Hide check" : "Check"}
          </button>
        ) : null}
        {run.status === "done" && onOpenRun ? (
          <button
            type="button"
            onClick={() => onOpenRun(run._id)}
            className="rounded-[4px] border border-line px-2 py-0.5 text-[11.5px] text-ink2 hover:bg-surface2"
          >
            Open
          </button>
        ) : null}
        <button
          type="button"
          onClick={remove}
          title="Delete this run and its trades"
          className="ml-1 rounded-[4px] border border-line px-2 py-0.5 text-[11.5px] text-muted hover:border-neg hover:text-neg"
        >
          ×
        </button>
      </td>
    </tr>
    {openCheck && run.ideaCheck ? (
      <tr className="border-b border-line bg-sunken">
        <td colSpan={10} className="px-3 py-2">
          <pre className="overflow-x-auto font-mono text-[11.5px] leading-relaxed text-ink2">
            {run.ideaCheck.join("\n")}
          </pre>
        </td>
      </tr>
    ) : null}
    {openDetail && run.bySetup ? (
      <tr className="border-b border-line bg-sunken">
        <td colSpan={10} className="px-3 py-2">
          <table className="w-full border-collapse text-[11.5px]">
            <tbody>
              {Object.entries(run.bySetup).map(([setup, st]) => (
                <tr key={setup}>
                  <td className="py-0.5 pr-3 font-mono font-semibold">{setup}</td>
                  <td className="py-0.5 pr-3 text-muted">{st.signals} signals</td>
                  <td className="py-0.5 pr-3 font-mono">{fmt(st.trades)} trades</td>
                  <td
                    className={`py-0.5 pr-3 font-mono ${
                      (st.netAfterCharges ?? st.net) > 0 ? "text-pos" : (st.netAfterCharges ?? st.net) < 0 ? "text-neg" : "text-muted"
                    }`}
                  >
                    {money(st.netAfterCharges ?? st.net)}
                    <span className="ml-1 text-[10px] text-muted">
                      {st.netAfterCharges != null ? `after charges (${money(st.net)} before)` : "before charges"}
                    </span>
                  </td>
                  <td className="py-0.5 pr-3 font-mono">
                    {st.winRate != null ? `${Math.round(st.winRate * 100)}% win` : "—"}
                  </td>
                  <td className="py-0.5 pr-3 font-mono">
                    PF {st.profitFactor != null ? st.profitFactor.toFixed(2) : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-1 text-[10.5px] text-faint">
            These are the legs as they ran <em>together</em>, competing for the same three slots.
            A leg replayed on its own will not match its row here.
          </p>
        </td>
      </tr>
    ) : null}
    </>
  );
}

function short(id: string): string {
  return id.replace("-retrace-21ema", "");
}

function fmt(n: number): string {
  return n.toLocaleString("en-IN");
}

function money(n: number): string {
  return `${n < 0 ? "−" : "+"}₹${Math.abs(Math.round(n)).toLocaleString("en-IN")}`;
}
