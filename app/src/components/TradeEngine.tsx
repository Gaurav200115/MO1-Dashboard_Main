"use client";

import { useEffect, useMemo, useState } from "react";
import type { AcFilters, AnalysisDoc, Grid, GridCell, Group, SplitStats, Stats, TradeCard, WhatIfRow } from "@/lib/backtest/analysis";

/**
 * Trade analytics & strategy optimization engine (2026-12-11).
 *
 * Pick a finished backtest run and press Analyse: the VPS worker computes everything once
 * (scripts/backtest/backtest/analysis.py) and stores it, and this tab only reads the result - one
 * section at a time, so it stays quick. It measures and suggests; it never changes a rule.
 */

interface RunRow {
  _id: string;
  status: string;
  setups?: string[];
  from: string;
  to: string;
  capitalRupees?: number | null;
}

const SECTIONS = [
  ["summary", "Summary"],
  ["trades", "Trades"],
  ["day", "Day report"],
  ["whatif", "What-if"],
  ["shapes", "Exit shapes"],
  ["filters", "A/C filters"],
  ["breakdowns", "Breakdowns"],
  ["market", "Market conditions"],
  ["montecarlo", "Monte Carlo"],
  ["desk", "Desk match"],
  ["compliance", "Rule check"],
] as const;
type Section = (typeof SECTIONS)[number][0];

const WHAT_IF_TITLES: Record<string, string> = {
  target: "W1 · Take-profit (u = one ladder step: ₹600 a lot for A/C, the ₹550 R for B)",
  stop: "W2 · Stop distance (x the trade's own stop)",
  breakeven: "W3 · Stop to cost once the trade is up …",
  rung: "W3 · Ladder step size (x today's step; break-even kept at the same rupees)",
};
const BREAKDOWN_TITLES: Record<string, string> = {
  leg: "Leg",
  pivot: "Pivot",
  side: "Side",
  entryHour: "Entry time",
  weekday: "Weekday",
  daysToExpiry: "Days to expiry",
  exitReason: "Exit reason",
  entryWay: "Entry way",
};
const SHAPE_LABELS: Record<string, string> = {
  now: "now · the trade's own rule",
  T2: "T2 · target +2R, no trail, no break-even",
  T3: "T3 · target +3R, no trail, no break-even",
  W2: "W2 · stop untouched to +2R, then 1R behind (+1R, +2R …)",
  W3: "W3 · stop untouched to +3R, then 1R behind (+2R, +3R …)",
};
const FILTER_LABELS: Record<string, string> = { niftyAgrees: "F1 NIFTY agrees", way1Only: "F3 way 1 only" };
const MARKET_TITLES: Record<string, string> = {
  gap: "NIFTY open vs previous close (known before entry)",
  vixLevel: "India VIX level at the open (known before entry)",
  vixChange: "India VIX open vs previous close (known before entry)",
  expiry: "Expiry (known before entry)",
  dayType: "NIFTY day type (known only after the close)",
};

async function load(id: string, light: boolean): Promise<AnalysisDoc | null> {
  const r = await fetch(`/api/backtest/analysis?run=${encodeURIComponent(id)}${light ? "&light=1" : ""}`, {
    cache: "no-store",
  });
  const body = (await r.json()) as { analysis?: AnalysisDoc | null; error?: string };
  if (body.error) throw new Error(body.error);
  return body.analysis ?? null;
}

export default function TradeEngine() {
  const [runs, setRuns] = useState<RunRow[] | null>(null);
  const [runId, setRunId] = useState<string>("");
  const [doc, setDoc] = useState<AnalysisDoc | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [section, setSection] = useState<Section>("summary");

  useEffect(() => {
    fetch("/api/backtest?list=1", { cache: "no-store" })
      .then(async (r) => {
        const body = (await r.json()) as { runs?: RunRow[]; error?: string };
        const done = (body.runs ?? []).filter((x) => x.status === "done");
        setRuns(done);
        // Opens on the newest run of the desk's own legs (A / B / C), else the newest run.
        setRunId((cur) => cur || (done.find((x) => x.setups?.some((s) => ["A", "B", "C"].includes(s))) ?? done[0])?._id || "");
      })
      .catch((err) => setError((err as Error).message));
  }, []);

  useEffect(() => {
    if (!runId) return;
    let stop = false;
    setDoc(null);
    setError(null);
    load(runId, false)
      .then((d) => !stop && setDoc(d))
      .catch((e) => !stop && setError((e as Error).message));
    return () => {
      stop = true;
    };
  }, [runId]);

  // While the worker is on it: poll the status only, then read the whole result once.
  const busy = doc?.status === "queued" || doc?.status === "running";
  useEffect(() => {
    if (!busy || !runId) return;
    const timer = setInterval(async () => {
      try {
        const light = await load(runId, true);
        if (light && light.status !== "queued" && light.status !== "running") {
          setDoc(light.status === "done" ? await load(runId, false) : light);
        } else if (light) setDoc(light);
      } catch (e) {
        setError((e as Error).message);
      }
    }, 4000);
    return () => clearInterval(timer);
  }, [busy, runId]);

  const analyse = async () => {
    setError(null);
    try {
      const r = await fetch("/api/backtest/analysis", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ run: runId }),
      });
      const body = (await r.json()) as { analysis?: AnalysisDoc; error?: string };
      if (body.error) setError(body.error);
      else if (body.analysis) setDoc(body.analysis);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const res = doc?.status === "done" ? doc.result : undefined;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="font-display text-[15px] font-semibold text-ink">Trade analytics &amp; strategy optimization</h2>
        <select
          value={runId}
          onChange={(e) => setRunId(e.target.value)}
          className="min-w-[280px] rounded-[4px] border border-line bg-surface px-2 py-1 font-mono text-[12px] text-ink"
        >
          {!runs ? <option>Loading runs…</option> : null}
          {runs?.length === 0 ? <option value="">No finished backtest runs</option> : null}
          {runs?.map((r) => (
            <option key={r._id} value={r._id}>
              {(r.setups ?? []).join(", ")} · {r.from} → {r.to}
              {r.capitalRupees ? ` · ₹${Math.round(r.capitalRupees / 1000)}k` : ""}
            </option>
          ))}
        </select>
        <button
          type="button"
          onClick={analyse}
          disabled={!runId || busy}
          className="rounded-[4px] border border-line bg-accentsoft px-3 py-1 text-[12px] font-semibold text-accent disabled:opacity-50"
        >
          {busy ? "Analysing…" : doc?.status === "done" ? "Analyse again" : "Analyse"}
        </button>
        <span className="text-[11px] text-faint">
          {doc?.status === "running" && doc.progress
            ? `${doc.progress.done} of ${doc.progress.total} trades`
            : doc?.status === "queued"
              ? "queued - the VPS worker takes it after any backtest run in progress"
              : doc?.status === "failed"
                ? `failed: ${doc.error}`
                : doc?.finishedAt
                  ? `analysed ${new Date(doc.finishedAt).toLocaleString("en-IN")}`
                  : runId && !doc
                    ? "not analysed yet"
                    : ""}
        </span>
      </div>
      {error ? <p className="text-[12px] text-neg">{error}</p> : null}

      {res ? (
        <>
          <nav className="flex flex-wrap gap-1 border-b border-line pb-2">
            {SECTIONS.map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setSection(key)}
                className={`rounded-[4px] px-2.5 py-1 text-[12px] ${
                  section === key ? "bg-accentsoft font-semibold text-accent" : "text-ink2 hover:bg-surface2"
                }`}
              >
                {label}
              </button>
            ))}
          </nav>

          {section === "summary" ? (
            <>
              <Box title="B3 · Summary after charges">
                <StatsTable rows={Object.entries(res.summary).map(([k, s]) => ({ key: k === "all" ? "All" : `Leg ${k}`, s }))} />
              </Box>
              <Box title="B5 · How far trades ran (best while open, in R)">
                <Facts
                  items={[
                    ...Object.entries(res.reach.reached ?? {}).map(
                      ([x, n]) => [`Reached +${x}R`, `${n} of ${res.reach.trades}`] as [string, string]
                    ),
                    ["Losers that were once +1R", `${res.reach.losersOnce1R ?? 0} of ${res.reach.losers ?? 0} losers`],
                    ["Average giveback (best − exit)", r2(res.reach.avgGivebackR)],
                    ["Went 1R+ further after the exit", String(res.reach.afterExit1R ?? 0)],
                  ]}
                />
              </Box>
              <Box title="B1 · Rule check">
                <p className="px-3 py-2 text-[12px] text-ink2">
                  {res.compliance.flagged === 0
                    ? `All ${res.compliance.checked} trades followed the rule.`
                    : `${res.compliance.flagged} of ${res.compliance.checked} trades flagged - see Rule check.`}
                </p>
              </Box>
            </>
          ) : null}

          {section === "trades" ? (
            <Box title="B2 · Every trade (R = the trade's own risk; MFE / MAE = best / worst while open)">
              <Cards cards={res.cards} />
            </Box>
          ) : null}

          {section === "day" ? <DayReport cards={res.cards} desk={res.deskMatch.days ?? []} /> : null}

          {section === "whatif" ? (
            <>
              <p className="text-[11.5px] text-muted">
                Each trade&apos;s exit replayed on the same option minutes with ONE setting changed ({res.whatIf.replayed} trades
                replayed{res.whatIf.notReplayed ? `, ${res.whatIf.notReplayed} not` : ""}). The trades taken stay the run&apos;s, so
                capital is not re-decided. Δ is against that leg&apos;s rule today (marked •). Few trades = treat as a hint, not a
                change.
              </p>
              {res.whatIf.grid ? (
                <StopTargetGrid g={res.whatIf.grid} legs={res.whatIf.legs} />
              ) : (
                <p className="text-[11.5px] text-muted">W4 stop × take-profit grid: press Analyse again - this analysis was made before it existed.</p>
              )}
              {Object.entries(res.whatIf.tables).map(([g, rows]) => (
                <Box key={g} title={WHAT_IF_TITLES[g] ?? g}>
                  <WhatIf rows={rows} legs={res.whatIf.legs} />
                </Box>
              ))}
            </>
          ) : null}

          {section === "shapes" ? (
            res.exitShapes ? (
              <SplitTable
                title="W5 · Exit shapes (R = the trade's own stop distance: its ATR stop for A / C, the ₹550 for B)"
                note={
                  <>
                    Every replayed trade under five exits, on the same option minutes, fills, spread and charges as the what-ifs. A
                    minute that touches the stop and the target counts as the stop. • = best ₹ a trade on the first ⅔ (only shapes
                    with {res.exitShapes.minTrades}+ trades there). Last ⅓ starts {res.exitShapes.checkFrom}.
                  </>
                }
                rows={res.exitShapes.shapes.map((s) => ({ label: SHAPE_LABELS[s.shape] ?? s.shape, s }))}
                legs={res.exitShapes.legs}
                best={res.exitShapes.best}
                minTrades={res.exitShapes.minTrades}
                wide
              />
            ) : (
              <p className="text-[12px] text-muted">
                {res.exitShapes === null ? "No trade could be replayed." : "Exit shapes: press Analyse again - this analysis was made before they existed."}
              </p>
            )
          ) : null}

          {section === "filters" ? (
            res.acFilters ? (
              <AcFilterTables f={res.acFilters} />
            ) : (
              <p className="text-[12px] text-muted">
                {res.acFilters === null ? "No A or C trades in this run." : "A/C filters: press Analyse again - this analysis was made before they existed."}
              </p>
            )
          ) : null}

          {section === "breakdowns"
            ? Object.entries(res.breakdowns).map(([k, rows]) =>
                rows.length ? (
                  <Box key={k} title={`B4 · By ${BREAKDOWN_TITLES[k] ?? k}`}>
                    <StatsTable rows={rows.map((g) => ({ key: g.key, s: g }))} />
                  </Box>
                ) : null
              )
            : null}

          {section === "market" ? (
            Object.keys(res.market.groups).length ? (
              <>
                <p className="text-[11.5px] text-muted">
                  Gap ±{res.market.rules?.gapPct}% · VIX low under {res.market.rules?.vixLowBelow}, high from{" "}
                  {res.market.rules?.vixHighFrom} (thirds of the archive&apos;s VIX opens) · VIX change ±
                  {res.market.rules?.vixChangePct}% · trend day = close − open ≥ {res.market.rules?.trendBodyOfRange} of the day&apos;s range.
                  Only &quot;known before entry&quot; groups can become a filter.
                </p>
                {Object.entries(res.market.groups).map(([k, rows]) => (
                  <Box key={k} title={`A4 · ${MARKET_TITLES[k] ?? k}`}>
                    <StatsTable rows={rows.map((g: Group) => ({ key: g.key, s: g }))} />
                  </Box>
                ))}
              </>
            ) : (
              <p className="text-[12px] text-muted">No NIFTY / India VIX minutes in the archive for these dates.</p>
            )
          ) : null}

          {section === "montecarlo" ? (
            res.monteCarlo ? (
              <Box title={`A3 · Monte Carlo - the ${res.monteCarlo.trades} results drawn again ${res.monteCarlo.paths} times`}>
                <Facts
                  items={[
                    ["Deepest fall, typical (p50)", rs(res.monteCarlo.drawdown.p50)],
                    ["Deepest fall, bad case (1 in 20)", rs(res.monteCarlo.drawdown.p95)],
                    ["Deepest fall, very bad (1 in 100)", rs(res.monteCarlo.drawdown.p99)],
                    ["Losing streak, typical / 1 in 20 / 1 in 100", `${res.monteCarlo.losingStreak.p50} / ${res.monteCarlo.losingStreak.p95} / ${res.monteCarlo.losingStreak.p99}`],
                    ["Final P&L, bad / typical / good", `${rs(res.monteCarlo.final.p5)} / ${rs(res.monteCarlo.final.p50)} / ${rs(res.monteCarlo.final.p95)}`],
                    ["Chance the whole set ends in a loss", `${res.monteCarlo.lossChancePct}%`],
                    ...(res.monteCarlo.drawdownPctOfAccount95 != null
                      ? ([["Bad-case fall as % of the account", `${res.monteCarlo.drawdownPctOfAccount95}%`]] as [string, string][])
                      : []),
                  ]}
                />
              </Box>
            ) : (
              <p className="text-[12px] text-muted">Too few trades for Monte Carlo.</p>
            )
          ) : null}

          {section === "desk" ? <DeskMatch m={res.deskMatch} /> : null}

          {section === "compliance" ? (
            <Box title={`B1 · Rule check - ${res.compliance.flagged} of ${res.compliance.checked} trades flagged`}>
              {res.compliance.flagged === 0 ? (
                <p className="px-3 py-2 text-[12px] text-ink2">
                  Every trade: entry before the cutoff, out by the flatten, stop of the rule&apos;s size, 1 a stock a day,
                  3 open at most, inside half the account, and its exit replayed to the same price and minute.
                </p>
              ) : (
                <Cards cards={res.cards.filter((c) => c.flags.length)} />
              )}
            </Box>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

function Box({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="overflow-x-auto rounded-[5px] border border-line">
      <h3 className="border-b border-line px-3 py-2 text-[11px] font-bold uppercase tracking-[0.13em] text-muted">{title}</h3>
      {children}
    </section>
  );
}

function Facts({ items }: { items: [string, string][] }) {
  return (
    <dl className="grid gap-x-6 gap-y-1 px-3 py-2 text-[12px] sm:grid-cols-2">
      {items.map(([k, v]) => (
        <div key={k} className="flex justify-between gap-3 border-b border-line py-1">
          <dt className="text-muted">{k}</dt>
          <dd className="font-mono text-ink">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

const TH = "px-3 py-1 text-right font-bold";
const TD = "px-3 py-1 text-right font-mono";

function StatsTable({ rows }: { rows: { key: string; s: Stats }[] }) {
  return (
    <table className="w-full border-collapse text-[12px]">
      <thead>
        <tr className="text-left text-[10px] uppercase tracking-[0.08em] text-muted">
          <th className="px-3 py-1 font-bold" />
          <th className={TH}>Trades</th>
          <th className={TH}>Win %</th>
          <th className={TH}>Net ₹</th>
          <th className={TH}>Per trade</th>
          <th className={TH}>Profit factor</th>
          <th className={TH}>Deepest fall</th>
          <th className={TH}>Losing streak</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(({ key, s }) => (
          <tr key={key} className={`border-t border-line ${s.lowSample ? "text-faint" : ""}`}>
            <td className="px-3 py-1">
              {key}
              {s.lowSample ? <span className="ml-1 text-[10px]">(too few)</span> : null}
            </td>
            <td className={TD}>{s.trades}</td>
            <td className={TD}>{s.winPct ?? "-"}</td>
            <td className={`${TD} ${tone(s.net)}`}>{rs(s.net)}</td>
            <td className={`${TD} ${tone(s.expectancy)}`}>{rs(s.expectancy)}</td>
            <td className={TD}>{s.pf ?? "-"}</td>
            <td className={TD}>{rs(s.maxDD)}</td>
            <td className={TD}>{s.losingStreak ?? "-"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function WhatIf({ rows, legs }: { rows: WhatIfRow[]; legs: string[] }) {
  const now = (leg: string) => rows.find((r) => r.nowFor.includes(leg))?.[leg] as Stats | undefined;
  return (
    <table className="w-full border-collapse text-[12px]">
      <thead>
        <tr className="text-left text-[10px] uppercase tracking-[0.08em] text-muted">
          <th className="px-3 py-1 font-bold">Setting</th>
          <th className={TH}>All: net ₹</th>
          <th className={TH}>Win %</th>
          <th className={TH}>Deepest fall</th>
          {legs.map((l) => (
            <th key={l} className={TH}>
              {l}: net ₹ (Δ)
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.label} className="border-t border-line">
            <td className="px-3 py-1">
              {r.label}
              {r.nowFor.length ? <span className="ml-1 text-accent">• now{r.nowFor.length < legs.length ? ` (${r.nowFor.join(",")})` : ""}</span> : null}
            </td>
            <td className={`${TD} ${tone(r.all.net)}`}>{rs(r.all.net)}</td>
            <td className={TD}>{r.all.winPct ?? "-"}</td>
            <td className={TD}>{rs(r.all.maxDD)}</td>
            {legs.map((l) => {
              const s = r[l] as Stats | undefined;
              const base = now(l);
              const d = s?.net != null && base?.net != null ? s.net - base.net : null;
              return (
                <td key={l} className={`${TD} ${tone(s?.net)}`}>
                  {rs(s?.net)}
                  {d ? <span className={`ml-1 text-[10.5px] ${tone(d)}`}>({d > 0 ? "+" : ""}{rs(d)})</span> : null}
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const PARTS = [
  ["full", "Whole run"],
  ["pick", "First ⅔ (pick)"],
  ["check", "Last ⅓ (check)"],
] as const;
type Part = (typeof PARTS)[number][0];

/** The leg selector and whole run / pick / check toggle of the split tables. */
function LegPart(p: { legs: string[]; leg: string; setLeg: (l: string) => void; part: Part; setPart: (p: Part) => void; allLabel?: string }) {
  return (
    <div className="flex flex-wrap items-center gap-3 px-3 pt-2 text-[12px]">
      <label className="flex items-center gap-1 text-muted">
        Leg
        <select value={p.leg} onChange={(e) => p.setLeg(e.target.value)} className="rounded-[4px] border border-line bg-surface px-2 py-1 font-mono text-ink">
          {["all", ...p.legs].map((l) => (
            <option key={l} value={l}>
              {l === "all" ? (p.allLabel ?? "All") : l}
            </option>
          ))}
        </select>
      </label>
      <div className="flex gap-1">
        {PARTS.map(([k, label]) => (
          <button
            key={k}
            type="button"
            onClick={() => p.setPart(k)}
            className={`rounded-[4px] px-2 py-1 ${p.part === k ? "bg-accentsoft font-semibold text-accent" : "text-ink2 hover:bg-surface2"}`}
          >
            {label}
          </button>
        ))}
      </div>
    </div>
  );
}

/** Rows scored on the whole run / first ⅔ / last ⅓ (exit shapes, A/C filters); `best` marks the pick per leg. */
function SplitTable(p: {
  title: string;
  note?: React.ReactNode;
  rows: { label: string; s: SplitStats }[];
  legs: string[];
  allLabel?: string;
  best?: Record<string, number | null>;
  minTrades: number;
  wide?: boolean;
}) {
  const [leg, setLeg] = useState("all");
  const [part, setPart] = useState<Part>("full");
  const best = p.best?.[leg];
  const pick = best == null ? null : p.rows[best];
  const f = (s?: Stats) => `win ${s?.winPct ?? "-"}%, ${rs(s?.expectancy)} a trade (${s?.trades ?? 0} trades)`;
  const heads = ["Trades", "Win %", "Net ₹", "Per trade", ...(p.wide ? ["Profit factor", "Avg win", "Avg loss", "Deepest fall"] : [])];
  return (
    <Box title={p.title}>
      <LegPart legs={p.legs} leg={leg} setLeg={setLeg} part={part} setPart={setPart} allLabel={p.allLabel} />
      {p.note ? <p className="px-3 pt-1 text-[11.5px] text-muted">{p.note}</p> : null}
      <table className="w-full border-collapse text-[12px]">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-[0.08em] text-muted">
            <th className="px-3 py-1 font-bold" />
            {heads.map((h) => (
              <th key={h} className={TH}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {p.rows.map((r, i) => {
            const s: Stats = r.s[part][leg] ?? { trades: 0 };
            const thin = s.lowSample || !s.trades;
            return (
              <tr key={r.label} className={`border-t border-line ${thin ? "text-faint" : ""}`}>
                <td className="px-3 py-1">
                  {r.label}
                  {i === best ? <span className="ml-1 text-accent">•</span> : null}
                </td>
                <td className={TD}>{s.trades}</td>
                <td className={TD}>{s.winPct ?? "-"}</td>
                <td className={`${TD} ${tone(s.net)}`}>{rs(s.net)}</td>
                <td className={`${TD} ${tone(s.expectancy)}`}>{rs(s.expectancy)}</td>
                {p.wide ? (
                  <>
                    <td className={TD}>{s.pf ?? "-"}</td>
                    <td className={TD}>{rs(s.avgWin)}</td>
                    <td className={TD}>{rs(s.avgLoss)}</td>
                    <td className={TD}>{rs(s.maxDD)}</td>
                  </>
                ) : null}
              </tr>
            );
          })}
        </tbody>
      </table>
      {p.best ? (
        <p className="px-3 py-2 text-[12px] text-ink2">
          {pick ? (
            <>
              Best ₹ a trade on the first ⅔: <b>{pick.label}</b> - first ⅔: {f(pick.s.pick[leg])} → last ⅓:{" "}
              <span className={tone(pick.s.check[leg]?.expectancy)}>{f(pick.s.check[leg])}</span>
            </>
          ) : (
            `Best on the first ⅔: none - under ${p.minTrades} trades there.`
          )}
        </p>
      ) : null}
    </Box>
  );
}

function AcFilterTables({ f }: { f: AcFilters }) {
  const name = (k: string) => (k === "roomToRun" ? `F2 room ≥ ${f.roomMinAtr} ATR` : (FILTER_LABELS[k] ?? k));
  return (
    <>
      <p className="text-[11.5px] text-muted">
        The A and C trades under their own exit (B untouched). F1: the last closed 5-min NIFTY candle at the entry closed above its
        21 EMA (A) / below it (C). F2: {f.roomMinAtr} or more 5-min ATRs from the entry price to the nearest of the day&apos;s pivots
        beyond it (none beyond = kept). F3: way 1 (re-break) entries only. Unknown, dropped wherever that filter is on: NIFTY{" "}
        {f.unknown.niftyAgrees ?? 0}, room {f.unknown.roomToRun ?? 0}, way {f.unknown.way1Only ?? 0}. Last ⅓ starts {f.checkFrom}.
      </p>
      <SplitTable
        title="F · Every combination of the filters (• = best ₹ a trade on the first ⅔)"
        rows={f.combos.map((c) => ({ label: c.filters.length ? c.filters.map(name).join(" + ") : "no filter", s: c }))}
        legs={f.legs}
        allLabel="A+C"
        best={f.best}
        minTrades={f.minTrades}
      />
      <SplitTable
        title="F2 · By room to the next pivot beyond the entry (5-min ATRs)"
        rows={f.room.map((r) => ({ label: r.bucket, s: r }))}
        legs={f.legs}
        allLabel="A+C"
        minTrades={f.minTrades}
      />
    </>
  );
}

function StopTargetGrid({ g, legs }: { g: Grid; legs: string[] }) {
  const [leg, setLeg] = useState("all");
  const [part, setPart] = useState<Part>("full");
  const cell = (stop: number, target: number | null) => g.cells.find((c) => c.stop === stop && c.target === target)!;
  const pair = (c: GridCell) => `stop ${c.stop}x, ${c.target == null ? "rule's own exit" : `take-profit ${c.target}u`}`;
  const picks = g.picks[leg];
  const line = (label: string, i: number | null | undefined, none: string) => {
    if (i == null) return <li>{label}: {none}</li>;
    const c = g.cells[i];
    const f = (s: Stats) => `win ${s.winPct ?? "-"}%, ${rs(s.expectancy)} a trade (${s.trades} trades)`;
    return (
      <li>
        {label}: <b>{pair(c)}</b> - first ⅔: {f(c.pick[leg])} → last ⅓: <span className={tone(c.check[leg].expectancy)}>{f(c.check[leg])}</span>
      </li>
    );
  };
  return (
    <Box title="W4 · Stop × take-profit, every pair (stop x the trade's own stop; take-profit in u)">
      <LegPart legs={legs} leg={leg} setLeg={setLeg} part={part} setPart={setPart} />
      <p className="px-3 pt-1 text-[11.5px] text-muted">
        Each cell: win % and ₹ a trade after charges. Green = win ≥ {g.goalWinPct}% and profitable. • = the rule today.
        The quantity stays the run&apos;s, so a 1.5x stop risks 1.5x the rupees; the ladder trail is unchanged. Last ⅓ starts{" "}
        {g.checkFrom}. Under {g.minTrades} trades is faint.
      </p>
      <table className="w-full border-collapse text-[12px]">
        <thead>
          <tr className="text-[10px] uppercase tracking-[0.08em] text-muted">
            <th className="px-3 py-1 text-left font-bold">Stop ↓ / take-profit →</th>
            {g.targets.map((t) => (
              <th key={String(t)} className={TH}>
                {t == null ? "rule's own" : `${t}u`}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {g.stops.map((s) => (
            <tr key={s} className="border-t border-line">
              <td className="px-3 py-1">{s}x</td>
              {g.targets.map((t) => {
                const c = cell(s, t);
                const st = c[part][leg];
                const goal = (st.winPct ?? 0) >= g.goalWinPct && (st.expectancy ?? 0) > 0;
                const thin = st.lowSample || !st.trades;          // no trades at all: greyed too
                return (
                  <td key={String(t)} className={`${TD} ${goal ? "bg-pos/15" : ""} ${thin ? "text-faint" : ""}`}>
                    <div>
                      {st.winPct ?? "-"}%{c.now ? <span className="ml-1 text-accent">•</span> : null}
                    </div>
                    <div className={`text-[10.5px] ${thin ? "" : tone(st.expectancy)}`}>{rs(st.expectancy)}</div>
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <ul className="space-y-1 px-3 py-2 text-[12px] text-ink2">
        {line("Best ₹ a trade on the first ⅔", picks?.bestExpectancy, `none - under ${g.minTrades} trades in the first ⅔.`)}
        {line(`Best ₹ a trade at ${g.goalWinPct}%+ win on the first ⅔`, picks?.bestAtGoal, `no pair reached ${g.goalWinPct}% with a profit on the first ⅔.`)}
        <li className="text-muted">
          A pair is only worth trying if it still holds on the last ⅓ - those days played no part in picking it.
        </li>
      </ul>
    </Box>
  );
}

const PAGE = 200;

function Cards({ cards }: { cards: TradeCard[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? cards : cards.slice(0, PAGE);
  return (
    <>
      <table className="w-full border-collapse text-[11.5px]">
        <thead>
          <tr className="text-left text-[9.5px] uppercase tracking-[0.08em] text-muted">
            {["Day", "In", "Out", "Stock", "Leg", "Pivot", "Way", "Exit", "Net ₹", "R", "MFE R", "MAE R", "Giveback R", "After exit R", "Flags"].map(
              (h) => (
                <th key={h} className="px-2 py-1 font-bold">
                  {h}
                </th>
              )
            )}
          </tr>
        </thead>
        <tbody>
          {shown.map((c) => (
            <tr key={c.id} className="border-t border-line">
              <td className="px-2 py-0.5 font-mono">{c.day}</td>
              <td className="px-2 py-0.5 font-mono">{c.in}</td>
              <td className="px-2 py-0.5 font-mono">{c.out}</td>
              <td className="px-2 py-0.5 font-mono">{c.symbol}</td>
              <td className="px-2 py-0.5">{c.leg}</td>
              <td className="px-2 py-0.5">{c.pivot ?? ""}</td>
              <td className="px-2 py-0.5">{c.path ?? ""}</td>
              <td className="px-2 py-0.5">{c.reason}</td>
              <td className={`px-2 py-0.5 text-right font-mono ${tone(c.net)}`}>{rs(c.net)}</td>
              <td className="px-2 py-0.5 text-right font-mono">{r2(c.r)}</td>
              <td className="px-2 py-0.5 text-right font-mono">{r2(c.mfeR)}</td>
              <td className="px-2 py-0.5 text-right font-mono">{r2(c.maeR)}</td>
              <td className="px-2 py-0.5 text-right font-mono">{r2(c.givebackR)}</td>
              <td className="px-2 py-0.5 text-right font-mono">{r2(c.afterR)}</td>
              <td className="px-2 py-0.5 text-neg">{c.flags.join("; ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {!all && cards.length > PAGE ? (
        <button type="button" onClick={() => setAll(true)} className="m-2 text-[11.5px] text-accent">
          Show all {cards.length} trades
        </button>
      ) : null}
    </>
  );
}

function DayReport({ cards, desk }: { cards: TradeCard[]; desk: NonNullable<AnalysisDoc["result"]>["deskMatch"]["days"] }) {
  const days = useMemo(() => [...new Set(cards.map((c) => c.day))].sort().reverse(), [cards]);
  const [day, setDay] = useState(days[0] ?? "");
  const todays = cards.filter((c) => c.day === day);
  const net = todays.reduce((s, c) => s + c.net, 0);
  const match = desk?.find((d) => d.day === day);
  return (
    <Box title="B6 · Day report">
      <div className="flex flex-wrap items-center gap-3 px-3 py-2 text-[12px]">
        <select value={day} onChange={(e) => setDay(e.target.value)} className="rounded-[4px] border border-line bg-surface px-2 py-1 font-mono">
          {days.map((d) => (
            <option key={d}>{d}</option>
          ))}
        </select>
        <span>
          {todays.length} trades · net <span className={tone(net)}>{rs(net)}</span> · {todays.filter((c) => c.flags.length).length} flagged
        </span>
        {match ? (
          <span className="text-muted">
            desk: {match.desk} paper trades, {match.matched} matched · live filled {match.liveFilled}
          </span>
        ) : null}
      </div>
      <Cards cards={todays} />
    </Box>
  );
}

function DeskMatch({ m }: { m: NonNullable<AnalysisDoc["result"]>["deskMatch"] }) {
  if (!m.applicable) return <p className="text-[12px] text-muted">This run is not the desk&apos;s rule - nothing to match.</p>;
  if (!m.days?.length) return <p className="text-[12px] text-muted">{m.note ?? "No days to compare."}</p>;
  const t = m.totals ?? {};
  return (
    <Box title={`A6 · Backtest vs the desk's paper trades of the same rule (from ${m.from})`}>
      <table className="w-full border-collapse text-[12px]">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-[0.08em] text-muted">
            <th className="px-3 py-1 font-bold">Day</th>
            <th className={TH}>Backtest</th>
            <th className={TH}>Desk</th>
            <th className={TH}>Matched</th>
            <th className="px-3 py-1 font-bold">Only backtest / only desk</th>
            <th className={TH}>Desk paid more (per unit)</th>
            <th className={TH}>Backtest ₹</th>
            <th className={TH}>Paper ₹</th>
            <th className={TH}>Live filled / sent · ₹</th>
          </tr>
        </thead>
        <tbody>
          <tr className="border-t border-line bg-sunken font-semibold">
            <td className="px-3 py-1">All</td>
            <td className={TD}>{t.backtest}</td>
            <td className={TD}>{t.desk}</td>
            <td className={TD}>{t.matched}</td>
            <td />
            <td />
            <td className={`${TD} ${tone(t.backtestPnl)}`}>{rs(t.backtestPnl)}</td>
            <td className={`${TD} ${tone(t.deskPnl)}`}>{rs(t.deskPnl)}</td>
            <td className={TD}>
              {t.liveFilled} / {t.liveSent} · {rs(t.livePnl)}
            </td>
          </tr>
          {m.days.map((d) => (
            <tr key={d.day} className="border-t border-line">
              <td className="px-3 py-1 font-mono">{d.day}</td>
              <td className={TD}>{d.backtest}</td>
              <td className={TD}>{d.desk}</td>
              <td className={TD}>{d.matched}</td>
              <td className="px-3 py-1 text-[11px]">
                {d.onlyBacktest.join(", ")}
                {d.onlyDesk.length ? <span className="text-muted"> / {d.onlyDesk.join(", ")}</span> : null}
              </td>
              <td className={TD}>{r2(d.entryGap)}</td>
              <td className={`${TD} ${tone(d.backtestPnl)}`}>{rs(d.backtestPnl)}</td>
              <td className={`${TD} ${tone(d.deskPnl)}`}>{rs(d.deskPnl)}</td>
              <td className={TD}>
                {d.liveFilled} / {d.liveSent} · {rs(d.livePnl)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Box>
  );
}

function rs(v: number | null | undefined): string {
  return v == null ? "-" : `₹${Math.round(v).toLocaleString("en-IN")}`;
}

function r2(v: number | null | undefined): string {
  return v == null ? "-" : v.toFixed(2);
}

function tone(v: number | null | undefined): string {
  return v == null || v === 0 ? "" : v > 0 ? "text-pos" : "text-neg";
}
