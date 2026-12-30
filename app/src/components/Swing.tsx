"use client";

import { useEffect, useState } from "react";
import { DASH, fmtPrice, fmtSignedPct } from "@/lib/format";
import { istDate } from "@/lib/strategy/ist";
import { SWING_RULE, type SwingPick, type SwingReply, type SwingSector, type SwingStock } from "@/lib/swing/types";
import type { Quote } from "@/lib/types";
import type { SwingResult } from "@/lib/useSwing";
import SwingRecord, { fmtDay, fmtTime, fmtWhen, NoTrade, tone } from "./SwingRecord";

const HORIZON: Record<string, string> = { d1: "1-day", w1: "1-week", m1: "1-month", m3: "3-month", m6: "6-month" };

function sessionsAgo(n: number): string {
  if (n === 0) return "latest session";
  return n === 1 ? "1 session ago" : `${n} sessions ago`;
}

/**
 * The Swing section: the leading sectors in order, and under each the stocks that have been moving
 * sideways and whose 55 EMA has just crossed over the 144 EMA; and the record of what became of
 * every stock that has been on it. For studying by hand.
 */
export default function Swing({
  result,
  quotes,
  onOpen,
}: {
  result: SwingResult;
  quotes: Record<string, Quote>;
  onOpen: (symbol: string) => void;
}) {
  const [days, setDays] = useState<string[]>([]);
  /** An earlier day being read; null is the live list. */
  const [picked, setPicked] = useState<string | null>(null);
  const [stored, setStored] = useState<{ day: string; reply: SwingReply | null; error: string | null } | null>(null);

  const [view, setView] = useState<"list" | "record">("list");
  const [record, setRecord] = useState<{ picks: SwingPick[] | null; error: string | null }>({ picks: null, error: null });

  const liveDay = result.reply?.day?.day ?? null;
  // The record moves with the list. It is written just after it, so it is asked for again on every poll.
  useEffect(() => {
    let alive = true;
    fetch("/api/swing?picks=1")
      .then(async (r) => {
        const body = (await r.json()) as { picks?: SwingPick[]; error?: string };
        if (!r.ok || !body.picks) throw new Error(body.error ?? `Record unavailable (${r.status})`);
        if (alive) setRecord({ picks: body.picks, error: null });
      })
      .catch((err: unknown) => {
        // What was read before stays on screen.
        if (alive) setRecord((was) => (was.picks ? was : { picks: null, error: err instanceof Error ? err.message : "Record unavailable" }));
      });
    return () => {
      alive = false;
    };
  }, [result.reply]);

  useEffect(() => {
    let alive = true;
    fetch("/api/swing?days=1")
      .then(async (r) => (r.ok ? ((await r.json()) as { days: string[] }).days : []))
      .then((list) => alive && setDays(list))
      .catch(() => {
        // Only the day picker needs it.
      });
    return () => {
      alive = false;
    };
  }, [liveDay]);

  useEffect(() => {
    if (!picked) return;
    let alive = true;
    fetch(`/api/swing?day=${picked}`)
      .then(async (r) => {
        const body = (await r.json()) as SwingReply & { error?: string };
        if (!r.ok) throw new Error(body.error ?? `Stored list unavailable (${r.status})`);
        if (alive) setStored({ day: picked, reply: body, error: null });
      })
      .catch((err: unknown) => {
        if (alive) setStored({ day: picked, reply: null, error: err instanceof Error ? err.message : "Stored list unavailable" });
      });
    return () => {
      alive = false;
    };
  }, [picked]);

  const shown = picked ? (stored?.day === picked ? stored : null) : result;
  const reply = shown?.reply ?? null;
  const day = reply?.day ?? null;
  const list = day?.list ?? null;
  const total = list?.sectors.reduce((n, s) => n + s.stocks.length, 0) ?? 0;
  const on = new Set(list?.sectors.flatMap((s) => s.stocks.map((stock) => stock.symbol)));
  const left = day?.seen.filter((s) => !on.has(s.symbol)) ?? [];
  const earlier = days.filter((d) => d !== liveDay);
  const noTrade = list?.sectors.reduce((n, s) => n + (s.noTrade ? s.stocks.length : 0), 0) ?? 0;
  const latest = new Map<string, SwingPick>();
  for (const pick of picked ? [] : (record.picks ?? [])) if (!latest.has(pick.symbol)) latest.set(pick.symbol, pick);

  return (
    <section aria-label="Swing" className="mb-5 overflow-hidden rounded-md border border-line bg-surface">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-line px-4 py-3">
        <h2 className="font-display text-[10px] font-bold uppercase tracking-[0.13em] text-muted">Swing</h2>
        <div className="flex gap-0.5 rounded-md bg-sunken p-0.5" role="group" aria-label="Swing view">
          {(
            [
              ["list", `List · ${total}`],
              ["record", record.picks ? `Record · ${record.picks.length}` : "Record"],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              aria-pressed={view === key}
              onClick={() => setView(key)}
              className={`tnum whitespace-nowrap rounded-[5px] px-2.5 py-1 text-[11.5px] ${
                view === key ? "bg-surface font-semibold text-ink shadow-sm" : "text-muted hover:text-ink"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <span className={`text-[11px] text-muted ${view === "record" ? "hidden" : ""}`}>
          {list
            ? `${picked ? "Last list of" : "Prices to"} ${fmtDay(istDate(list.asOf))}, ${fmtTime(list.asOf)}`
            : picked && !shown
              ? "Loading…"
              : null}
          {noTrade > 0 ? ` · ${noTrade} marked No trade` : null}
          {!picked && reply?.scanning ? " · reading the next candle…" : null}
        </span>
        {view === "list" && earlier.length > 0 ? (
          <label className="ml-auto flex items-center gap-2 text-[11px] text-muted">
            Day
            <select
              value={picked ?? ""}
              onChange={(e) => setPicked(e.target.value || null)}
              className="rounded-md border border-line bg-sunken px-2 py-1 text-[12px] text-ink"
            >
              <option value="">Live</option>
              {earlier.map((d) => (
                <option key={d} value={d}>
                  {fmtDay(d)}
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <p className="basis-full text-[11.5px] leading-snug text-muted">
          Stocks of the top {SWING_RULE.topSectors} sectors and the best {SWING_RULE.topImproving} improving ones, whose 15-minute closes
          have stayed between weekly S1 and R2 for {SWING_RULE.rangeSessionsMin} sessions or more, and whose {SWING_RULE.emaFast} EMA
          crossed over the {SWING_RULE.emaSlow} EMA in the latest session or the {SWING_RULE.crossSessionsBack} before it. The sectors are
          chosen once a week. One that is lower than {SWING_RULE.weakSessions} sessions ago is weakening: No trade. For study only: nothing
          here places a trade.
        </p>
      </div>

      {view === "record" ? (
        <SwingRecord picks={record.picks} error={record.error} quotes={quotes} onOpen={onOpen} />
      ) : (
        <>
          {shown?.error || (!picked && reply?.detail) ? (
            <p role="status" className="border-b border-line bg-alertsoft px-4 py-2 text-[12px] text-alert">
              {shown?.error ?? reply?.detail}
              {list ? ". The list below is from the time shown above." : null}
            </p>
          ) : null}

          {list ? (
            list.sectors.map((sector) => (
              <SectorBlock key={sector.sector} sector={sector} rankedOn={list.rankedOn} quotes={picked ? null : quotes} picks={latest} onOpen={onOpen} />
            ))
          ) : shown && !shown.error && !reply?.detail ? (
            <p className="px-4 py-3.5 text-[12px] text-muted">
              {picked
                ? "Nothing was stored for this day."
                : "The first list is being made. It takes a few minutes after the desk has started its day."}
            </p>
          ) : null}

          {list ? (
            <footer className="flex flex-col gap-1 px-4 py-3 text-[11px] leading-snug text-muted">
              {left.length > 0 ? (
                <p>
                  On the list earlier in the day:{" "}
                  {left.map((s) => `${s.symbol} (until ${fmtTime(s.lastSeenAt)})`).join(", ")}
                </p>
              ) : null}
              {list.unread.length > 0 ? <p>Prices could not be read for: {list.unread.join(", ")}</p> : null}
              <p>
                Sectors {list.checkedOn ? "chosen for the week" : "ranked"} on their return to the {fmtDay(list.sectorsAsOf)} close
                {list.checkedOn ? `, checked for weakness to the ${fmtDay(list.checkedOn)} close` : null}. Headlines from Google News, last{" "}
                {SWING_RULE.newsDays} days.
              </p>
            </footer>
          ) : null}
        </>
      )}
    </section>
  );
}

function SectorBlock({
  sector,
  rankedOn,
  quotes,
  picks,
  onOpen,
}: {
  sector: SwingSector;
  rankedOn: string;
  quotes: Record<string, Quote> | null;
  picks: Map<string, SwingPick>;
  onOpen: (symbol: string) => void;
}) {
  return (
    <div className="border-b border-line px-4 py-3.5">
      <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
        <span className="tnum font-mono text-[13px] font-semibold text-muted">{sector.place}</span>
        <h3 className="text-[13.5px] font-semibold">{sector.sector}</h3>
        {sector.improving ? (
          <span className="text-[11px] font-semibold text-accent" title="In the Improving quadrant of the Rotation page when it was chosen: still behind the market, but catching up">
            ▲ Improving
          </span>
        ) : null}
        {sector.noTrade ? <NoTrade title={`The sector is lower than ${SWING_RULE.weakSessions} sessions ago`} /> : null}
        <span className={`tnum font-mono text-[12px] ${tone(sector.returnPct)}`}>{fmtSignedPct(sector.returnPct)}</span>
        <span className="text-[11px] text-muted">
          {HORIZON[rankedOn] ?? rankedOn}
          {sector.weekPct != null ? (
            <>
              , <span className={`tnum font-mono ${tone(sector.weekPct)}`}>{fmtSignedPct(sector.weekPct)}</span> 1-week
            </>
          ) : null}{" "}
          · {sector.inRange} of {sector.read} stocks in the range
          {sector.stocks.length === 0 ? ", none has just crossed" : null}
        </span>
      </div>
      {sector.stocks.length > 0 ? (
        <div className="mt-3 grid gap-3 xl:grid-cols-2">
          {sector.stocks.map((stock) => (
            <StockCard key={stock.symbol} stock={stock} quote={quotes?.[stock.symbol]} pick={picks.get(stock.symbol)} onOpen={onOpen} />
          ))}
        </div>
      ) : null}
    </div>
  );
}

function StockCard({
  stock,
  quote,
  pick,
  onOpen,
}: {
  stock: SwingStock;
  quote: Quote | undefined;
  pick: SwingPick | undefined;
  onOpen: (symbol: string) => void;
}) {
  const price = quote?.ltp ?? stock.close;
  const gap = stock.mostTraded == null ? null : (stock.mostTraded / price - 1) * 100;

  return (
    <article className="min-w-0 rounded-md border border-line p-3">
      <header className="flex items-baseline gap-2">
        <button
          type="button"
          onClick={() => onOpen(stock.symbol)}
          className="shrink-0 font-mono text-[13px] font-semibold tracking-tight hover:text-accent"
          title="Open the company's page"
        >
          {stock.symbol}
        </button>
        <span className="min-w-0 truncate text-[11.5px] text-muted" title={stock.name}>
          {stock.name}
        </span>
        <span className="tnum ml-auto shrink-0 font-mono text-[13px] font-semibold">{fmtPrice(price)}</span>
        {quote ? (
          <span className={`tnum shrink-0 font-mono text-[11.5px] ${tone(quote.changePct)}`}>{fmtSignedPct(quote.changePct)}</span>
        ) : null}
      </header>

      <dl className="mt-2.5 grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-3">
        <Fact label="EMA cross" note={sessionsAgo(stock.crossedSessionsAgo)}>
          {fmtDay(istDate(stock.crossedAt))}, {fmtTime(stock.crossedAt)}
        </Fact>
        <Fact label="In the range" note={`since ${fmtDay(stock.rangeFrom)}`}>
          {stock.rangeSessions} sessions
        </Fact>
        <Fact label="1-month return">
          <span className={tone(stock.monthReturnPct)}>{fmtSignedPct(stock.monthReturnPct)}</span>
        </Fact>
        <Fact label="Range this week" note={`to ${fmtPrice(stock.high)} (R2)`}>
          {fmtPrice(stock.low)} (S1)
        </Fact>
        <Fact label="Most traded price" note={gap == null ? undefined : `${fmtSignedPct(gap)} from price`}>
          {fmtPrice(stock.mostTraded)}
        </Fact>
        {pick ? (
          <>
            <Fact label="Since first listed" note={`from ${fmtPrice(pick.start)}, ${fmtWhen(pick.startedAt)}`}>
              <span className={tone(price / pick.start - 1)}>{fmtSignedPct((price / pick.start - 1) * 100)}</span>
            </Fact>
            <Fact
              label="Stop level"
              note={pick.sold ? `sold ${fmtWhen(pick.sold.at)}` : pick.stopNow > pick.start ? "raised" : `weekly ${pick.stop.name}`}
            >
              {fmtPrice(pick.stopNow)}
            </Fact>
          </>
        ) : (
          <Fact label="Stop level" note={stock.stop ? `weekly ${stock.stop.name}` : undefined}>
            {stock.stop ? fmtPrice(stock.stop.price) : DASH}
          </Fact>
        )}
      </dl>

      <div className="mt-3 border-t border-line pt-2">
        {stock.news.length > 0 ? (
          <ul className="flex flex-col gap-1.5">
            {stock.news.map((story) => (
              <li key={story.url} className="text-[12px] leading-snug">
                <a href={story.url} target="_blank" rel="noopener noreferrer" className="text-ink2 hover:text-accent hover:underline">
                  {story.title}
                </a>{" "}
                <span className="whitespace-nowrap text-[11px] text-muted">
                  {story.source} · {fmtDay(istDate(story.at))}
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-[11.5px] text-muted">
            {stock.newsFailed ? "News could not be loaded; it is tried again with the next candle." : `No news in the last ${SWING_RULE.newsDays} days.`}
          </p>
        )}
      </div>
    </article>
  );
}

function Fact({ label, note, children }: { label: string; note?: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-[10.5px] text-muted">{label}</dt>
      <dd className="tnum font-mono text-[12px]">{children}</dd>
      {note ? <dd className="tnum text-[10.5px] text-muted">{note}</dd> : null}
    </div>
  );
}
