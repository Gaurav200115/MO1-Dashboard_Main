"use client";

import { Fragment, useState } from "react";
import { DASH, fmtPrice, fmtSignedPct } from "@/lib/format";
import { istClock, istDate } from "@/lib/strategy/ist";
import { SWING_RULE, type SwingPick } from "@/lib/swing/types";
import type { Quote } from "@/lib/types";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function fmtDay(day: string): string {
  const [, m, d] = day.split("-").map(Number);
  return `${d} ${MONTHS[m - 1]}`;
}

export function fmtTime(ms: number): string {
  return istClock(ms).slice(0, 5);
}

export function fmtWhen(ms: number): string {
  return `${fmtDay(istDate(ms))}, ${fmtTime(ms)}`;
}

export function tone(value: number | null): string {
  if (value == null) return "text-faint";
  return value >= 0 ? "text-pos" : "text-neg";
}

export function NoTrade({ title }: { title?: string }) {
  return (
    <span title={title} className="whitespace-nowrap rounded border border-neg px-1.5 py-px text-[10.5px] font-semibold text-neg">
      No trade
    </span>
  );
}

const SOLD: Record<NonNullable<SwingPick["sold"]>["why"], string> = {
  stop: "stop hit",
  "raised-stop": "raised stop hit",
  time: `${SWING_RULE.holdSessions} days over`,
  "price-jump": "price jump, not followed further",
};

const change = (pick: SwingPick, price: number) => (price / pick.start - 1) * 100;

/** Sectors outside the top 5 are on the list only as one of the best 3 improving ones. */
const fromImproving = (pick: SwingPick) => pick.place > SWING_RULE.topSectors;

/** The live price while the record runs, else its last one. */
function priceNow(pick: SwingPick, quotes: Record<string, Quote>): number {
  return (pick.done ? null : quotes[pick.symbol]?.ltp) ?? pick.last.price;
}

/**
 * What became of every stock that has been on the list: how far it went in the 10 sessions after, and
 * where the MTF exit rules would have sold it.
 */
export default function SwingRecord({
  picks,
  error,
  quotes,
  onOpen,
}: {
  picks: SwingPick[] | null;
  error: string | null;
  quotes: Record<string, Quote>;
  onOpen: (symbol: string) => void;
}) {
  const [open, setOpen] = useState<string | null>(null);

  if (error) return <p role="status" className="bg-alertsoft px-4 py-2 text-[12px] text-alert">{error}</p>;
  if (!picks) return <p className="px-4 py-3.5 text-[12px] text-muted">Loading…</p>;
  if (picks.length === 0) {
    return <p className="px-4 py-3.5 text-[12px] text-muted">No stock on record yet. A record starts when a stock first comes on the list.</p>;
  }

  return (
    <>
      <div className="overflow-x-auto border-b border-line">
        <table className="w-full border-collapse text-[12.5px]">
          <thead>
            <tr className="bg-surface2 text-[10px] uppercase tracking-[0.08em] text-muted">
              <Th>Sector at the start</Th>
              <Th right>Stocks</Th>
              <Th right>Holding</Th>
              <Th right>Sold</Th>
              <Th right>Sold in profit</Th>
              <Th right hint="Average change from the start price to the sale, before charges">
                Average result
              </Th>
            </tr>
          </thead>
          <tbody>
            <Total label={`Top ${SWING_RULE.topSectors}, rising`} picks={picks.filter((p) => !p.noTrade && !fromImproving(p))} />
            <Total label="Improving, rising" picks={picks.filter((p) => !p.noTrade && fromImproving(p))} />
            <Total label="Weakening (No trade)" picks={picks.filter((p) => p.noTrade)} />
          </tbody>
        </table>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-[12.5px]">
          <thead>
            <tr className="bg-surface2 text-[10px] uppercase tracking-[0.08em] text-muted">
              <Th>Stock</Th>
              <Th hint="The first price on the list">Start</Th>
              <Th right hint="The most it was up since the start, also after a sale">
                Highest
              </Th>
              <Th right hint="The most it was down since the start, also after a sale">
                Lowest
              </Th>
              <Th right hint={`The price now, or at the end of the ${SWING_RULE.holdSessions} days`}>
                Now
              </Th>
              <Th hint="By the MTF exit rules: the stop, the raised stop, or the 10th day">Sold?</Th>
              <Th right>Day</Th>
            </tr>
          </thead>
          <tbody>
            {picks.map((pick) => {
              const now = priceNow(pick, quotes);
              const expanded = open === pick.id;
              return (
                <Fragment key={pick.id}>
                  <tr className="align-top hover:bg-surface2">
                    <td className="border-b border-line px-2.5 py-2">
                      <span className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => onOpen(pick.symbol)}
                          title={`Open ${pick.name}`}
                          className="font-mono font-semibold hover:text-accent"
                        >
                          {pick.symbol}
                        </button>
                        {pick.noTrade ? <NoTrade title={`${pick.sector} was ${fmtSignedPct(pick.weekPct)} in a week`} /> : null}
                      </span>
                      <span className="block text-[11px] text-muted">
                        {pick.sector}
                        {fromImproving(pick) ? " · improving" : null}
                      </span>
                    </td>
                    <Cell main={fmtPrice(pick.start)} note={fmtWhen(pick.startedAt)} />
                    <Move pick={pick} price={pick.high.price} />
                    <Move pick={pick} price={pick.low.price} />
                    <Move pick={pick} price={now} />
                    <td className="whitespace-nowrap border-b border-line px-2.5 py-2">
                      {pick.sold ? (
                        <>
                          <span className={`tnum font-mono font-semibold ${tone(change(pick, pick.sold.price))}`}>
                            {fmtSignedPct(change(pick, pick.sold.price))}
                          </span>{" "}
                          <span className="tnum font-mono">at {fmtPrice(pick.sold.price)}</span>
                          <span className="block text-[11px] text-muted">
                            {fmtWhen(pick.sold.at)}, {SOLD[pick.sold.why]}
                          </span>
                        </>
                      ) : (
                        <>
                          Holding
                          <span className="tnum block text-[11px] text-muted">
                            stop {fmtPrice(pick.stopNow)}
                            {pick.stopNow > pick.start ? " (raised)" : null}
                          </span>
                        </>
                      )}
                    </td>
                    <td className="whitespace-nowrap border-b border-line px-2.5 py-2 text-right">
                      <button
                        type="button"
                        onClick={() => setOpen(expanded ? null : pick.id)}
                        aria-expanded={expanded}
                        className="tnum font-mono hover:text-accent"
                        title="Day by day, and how it looked at the start"
                      >
                        {Math.max(1, pick.days.length)} of {SWING_RULE.holdSessions} {expanded ? "▴" : "▾"}
                      </button>
                    </td>
                  </tr>
                  {expanded ? (
                    <tr>
                      <td colSpan={7} className="border-b border-line bg-surface2 px-4 py-3">
                        <Detail pick={pick} />
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>

      <p className="px-4 py-3 text-[11px] leading-snug text-muted">
        No order was placed for any of these. Each stock is followed for {SWING_RULE.holdSessions} trading days from its first price on the
        list, also after it is sold. The stop is the second weekly pivot under that price; at {SWING_RULE.trailStartR} times the risk it moves
        up to {SWING_RULE.trailStartR - SWING_RULE.trailGapR} times, at {SWING_RULE.trailStartR + 1} to{" "}
        {SWING_RULE.trailStartR + 1 - SWING_RULE.trailGapR}, and so on. Read from 15-minute candles, before charges.
      </p>
    </>
  );
}

function Total({ label, picks }: { label: string; picks: SwingPick[] }) {
  const results = picks.flatMap((p) => (p.sold ? [change(p, p.sold.price)] : []));
  const average = results.length > 0 ? results.reduce((a, b) => a + b, 0) / results.length : null;
  return (
    <tr>
      <td className="whitespace-nowrap border-b border-line px-2.5 py-2">{label}</td>
      {[picks.length, picks.length - results.length, results.length, results.filter((r) => r > 0).length].map((n, i) => (
        <td key={i} className="tnum border-b border-line px-2.5 py-2 text-right font-mono">
          {n}
        </td>
      ))}
      <td className={`tnum border-b border-line px-2.5 py-2 text-right font-mono ${tone(average)}`}>{fmtSignedPct(average)}</td>
    </tr>
  );
}

function Detail({ pick }: { pick: SwingPick }) {
  const { facts } = pick;
  return (
    <div className="flex flex-wrap gap-x-10 gap-y-4">
      <div className="overflow-x-auto">
        <h4 className="mb-1.5 text-[11px] font-semibold text-muted">Day by day</h4>
        <table className="border-collapse text-[12px]">
          <thead>
            <tr className="text-[10.5px] text-muted">
              {["Day", "Open", "High", "Low", "Close", "From the start"].map((name, i) => (
                <th key={name} className={`py-1 font-normal ${i === 0 ? "pr-4 text-left" : "pl-4 text-right"}`}>
                  {name}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {pick.days.map((d) => (
              <tr key={d.day} className="tnum font-mono">
                <td className="whitespace-nowrap py-1 pr-4">{fmtDay(d.day)}</td>
                {[d.o, d.h, d.l, d.c].map((price, i) => (
                  <td key={i} className="py-1 pl-4 text-right">
                    {fmtPrice(price)}
                  </td>
                ))}
                <td className={`py-1 pl-4 text-right ${tone(change(pick, d.c))}`}>{fmtSignedPct(change(pick, d.c))}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="min-w-0 max-w-[60ch] flex-1 basis-[280px] text-[12px] leading-relaxed text-ink2">
        <h4 className="mb-1.5 text-[11px] font-semibold text-muted">When it came on the list</h4>
        <p>
          {pick.sector} was sector {pick.place}, {fmtSignedPct(pick.weekPct)} in a week. Stop {fmtPrice(pick.stop.price)} (weekly{" "}
          {pick.stop.name}), {fmtSignedPct(change(pick, pick.stop.price))} from the start.
        </p>
        {facts ? (
          <p>
            Range {fmtPrice(facts.low)} to {fmtPrice(facts.high)} for {facts.rangeSessions} sessions, EMA cross {fmtWhen(facts.crossedAt)}, most
            traded price {facts.mostTraded == null ? DASH : fmtPrice(facts.mostTraded)}, 1-month return {fmtSignedPct(facts.monthReturnPct)}.
          </p>
        ) : null}
        {facts && facts.news.length > 0 ? (
          <ul className="mt-1.5 flex flex-col gap-1">
            {facts.news.map((story) => (
              <li key={story.url} className="leading-snug">
                <a href={story.url} target="_blank" rel="noopener noreferrer" className="hover:text-accent hover:underline">
                  {story.title}
                </a>{" "}
                <span className="whitespace-nowrap text-[11px] text-muted">
                  {story.source} · {fmtDay(istDate(story.at))}
                </span>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </div>
  );
}

function Move({ pick, price }: { pick: SwingPick; price: number }) {
  return (
    <td className="whitespace-nowrap border-b border-line px-2.5 py-2 text-right">
      <span className={`tnum block font-mono ${tone(change(pick, price))}`}>{fmtSignedPct(change(pick, price))}</span>
      <span className="tnum block text-[11px] text-muted">{fmtPrice(price)}</span>
    </td>
  );
}

function Cell({ main, note }: { main: string; note: string }) {
  return (
    <td className="whitespace-nowrap border-b border-line px-2.5 py-2">
      <span className="tnum block font-mono">{main}</span>
      <span className="tnum block text-[11px] text-muted">{note}</span>
    </td>
  );
}

function Th({ children, right, hint }: { children: React.ReactNode; right?: boolean; hint?: string }) {
  return (
    <th title={hint} className={`whitespace-nowrap border-b border-line px-2.5 py-2 font-semibold ${right ? "text-right" : "text-left"}`}>
      {children}
    </th>
  );
}
