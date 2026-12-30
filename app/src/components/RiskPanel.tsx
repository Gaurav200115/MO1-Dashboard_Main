"use client";

import { useEffect, useMemo, useState } from "react";
import type { DeskRunDays } from "@/lib/backtest/store";
import { DASH, grouped } from "@/lib/format";
import { fmtDay, type AnalysedTrade } from "@/lib/strategy/analysis";
import { istDate } from "@/lib/strategy/ist";
import { dayRisk, netByDay, VAR_MIN_DAYS, type DayRisk } from "@/lib/strategy/risk";

/** Below this share of the paper account, a backtest's account has skipped trades paper would take. */
const SMALL_ACCOUNT = 0.75;

/**
 * Value at Risk: what a normal bad day costs, what the worse ones cost, and - on the paper record -
 * how much of it today has used. It only reads: nothing here stops a trade.
 *
 * The paper record of one rule version is short, so it is measured against the longest backtest of
 * that same rule (/api/risk).
 */
export default function RiskPanel({
  rows,
  all,
  runCapital,
}: {
  /** The trades the page's filters leave. */
  rows: AnalysedTrade[];
  /** Every closed trade: today's result is the whole desk's. */
  all: AnalysedTrade[];
  /** A backtest run's account (null when it had none); undefined on the paper record. */
  runCapital?: number | null;
}) {
  const paper = runCapital === undefined;
  const [yardstick, setYardstick] = useState<{ run: DeskRunDays | null; account: number | null; error: string | null } | null>(null);

  useEffect(() => {
    if (!paper) return;
    let alive = true;
    fetch("/api/risk", { cache: "no-store" })
      .then(async (r) => {
        const body = (await r.json()) as { yardstick?: DeskRunDays | null; account?: number; error?: string };
        if (!r.ok) throw new Error(body.error ?? `HTTP ${r.status}`);
        if (alive) setYardstick({ run: body.yardstick ?? null, account: body.account ?? null, error: null });
      })
      .catch((err: unknown) => {
        if (alive) setYardstick({ run: null, account: null, error: err instanceof Error ? err.message : "not available" });
      });
    return () => {
      alive = false;
    };
  }, [paper]);

  const shown = useMemo(() => dayRisk(netByDay(rows)), [rows]);
  const run = paper ? (yardstick?.run ?? null) : null;
  const desk = useMemo(() => (run ? dayRisk(run.days) : null), [run]);
  const today = useMemo(() => {
    const day = istDate(Date.now());
    const closed = all.filter((a) => a.date === day);
    return { trades: closed.length, net: closed.reduce((sum, a) => sum + a.profit - a.charges, 0) };
  }, [all]);

  const main = paper ? desk : shown;
  const capital = paper ? yardstick?.account : runCapital;
  // The paper desk always trades with its full account; a backtest whose account ran down could not.
  const ranLow = paper && run?.low != null && capital != null && run.low < SMALL_ACCOUNT * capital ? run.low : null;
  // A rule whose bad days still end in profit has nothing at risk by this measure.
  const atRisk = main?.cut == null ? null : Math.max(0, -main.cut);

  return (
    <section className="overflow-hidden rounded-md border border-line bg-surface">
      <div className="border-b border-line px-4 py-2.5">
        <h2 className="font-display text-[10px] font-bold uppercase tracking-[0.13em] text-muted">Value at Risk, one day</h2>
      </div>

      <div className="flex flex-col gap-3 px-4 py-3">
        <p className="max-w-[86ch] text-[12.5px] leading-snug text-ink2">
          {atRisk != null ? (
            <>
              On 95 of 100 trading days the loss should stay under{" "}
              <strong className="tnum font-mono font-semibold text-ink">₹{grouped(Math.round(atRisk))}</strong>
              {capital ? ` (${((atRisk / capital) * 100).toFixed(0)}% of the ₹${grouped(capital)} account)` : null}. About one day a month is worse.
            </>
          ) : paper ? (
            yardstick === null ? (
              "Loading the backtest of the live rule…"
            ) : yardstick.error ? (
              `The backtest of the live rule could not be read: ${yardstick.error}`
            ) : (
              "No backtest of today's live rule yet. Run setups A, B and C together on the Backtest page with a spread of 1 tick, and its VaR shows here."
            )
          ) : (
            `VaR needs at least ${VAR_MIN_DAYS} days with trades.`
          )}
        </p>

        {ranLow != null ? (
          <p className="max-w-[86ch] text-[12px] leading-snug text-alert">
            The real figure can be higher: in this backtest the account fell to ₹{grouped(Math.round(ranLow))}, so it could afford fewer trades than the
            paper desk takes.
          </p>
        ) : null}

        {paper && atRisk != null ? <Today net={today.net} trades={today.trades} atRisk={atRisk} /> : null}

        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-[12px]">
            <thead>
              <tr className="text-[10px] uppercase tracking-[0.08em] text-muted">
                <th className="py-1.5 pr-3 text-left font-medium">Read from</th>
                <Head>Days</Head>
                <Head hint="About one day in 20 is this bad or worse">VaR (95%)</Head>
                <Head hint="The average of the days at or beyond the VaR">Average beyond it</Head>
                <Head>Worst day</Head>
              </tr>
            </thead>
            <tbody>
              {desk ? <Row label="Backtest of the live rule" risk={desk} /> : null}
              {shown ? <Row label={paper ? "Paper, trades shown" : "This run, trades shown"} risk={shown} /> : null}
            </tbody>
          </table>
        </div>

        <p className="max-w-[86ch] text-[11px] leading-snug text-muted">
          {main?.check
            ? `Check: the VaR of the 100 days before was exceeded on ${main.check.exceeded} of ${main.check.days} days (${((main.check.exceeded / main.check.days) * 100).toFixed(1)}%; about 5% is expected). `
            : null}
          Closed trades, after charges, on days with trades. The filters above change only the “trades shown” row.
        </p>
      </div>
    </section>
  );
}

function Today({ net, trades, atRisk }: { net: number; trades: number; atRisk: number }) {
  if (trades === 0) return <p className="text-[12.5px] text-muted">Today: no closed trades yet.</p>;
  const used = net < 0 && atRisk > 0 ? -net / atRisk : 0;
  return (
    <div className="max-w-[420px] text-[12.5px]">
      <p className="text-ink2">
        Today: <span className={`tnum font-mono font-semibold ${net < 0 ? "text-neg" : "text-pos"}`}>{rupees(net)}</span> on {trades} closed{" "}
        {trades === 1 ? "trade" : "trades"}
        {net < 0 ? (used > 1 ? ", worse than the VaR" : `, ${Math.round(used * 100)}% of the VaR`) : null}
      </p>
      {used > 0 ? (
        <div className="mt-1.5 h-[7px] overflow-hidden rounded-[2px] bg-sunken" aria-hidden>
          <div className="h-full rounded-[2px] bg-neg" style={{ width: `${Math.min(100, used * 100)}%` }} />
        </div>
      ) : null}
    </div>
  );
}

function Row({ label, risk }: { label: string; risk: DayRisk }) {
  return (
    <tr className="border-t border-line align-top">
      <td className="py-1.5 pr-3">
        {label}
        <span className="block text-[10.5px] text-muted">
          {dated(risk.from)} to {dated(risk.to)}
        </span>
      </td>
      <Cell>{risk.days}</Cell>
      <Cell note={risk.cut == null ? `needs ${VAR_MIN_DAYS} days` : undefined}>{risk.cut == null ? DASH : rupees(risk.cut)}</Cell>
      <Cell note={risk.beyond ? `${risk.beyond.days} ${risk.beyond.days === 1 ? "day" : "days"}` : undefined}>
        {risk.beyond ? rupees(risk.beyond.net) : DASH}
      </Cell>
      <Cell note={dated(risk.worst.date)}>{rupees(risk.worst.net)}</Cell>
    </tr>
  );
}

function Head({ children, hint }: { children: React.ReactNode; hint?: string }) {
  return (
    <th title={hint} className="whitespace-nowrap px-3 py-1.5 text-right font-medium">
      {children}
    </th>
  );
}

function Cell({ children, note }: { children: React.ReactNode; note?: string }) {
  return (
    <td className="tnum whitespace-nowrap px-3 py-1.5 text-right font-mono">
      {children}
      {note ? <span className="block text-[10.5px] text-muted">{note}</span> : null}
    </td>
  );
}

function rupees(v: number): string {
  const r = Math.round(v);
  return `${r < 0 ? "−" : "+"}₹${grouped(Math.abs(r))}`;
}

/** "Fri 20 Nov 2026": the records run over more than one year. */
function dated(date: string): string {
  return `${fmtDay(date)} ${date.slice(0, 4)}`;
}
