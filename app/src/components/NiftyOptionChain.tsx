"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { fmtCompact, grouped } from "@/lib/format";
import { greeks, impliedVol, RATE, syntheticForward, yearsToExpiry, type Greeks } from "@/lib/marketdata/optionMath";
import type { NiftyChainContract, NiftyChainDate, NiftyChainDay } from "@/lib/marketdata/types";
import { q, useExplorer } from "@/lib/marketdata/useExplorer";
import { dayLabel } from "./OiMonth";
import { Segmented } from "./OptionChain";

/**
 * History analysis -> NIFTY option chain (2026-12-18). One day of one NIFTY expiry, minute by minute,
 * in the NSE layout (calls | strike | puts), with a time slider that replays the day. The whole day
 * comes down in one read; moving the slider only recomputes here.
 *
 * Prices, volume and OI are Dhan's 1-minute bars from the archive; the day before (Chng, Chng in
 * OI) is NSE's F&O bhavcopy. IV and Greeks are calculated here (lib/marketdata/optionMath.ts) on
 * the minute's synthetic future. Bid / ask have no history anywhere we can download, so they are
 * not shown.
 */

const MINUTES = 375;
const SPEEDS = [1, 2, 5, 10, 30] as const; // minutes of market time per second

interface Side {
  ltp: number;
  chg: number | null;
  oi: number | null;
  chgOi: number | null;
  pctOi: number | null;
  vol: number;
  iv: number | null;
  g: Greeks | null;
  dhanIv: number | null;
}

interface Row {
  strike: number;
  ce: Side | null;
  pe: Side | null;
}

/** A contract's minute series forward-filled to every minute: the last trade at or before it. */
interface Filled {
  c: NiftyChainContract;
  ltp: (number | null)[];
  oi: (number | null)[];
  cumVol: number[];
  dhanIv: (number | null)[];
}

function fill(c: NiftyChainContract): Filled {
  const ltp: (number | null)[] = new Array(MINUTES).fill(null);
  const oi: (number | null)[] = new Array(MINUTES).fill(null);
  const dhanIv: (number | null)[] = new Array(MINUTES).fill(null);
  const cumVol: number[] = new Array(MINUTES).fill(0);
  let j = 0;
  let lastLtp: number | null = null;
  let lastOi: number | null = null;
  let lastIv: number | null = null;
  let vol = 0;
  for (let m = 0; m < MINUTES; m += 1) {
    while (j < c.m.length && c.m[j] <= m) {
      lastLtp = c.close[j];
      if (c.oi[j] != null) lastOi = c.oi[j];
      if (c.dhanIv[j] != null) lastIv = c.dhanIv[j];
      vol += c.vol[j];
      j += 1;
    }
    ltp[m] = lastLtp;
    oi[m] = lastOi;
    dhanIv[m] = lastIv;
    cumVol[m] = vol;
  }
  return { c, ltp, oi, cumVol, dhanIv };
}

function clock(m: number): string {
  const t = 9 * 60 + 15 + m;
  return `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(t % 60).padStart(2, "0")}`;
}

function signed(v: number | null, dp = 0): string {
  if (v == null) return "—";
  return `${v > 0 ? "+" : v < 0 ? "−" : ""}${grouped(Math.abs(v), dp)}`;
}

function tone(v: number | null | undefined): string {
  return v == null || v === 0 ? "text-muted" : v > 0 ? "text-pos" : "text-neg";
}

export default function NiftyOptionChain() {
  const dates = useExplorer<NiftyChainDate[]>("view=niftydates");
  const days = useMemo(() => dates.data ?? [], [dates.data]);
  const [date, setDate] = useState<string | null>(null);
  const [expiry, setExpiry] = useState<string | null>(null);
  const [minute, setMinute] = useState(MINUTES - 1);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<(typeof SPEEDS)[number]>(5);
  const [showGreeks, setShowGreeks] = useState(true);
  const [unit, setUnit] = useState<"lots" | "shares">("lots");

  // Open on the latest day with the wide band, else the latest day.
  useEffect(() => {
    if (!date && days.length) {
      const wide = [...days].reverse().find((d) => d.wide);
      setDate((wide ?? days[days.length - 1]).d);
    }
  }, [days, date]);

  const day = useExplorer<NiftyChainDay>(date ? q({ view: "niftychain", date, expiry }) : null);
  const data = day.data;

  // Replay: one minute every 1000 / speed ms; stops at 15:29.
  useEffect(() => {
    if (!playing) return;
    const id = setInterval(() => setMinute((m) => Math.min(MINUTES - 1, m + 1)), 1000 / speed);
    return () => clearInterval(id);
  }, [playing, speed]);

  useEffect(() => {
    if (playing && minute >= MINUTES - 1) setPlaying(false);
  }, [playing, minute]);

  const filled = useMemo(() => (data ? data.contracts.map(fill) : []), [data]);

  /** Dhan sends IV either as a percent or as a fraction; read which from the day's own numbers. */
  const dhanScale = useMemo(() => {
    const all = filled.flatMap((f) => f.c.dhanIv.filter((v): v is number => v != null && v > 0));
    if (!all.length) return 1;
    all.sort((a, b) => a - b);
    return all[Math.floor(all.length / 2)] < 3 ? 100 : 1;
  }, [filled]);

  const view = useMemo(() => {
    if (!data || !filled.length) return null;
    const m = minute;
    let spot: number | null = null;
    for (let i = m; i >= 0; i -= 1) {
      if (data.spot[i] != null) {
        spot = data.spot[i];
        break;
      }
    }
    const byStrike = new Map<number, { ce: Filled | null; pe: Filled | null }>();
    for (const f of filled) {
      const r = byStrike.get(f.c.strike) ?? { ce: null, pe: null };
      if (f.c.type === "CE") r.ce = f;
      else r.pe = f;
      byStrike.set(f.c.strike, r);
    }
    const strikes = [...byStrike.keys()].sort((a, b) => a - b);
    const pairs = strikes.map((k) => ({ strike: k, ce: byStrike.get(k)!.ce?.ltp[m] ?? null, pe: byStrike.get(k)!.pe?.ltp[m] ?? null }));
    // No spot bar: the strike where call and put cost the same is the money.
    const guess =
      spot ??
      pairs
        .filter((p) => p.ce != null && p.pe != null)
        .sort((a, b) => Math.abs((a.ce as number) - (a.pe as number)) - Math.abs((b.ce as number) - (b.pe as number)))[0]?.strike ??
      null;
    if (guess == null) return null;
    const T = yearsToExpiry(data.date, m, data.expiry);
    const F = syntheticForward(pairs, guess, T);
    const atm = strikes.reduce((b, k) => (Math.abs(k - guess) < Math.abs(b - guess) ? k : b), strikes[0]);

    const side = (f: Filled | null): Side | null => {
      if (!f) return null;
      const ltp = f.ltp[m];
      if (ltp == null) return null;
      const oi = f.oi[m];
      const chgOi = oi != null && f.c.prevOi != null ? oi - f.c.prevOi : null;
      const sigma = impliedVol(f.c.type, ltp, F, f.c.strike, T);
      const dIv = f.dhanIv[m];
      return {
        ltp,
        chg: f.c.prevClose != null ? ltp - f.c.prevClose : null,
        oi,
        chgOi,
        pctOi: chgOi != null && f.c.prevOi ? (chgOi / f.c.prevOi) * 100 : null,
        vol: f.cumVol[m],
        iv: sigma != null ? sigma * 100 : null,
        g: sigma != null ? greeks(f.c.type, F, f.c.strike, T, sigma) : null,
        dhanIv: dIv != null ? dIv * dhanScale : null,
      };
    };
    const rows: Row[] = strikes.map((k) => ({ strike: k, ce: side(byStrike.get(k)!.ce), pe: side(byStrike.get(k)!.pe) }));

    const tot = { ceOi: 0, peOi: 0, ceChg: 0, peChg: 0, ceVol: 0, peVol: 0 };
    let gapSum = 0;
    let gapN = 0;
    for (const r of rows) {
      tot.ceOi += r.ce?.oi ?? 0;
      tot.peOi += r.pe?.oi ?? 0;
      tot.ceChg += r.ce?.chgOi ?? 0;
      tot.peChg += r.pe?.chgOi ?? 0;
      tot.ceVol += r.ce?.vol ?? 0;
      tot.peVol += r.pe?.vol ?? 0;
      for (const s of [r.ce, r.pe]) {
        if (s?.iv != null && s.dhanIv != null) {
          gapSum += Math.abs(s.iv - s.dhanIv);
          gapN += 1;
        }
      }
    }
    const atmRow = rows.find((r) => r.strike === atm);
    const atmIvs = [atmRow?.ce?.iv, atmRow?.pe?.iv].filter((v): v is number => v != null);
    return {
      rows,
      atm,
      spot,
      F,
      T,
      tot,
      atmIv: atmIvs.length ? atmIvs.reduce((a, b) => a + b, 0) / atmIvs.length : null,
      ivGap: gapN ? { mean: gapSum / gapN, n: gapN } : null,
    };
  }, [data, filled, minute, dhanScale]);

  const index = date ? days.findIndex((d) => d.d === date) : -1;
  const lot = unit === "lots" && data?.lotSize ? data.lotSize : null;
  const qty = (v: number | null | undefined) => (v == null ? "—" : fmtCompact(lot ? v / lot : v));
  const signedQty = (v: number | null | undefined) =>
    v == null ? "—" : `${v > 0 ? "+" : ""}${fmtCompact(lot ? v / lot : v)}`;

  function pickDate(d: string) {
    setDate(d);
    setExpiry(null);
    setPlaying(false);
  }

  return (
    <section className="overflow-hidden rounded-md border border-line bg-surface">
      <div className="flex flex-wrap items-center gap-3 border-b border-line px-4 py-3">
        <h2 className="font-display text-[10px] font-bold uppercase tracking-[0.13em] text-muted">NIFTY option chain</h2>
        <p className="ml-auto max-w-[64ch] text-[10.5px] leading-snug text-faint">
          Replays a day minute by minute from the archive.{" "}
          {days.length ? `${dayLabel(days[0].d)} ${days[0].d.slice(0, 4)} → ${dayLabel(days[days.length - 1].d)} ${days[days.length - 1].d.slice(0, 4)}` : ""}
          {" · "}ATM±10 strikes over the last year, ATM±5 before it.
        </p>
      </div>

      <div className="flex flex-col gap-3 px-4 py-4">
        {dates.error ? (
          <p className="text-[12px] text-muted">{dates.error}</p>
        ) : !dates.data ? (
          <p className="text-[12px] text-muted">Loading the days…</p>
        ) : !days.length ? (
          <p className="text-[12px] text-muted">No NIFTY minute options in the archive yet.</p>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  disabled={index <= 0}
                  onClick={() => pickDate(days[index - 1].d)}
                  className="rounded-[4px] border border-line px-2 py-0.5 text-ink2 hover:bg-surface2 disabled:opacity-40"
                  aria-label="Previous trading day"
                >
                  ‹
                </button>
                <input
                  type="date"
                  value={date ?? ""}
                  min={days[0].d}
                  max={days[days.length - 1].d}
                  onChange={(e) => {
                    const v = e.target.value;
                    // A holiday or a day not downloaded: the next day that is.
                    const next = days.find((d) => d.d >= v) ?? days[days.length - 1];
                    pickDate(next.d);
                  }}
                  className="rounded-[4px] border border-line bg-surface px-1.5 py-0.5 font-mono text-ink"
                  aria-label="Day"
                />
                <button
                  type="button"
                  disabled={index < 0 || index >= days.length - 1}
                  onClick={() => pickDate(days[index + 1].d)}
                  className="rounded-[4px] border border-line px-2 py-0.5 text-ink2 hover:bg-surface2 disabled:opacity-40"
                  aria-label="Next trading day"
                >
                  ›
                </button>
              </div>
              {data?.expiries.length ? (
                <label className="flex items-center gap-1 text-muted">
                  Expiry
                  <select
                    value={data.expiry}
                    onChange={(e) => {
                      setExpiry(e.target.value);
                      setPlaying(false);
                    }}
                    className="rounded-[4px] border border-line bg-surface px-1.5 py-0.5 text-ink"
                  >
                    {data.expiries.map((e, i) => (
                      <option key={e} value={e}>
                        {dayLabel(e)} {e.slice(0, 4)} {i === 0 ? "(weekly)" : "(monthly)"}
                      </option>
                    ))}
                  </select>
                </label>
              ) : null}
              <Segmented
                value={unit}
                options={[
                  ["lots", "Lots"],
                  ["shares", "Shares"],
                ]}
                onChange={setUnit}
              />
              <Segmented
                value={showGreeks ? "on" : "off"}
                options={[
                  ["on", "Greeks"],
                  ["off", "No Greeks"],
                ]}
                onChange={(v) => setShowGreeks(v === "on")}
              />
            </div>

            <div className="flex flex-wrap items-center gap-2 rounded-[5px] border border-line bg-sunken px-3 py-2">
              <button
                type="button"
                onClick={() => setMinute(0)}
                className="rounded-[4px] border border-line px-1.5 py-0.5 text-[11px] text-ink2 hover:bg-surface2"
                aria-label="To 09:15"
              >
                ⏮
              </button>
              <button
                type="button"
                onClick={() => setMinute((m) => Math.max(0, m - 1))}
                className="rounded-[4px] border border-line px-1.5 py-0.5 text-[11px] text-ink2 hover:bg-surface2"
                aria-label="One minute back"
              >
                −1m
              </button>
              <button
                type="button"
                onClick={() => {
                  if (!playing && minute >= MINUTES - 1) setMinute(0);
                  setPlaying((p) => !p);
                }}
                className="min-w-[64px] rounded-[4px] border border-accent bg-accentsoft px-2 py-0.5 text-[11.5px] font-semibold text-accent hover:bg-accent hover:text-accentink"
              >
                {playing ? "❚❚ Pause" : "▶ Play"}
              </button>
              <button
                type="button"
                onClick={() => setMinute((m) => Math.min(MINUTES - 1, m + 1))}
                className="rounded-[4px] border border-line px-1.5 py-0.5 text-[11px] text-ink2 hover:bg-surface2"
                aria-label="One minute on"
              >
                +1m
              </button>
              <button
                type="button"
                onClick={() => setMinute(MINUTES - 1)}
                className="rounded-[4px] border border-line px-1.5 py-0.5 text-[11px] text-ink2 hover:bg-surface2"
                aria-label="To 15:29"
              >
                ⏭
              </button>
              <span className="w-[46px] text-center font-mono text-[14px] font-semibold text-ink">{clock(minute)}</span>
              <input
                type="range"
                min={0}
                max={MINUTES - 1}
                step={1}
                value={minute}
                onChange={(e) => setMinute(Number(e.target.value))}
                className="min-w-[200px] flex-1 accent-[var(--accent)]"
                aria-label="Time of day"
              />
              <label className="flex items-center gap-1 text-[11px] text-muted">
                Speed
                <select
                  value={speed}
                  onChange={(e) => setSpeed(Number(e.target.value) as (typeof SPEEDS)[number])}
                  className="rounded-[4px] border border-line bg-surface px-1 py-0.5 text-ink"
                >
                  {SPEEDS.map((s) => (
                    <option key={s} value={s}>
                      {s} min / sec
                    </option>
                  ))}
                </select>
              </label>
            </div>

            {day.error ? (
              <p className="text-[12px] text-neg">{day.error}</p>
            ) : day.loading || !data ? (
              <p className="text-[12px] text-muted">Loading the day…</p>
            ) : !view ? (
              <p className="text-[12px] text-muted">No NIFTY option bars for {date ? dayLabel(date) : "this day"}.</p>
            ) : (
              <>
                <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-[11.5px] sm:grid-cols-4 lg:grid-cols-8">
                  <Fact label="NIFTY spot" value={view.spot != null ? grouped(view.spot, 2) : "—"} />
                  <Fact label="Synthetic future" value={grouped(view.F, 2)} />
                  <Fact label="ATM strike" value={grouped(view.atm)} tone="text-accent" />
                  <Fact label="ATM IV" value={view.atmIv != null ? `${view.atmIv.toFixed(2)}%` : "—"} />
                  <Fact
                    label="PCR (OI)"
                    value={view.tot.ceOi ? (view.tot.peOi / view.tot.ceOi).toFixed(2) : "—"}
                  />
                  <Fact label="To expiry" value={`${(view.T * 365).toFixed(2)} days`} />
                  <Fact label="Lot size" value={data.lotSize ? grouped(data.lotSize) : "—"} />
                  <Fact
                    label="IV vs Dhan's"
                    value={view.ivGap ? `±${view.ivGap.mean.toFixed(2)} pts` : "—"}
                    sub={view.ivGap ? `${view.ivGap.n} strikes` : "no Dhan IV"}
                  />
                </dl>

                <Table
                  rows={view.rows}
                  atm={view.atm}
                  price={view.spot ?? view.F}
                  greeksOn={showGreeks}
                  qty={qty}
                  signedQty={signedQty}
                  tot={view.tot}
                  scrollKey={`${data.date}|${data.expiry}`}
                />

                <p className="text-[10.5px] leading-snug text-faint">
                  {lot ? `OI and volume in lots of ${grouped(lot)}` : "OI and volume in shares"}. Chng and Chng in OI
                  are against the close of {data.prevDate ? dayLabel(data.prevDate) : "the day before"} (NSE&apos;s F&amp;O
                  bhavcopy). LTP is the last traded price at or before the minute. Volume adds up the day&apos;s minute
                  bars, so a strike that was outside the downloaded band for part of the day counts only its minutes
                  inside it. IV and Greeks are calculated here: Black-76 on the minute&apos;s synthetic future (put-call
                  parity on the 3 strikes nearest the money), time in minutes to 15:30 on expiry day, rate{" "}
                  {(RATE * 100).toFixed(1)}%. Theta is rupees per unit per calendar day, Vega per 1 IV point. &ldquo;IV vs
                  Dhan&apos;s&rdquo; is the average gap to the IV Dhan sends, on the strikes that have it (from 18 Dec
                  2026 downloads on). Bid and ask have no history to download, so they are not shown.
                </p>
              </>
            )}
          </>
        )}
      </div>
    </section>
  );
}

function Table({
  rows,
  atm,
  price,
  greeksOn,
  qty,
  signedQty,
  tot,
  scrollKey,
}: {
  rows: Row[];
  atm: number;
  price: number;
  greeksOn: boolean;
  qty: (v: number | null | undefined) => string;
  signedQty: (v: number | null | undefined) => string;
  tot: { ceOi: number; peOi: number; ceChg: number; peChg: number; ceVol: number; peVol: number };
  scrollKey: string;
}) {
  const box = useRef<HTMLDivElement>(null);
  const atmRow = useRef<HTMLTableRowElement>(null);

  // Centre the money when a day or expiry opens, and when the ATM strike moves.
  useEffect(() => {
    const b = box.current;
    const r = atmRow.current;
    if (b && r) b.scrollTop = r.offsetTop - b.clientHeight / 2 + r.clientHeight / 2;
  }, [scrollKey, atm]);

  const cell = "tnum px-1.5 py-[3px] text-right whitespace-nowrap";
  const head = "px-1.5 py-1 text-right font-semibold whitespace-nowrap";
  const callCols = greeksOn
    ? ["OI", "Chng in OI", "%Chng OI", "Volume", "IV", "Delta", "Gamma", "Theta", "Vega", "LTP", "Chng"]
    : ["OI", "Chng in OI", "%Chng OI", "Volume", "IV", "LTP", "Chng"];
  const putCols = [...callCols].reverse();

  const sideCells = (s: Side | null, itm: boolean, order: string[]) =>
    order.map((col) => {
      const bg = itm ? "bg-surface2" : "";
      if (!s) {
        return (
          <td key={col} className={`${cell} ${bg} text-faint`}>
            —
          </td>
        );
      }
      let text = "—";
      let color = "text-ink2";
      switch (col) {
        case "OI":
          text = qty(s.oi);
          break;
        case "Chng in OI":
          text = signedQty(s.chgOi);
          color = tone(s.chgOi);
          break;
        case "%Chng OI":
          text = s.pctOi != null ? `${signed(s.pctOi, 1)}%` : "—";
          color = tone(s.pctOi);
          break;
        case "Volume":
          text = qty(s.vol);
          color = "text-muted";
          break;
        case "IV":
          text = s.iv != null ? s.iv.toFixed(2) : "—";
          break;
        case "Delta":
          text = s.g ? s.g.delta.toFixed(2) : "—";
          color = "text-muted";
          break;
        case "Gamma":
          text = s.g ? s.g.gamma.toFixed(4) : "—";
          color = "text-muted";
          break;
        case "Theta":
          text = s.g ? s.g.theta.toFixed(2) : "—";
          color = "text-muted";
          break;
        case "Vega":
          text = s.g ? s.g.vega.toFixed(2) : "—";
          color = "text-muted";
          break;
        case "LTP":
          text = grouped(s.ltp, 2);
          color = "text-ink font-semibold";
          break;
        case "Chng":
          text = signed(s.chg, 2);
          color = tone(s.chg);
          break;
      }
      return (
        <td key={col} className={`${cell} ${bg} ${color}`}>
          {text}
        </td>
      );
    });

  return (
    <div ref={box} className="relative max-h-[540px] overflow-auto rounded-[5px] border border-line">
      <table className="w-full border-collapse font-mono text-[11.5px]" style={{ minWidth: greeksOn ? 1500 : 1000 }}>
        <thead className="sticky top-0 z-10 font-sans text-[10px] uppercase tracking-[0.06em] text-muted [&_th]:bg-surface2 [&_th]:shadow-[inset_0_-1px_0_var(--line)]">
          <tr>
            <th colSpan={callCols.length} className="py-1 text-center font-semibold text-neg">
              Calls
            </th>
            <th />
            <th colSpan={putCols.length} className="py-1 text-center font-semibold text-pos">
              Puts
            </th>
          </tr>
          <tr>
            {callCols.map((c) => (
              <th key={`c${c}`} className={head}>
                {c}
              </th>
            ))}
            <th className="px-2 text-center font-semibold text-ink">Strike</th>
            {putCols.map((c) => (
              <th key={`p${c}`} className={head}>
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const isAtm = r.strike === atm;
            return (
              <tr key={r.strike} ref={isAtm ? atmRow : undefined} className={`border-b border-line/50 ${isAtm ? "bg-accentsoft" : ""}`}>
                {sideCells(r.ce, !isAtm && r.strike < price, callCols)}
                <td className={`px-2 text-center font-semibold ${isAtm ? "text-accent" : "text-ink"}`}>{grouped(r.strike)}</td>
                {sideCells(r.pe, !isAtm && r.strike > price, putCols)}
              </tr>
            );
          })}
        </tbody>
        <tfoot className="sticky bottom-0 font-semibold [&_td]:bg-surface2 [&_td]:shadow-[inset_0_1px_0_var(--line)]">
          <tr>
            {callCols.map((c) => (
              <td key={`tc${c}`} className={`${cell} ${c === "Chng in OI" ? tone(tot.ceChg) : "text-ink"}`}>
                {c === "OI" ? qty(tot.ceOi) : c === "Chng in OI" ? signedQty(tot.ceChg) : c === "Volume" ? qty(tot.ceVol) : ""}
              </td>
            ))}
            <td className="px-2 text-center font-sans text-[10px] uppercase tracking-[0.08em] text-muted">Total</td>
            {putCols.map((c) => (
              <td key={`tp${c}`} className={`${cell} ${c === "Chng in OI" ? tone(tot.peChg) : "text-ink"}`}>
                {c === "OI" ? qty(tot.peOi) : c === "Chng in OI" ? signedQty(tot.peChg) : c === "Volume" ? qty(tot.peVol) : ""}
              </td>
            ))}
          </tr>
        </tfoot>
      </table>
    </div>
  );
}

function Fact({ label, value, sub, tone: t }: { label: string; value: string; sub?: string; tone?: string }) {
  return (
    <div>
      <dt className="text-[10px] uppercase tracking-[0.08em] text-muted">{label}</dt>
      <dd className={`tnum font-mono text-[12.5px] ${t ?? "text-ink"}`}>
        {value}
        {sub ? <span className="ml-1.5 text-[10.5px] text-muted">{sub}</span> : null}
      </dd>
    </div>
  );
}
