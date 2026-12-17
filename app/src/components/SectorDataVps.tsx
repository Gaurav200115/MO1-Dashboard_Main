"use client";

import { useCallback, useEffect, useState } from "react";
import type { Quadrant, VpsSectorView } from "@/lib/backtest/sectors";

/**
 * "Sector data (VPS)" — the sector chain rebuilt from the archive, which the -SEC1 / -SEC2 / -SEC6
 * backtest filters read. Not the live desk's chain: this one is built on the VPS from NSE's daily
 * bhavcopy (backtest/sectors.py), and the card says how closely the two agree.
 */

const QUADRANT_LABEL: Record<Quadrant, string> = {
  leading: "Leading",
  improving: "Improving",
  weakening: "Weakening",
  lagging: "Lagging",
};

const QUADRANT_TEXT: Record<Quadrant, string> = {
  leading: "text-pos",
  improving: "text-accent",
  weakening: "text-alert",
  lagging: "text-neg",
};

/** Map cells: one letter, coloured, so a sector's rotation reads along its row. */
const QUADRANT_CELL: Record<Quadrant, string> = {
  leading: "bg-pos/20 text-pos",
  improving: "bg-accent/20 text-accent",
  weakening: "bg-alert/20 text-alert",
  lagging: "bg-neg/20 text-neg",
};

const QUADRANT_LETTER: Record<Quadrant, string> = {
  leading: "L",
  improving: "I",
  weakening: "W",
  lagging: "G",
};

type Reply = VpsSectorView & { configured: boolean; error?: string };

function pct(value: number | null | undefined, places = 2): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toFixed(places)}%`;
}

function num(value: number | null | undefined, places = 2): string {
  return value == null || !Number.isFinite(value) ? "—" : value.toFixed(places);
}

function share(part: number | null, whole: number): string {
  return part == null || whole <= 0 ? "—" : `${Math.round((part / whole) * 100)}%`;
}

export default function SectorDataVps() {
  const [open, setOpen] = useState(false);
  const [reply, setReply] = useState<Reply | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [date, setDate] = useState<string | null>(null);
  const [showCheck, setShowCheck] = useState(false);

  const load = useCallback(async (day: string | null) => {
    try {
      const res = await fetch(`/api/backtest/sectors${day ? `?date=${day}` : ""}`, { cache: "no-store" });
      const body: Reply = await res.json();
      if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
      setReply(body);
      setError(null);
    } catch (err) {
      setError((err as Error).message);
    }
  }, []);

  useEffect(() => {
    if (open) void load(date);
  }, [open, date, load]);

  const meta = reply?.meta ?? null;
  const check = meta?.check ?? null;
  const dates = reply?.dates ?? [];
  const index = reply?.date ? dates.indexOf(reply.date) : -1;
  const nextSession = index >= 0 ? dates[index + 1] : undefined;

  return (
    <div className="rounded-[5px] border border-line bg-sunken">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full flex-wrap items-center gap-2 px-3 py-2 text-left"
        aria-expanded={open}
      >
        <span className="text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
          Sector data (VPS)
        </span>
        <span className="rounded-[3px] border border-accent px-1 py-px font-mono text-[9.5px] uppercase text-accent">
          rebuilt · backtest only · not live
        </span>
        <span className="text-[11px] text-faint">
          What the -SEC1 / -SEC2 / -SEC6 filters read: each sector&rsquo;s quadrant, rebuilt from the
          archive&rsquo;s daily NSE files.
        </span>
        <span className="ml-auto font-mono text-[11px] text-muted">{open ? "hide" : "show"}</span>
      </button>

      {!open ? null : error ? (
        <p className="px-3 pb-3 text-[12px] text-neg">Could not load the sector data: {error}</p>
      ) : !reply ? (
        <p className="px-3 pb-3 text-[12px] text-muted">Loading…</p>
      ) : !reply.configured ? (
        <p className="px-3 pb-3 text-[12px] text-muted">MongoDB is not configured.</p>
      ) : !meta ? (
        <p className="px-3 pb-3 text-[12px] text-muted">
          Not built yet. On the VPS, run{" "}
          <code className="font-mono text-[11px]">run.py sectors</code> in the backtest folder — or
          queue any -SEC run, which builds it first.
        </p>
      ) : (
        <div className="flex flex-col gap-4 px-3 pb-3">
          {/* What it is */}
          <p className="text-[11.5px] leading-relaxed text-muted">
            <strong className="font-semibold text-ink2">{meta.sessions}</strong> sessions,{" "}
            <span className="font-mono">{meta.from}</span> to <span className="font-mono">{meta.to}</span>{" "}
            · quadrants from <span className="font-mono">{meta.quadrantsFrom ?? "—"}</span> ·{" "}
            {meta.sectors.length} sector indices on {meta.universe} weighted stocks · built{" "}
            <span className="font-mono">{meta.builtAt.slice(0, 16).replace("T", " ")} UTC</span>
            <br />
            <span className="text-ink2">
              The last year only, rolling with the archive. A quadrant needs 108 sessions of history, so
              -SEC backtests can trade only from <span className="font-mono">{meta.quadrantsFrom ?? "—"}</span>;
              their trades on earlier days are refused.
            </span>
            <br />
            <span className="text-faint">
              {meta.method} Source: {meta.source}. No index (skipped by the filters):{" "}
              {meta.noIndex.join(", ") || "—"}.
            </span>
          </p>

          {/* The check against the live chain */}
          {check ? (
            <div className="flex flex-col gap-1.5">
              <p className="text-[11.5px] text-muted">
                Against the live desk&rsquo;s chain ({" "}
                <span className="font-mono">{check.from}</span> to <span className="font-mono">{check.to}</span>,{" "}
                {check.days} days): daily changes correlate{" "}
                <strong className="font-semibold text-ink2">{num(check.corr, 3)}</strong>, and the two give the
                same quadrant on{" "}
                <strong className="font-semibold text-ink2">
                  {check.quadrantSamePct == null ? "—" : `${check.quadrantSamePct.toFixed(1)}%`}
                </strong>{" "}
                of {check.quadrantDays} sector-days.{" "}
                <button
                  type="button"
                  onClick={() => setShowCheck((v) => !v)}
                  className="rounded-[4px] border border-line px-1.5 py-px text-[10.5px] text-muted hover:bg-surface2"
                >
                  {showCheck ? "hide by sector" : "by sector"}
                </button>
              </p>
              {showCheck ? (
                <table className="w-full max-w-[720px] border-collapse text-[11.5px]">
                  <thead>
                    <tr className="text-[10px] uppercase tracking-[0.1em] text-faint">
                      <th className="border-b border-line px-2 py-1 text-left font-semibold">Index</th>
                      <th className="border-b border-line px-2 py-1 text-right font-semibold">Days</th>
                      <th className="border-b border-line px-2 py-1 text-right font-semibold">Correlation</th>
                      <th className="border-b border-line px-2 py-1 text-right font-semibold">Mean gap</th>
                      <th className="border-b border-line px-2 py-1 text-right font-semibold">Same quadrant</th>
                    </tr>
                  </thead>
                  <tbody>
                    {check.bySector.map((r) => (
                      <tr key={r.sector}>
                        <td className="border-b border-line px-2 py-1 text-ink2">{r.sector}</td>
                        <td className="tnum border-b border-line px-2 py-1 text-right font-mono">{r.days}</td>
                        <td className="tnum border-b border-line px-2 py-1 text-right font-mono">{num(r.corr, 3)}</td>
                        <td className="tnum border-b border-line px-2 py-1 text-right font-mono">
                          {r.meanGapPct == null ? "—" : `${r.meanGapPct.toFixed(3)} pp`}
                        </td>
                        <td className="tnum border-b border-line px-2 py-1 text-right font-mono">
                          {r.quadrantSamePct == null
                            ? "—"
                            : `${r.quadrantSamePct.toFixed(0)}% of ${r.quadrantDays}`}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : null}
            </div>
          ) : (
            <p className="text-[11.5px] text-faint">No live chain to check against.</p>
          )}

          {/* One session */}
          <div className="flex flex-col gap-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[10px] font-bold uppercase tracking-[0.13em] text-muted">Session</span>
              <input
                type="date"
                value={reply.date ?? ""}
                min={dates[0]}
                max={dates[dates.length - 1]}
                onChange={(e) => setDate(e.target.value || null)}
                className="rounded-[4px] border border-line bg-surface px-2 py-0.5 font-mono text-[12px] text-ink"
              />
              <span className="text-[11px] text-faint">
                {nextSession
                  ? `A -SEC trade on ${nextSession} reads these quadrants (this session's close).`
                  : "The latest session: the next session's -SEC trades read these quadrants."}
                {date && reply.date !== date ? ` ${date} is not a session; showing ${reply.date}.` : ""}
              </span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-[11.5px]">
                <thead>
                  <tr className="text-[10px] uppercase tracking-[0.1em] text-faint">
                    <th className="border-b border-line px-2 py-1 text-left font-semibold">Index</th>
                    <th className="border-b border-line px-2 py-1 text-right font-semibold">Day</th>
                    <th className="border-b border-line px-2 py-1 text-right font-semibold">Adv / Dec</th>
                    <th className="border-b border-line px-2 py-1 text-right font-semibold">&gt; 50d</th>
                    <th className="border-b border-line px-2 py-1 text-right font-semibold">&gt; 200d</th>
                    <th className="border-b border-line px-2 py-1 text-right font-semibold">Turnover ₹cr</th>
                    <th className="border-b border-line px-2 py-1 text-right font-semibold">RS-Ratio</th>
                    <th className="border-b border-line px-2 py-1 text-right font-semibold">RS-Mom</th>
                    <th className="border-b border-line px-2 py-1 text-left font-semibold">Quadrant</th>
                  </tr>
                </thead>
                <tbody>
                  {reply.rows.map((r) => (
                    <tr key={r.sector}>
                      <td className="border-b border-line px-2 py-1 text-ink2">{r.sector}</td>
                      <td
                        className={`tnum border-b border-line px-2 py-1 text-right font-mono ${
                          r.changePct > 0 ? "text-pos" : r.changePct < 0 ? "text-neg" : "text-muted"
                        }`}
                      >
                        {pct(r.changePct)}
                      </td>
                      <td className="tnum border-b border-line px-2 py-1 text-right font-mono">
                        {r.advances} / {r.declines}
                      </td>
                      <td className="tnum border-b border-line px-2 py-1 text-right font-mono">
                        {share(r.above50, r.priced)}
                      </td>
                      <td className="tnum border-b border-line px-2 py-1 text-right font-mono">
                        {share(r.above200, r.priced)}
                      </td>
                      <td className="tnum border-b border-line px-2 py-1 text-right font-mono">
                        {r.turnover == null ? "—" : Math.round(r.turnover).toLocaleString("en-IN")}
                      </td>
                      <td className="tnum border-b border-line px-2 py-1 text-right font-mono">{num(r.rsRatio)}</td>
                      <td className="tnum border-b border-line px-2 py-1 text-right font-mono">
                        {num(r.rsMomentum)}
                      </td>
                      <td className="border-b border-line px-2 py-1">
                        {r.quadrant ? (
                          <span className={`font-semibold ${QUADRANT_TEXT[r.quadrant]}`}>
                            {QUADRANT_LABEL[r.quadrant]}
                            <span className="ml-1 font-mono text-[10px] font-normal text-faint">
                              {r.sessionsInQuadrant}d
                            </span>
                          </span>
                        ) : (
                          <span className="text-faint">{r.sector === "Nifty 200" ? "benchmark" : "—"}</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* The weekly map */}
          {reply.map.dates.length > 0 ? (
            <div className="flex flex-col gap-1.5">
              <p className="text-[11px] text-faint">
                Quadrant at each week&rsquo;s last close —{" "}
                {(Object.keys(QUADRANT_LETTER) as Quadrant[]).map((q) => (
                  <span key={q} className={`mr-2 font-mono ${QUADRANT_TEXT[q]}`}>
                    {QUADRANT_LETTER[q]} {QUADRANT_LABEL[q]}
                  </span>
                ))}
                · click a week to open that session above.
              </p>
              <div className="overflow-x-auto">
                <table className="border-collapse text-[10.5px]">
                  <thead>
                    <tr>
                      <th className="sticky left-0 bg-sunken px-2 py-0.5" />
                      {reply.map.dates.map((d) => (
                        <th
                          key={d}
                          className="px-px py-0.5 font-mono text-[9px] font-normal text-faint"
                          title={d}
                        >
                          <span className="inline-block [writing-mode:vertical-rl] rotate-180">{d.slice(2)}</span>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(reply.map.sectors)
                      .sort(([a], [b]) => a.localeCompare(b))
                      .map(([sector, cells]) => (
                        <tr key={sector}>
                          <td className="sticky left-0 whitespace-nowrap bg-sunken px-2 py-0.5 text-ink2">{sector}</td>
                          {cells.map((q, i) => (
                            <td key={reply.map.dates[i]} className="p-px">
                              <button
                                type="button"
                                title={`${sector} · ${reply.map.dates[i]} · ${q ? QUADRANT_LABEL[q] : "no quadrant"}`}
                                onClick={() => setDate(reply.map.dates[i])}
                                className={`block h-[18px] w-[18px] rounded-[2px] text-center font-mono text-[10px] leading-[18px] ${
                                  q ? QUADRANT_CELL[q] : "text-faint"
                                } ${reply.map.dates[i] === reply.date ? "outline outline-1 outline-ink" : ""}`}
                              >
                                {q ? QUADRANT_LETTER[q] : "·"}
                              </button>
                            </td>
                          ))}
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}
