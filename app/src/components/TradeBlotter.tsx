"use client";

import { useMemo, useState } from "react";
import { Calendar, ChevronDown, ChevronRight } from "lucide-react";
import { DASH, fmtPrice, grouped } from "@/lib/format";
import { istClock } from "@/lib/strategy/ist";
import type {
  EngineSnapshot,
  StrategyDefinition,
  StrategyTrade,
} from "@/lib/strategy/types";
import type { TradesResult } from "@/lib/useTrades";
import type { TradeNotes } from "@/lib/useTradeNotes";
import { useTradeNotes } from "@/lib/useTradeNotes";
import { tradeCharges } from "@/lib/strategy/charges";
import ExecutionPanel from "./ExecutionPanel";
import { TagChips, TradeTagger } from "./TradeTags";

/**
 * The blotter: every paper trade the strategy engine took, by day.
 *
 * Each row names the strategy and the leg of it that fired, because a season of
 * results from three rules mixed into one list answers nothing. The four figures
 * that matter — in, out, profit, and the two times — lead; the reasoning behind
 * a trade is one click away rather than crowding the line.
 */
/**
 * What the trade cost to put on.
 *
 * Every position here is a bought option, so the debit is the whole capital
 * requirement — there is no margin to model and nothing is released until the
 * exit. Derived rather than stored: `qty` and the fill price are already on the
 * record, and a second copy would be one more field to keep honest.
 */
function tradeCost(trade: StrategyTrade): number {
  return trade.qty * trade.buy.price;
}

/** The setups that trade the strategy's own risk - none of their own `legRisk` (long v13: B). */
function plainSetups(definition: StrategyDefinition): string[] {
  return definition.setups.map((s) => s.id).filter((id) => !definition.legRisk?.[id]);
}

/** One line for the setups on the ATR600U entry and stop (long v13+: A; short v9+: C). */
function legSummary(definition: StrategyDefinition): string {
  const legs = Object.keys(definition.legRisk ?? {});
  const risk = Object.values(definition.legRisk ?? {})[0] ?? {};
  const p = definition.params;
  const ladder = risk.rupeesPerTrade ?? 0;
  return (
    `${legs.join(", ")}: ATR600U · ${p.emaPeriod} EMA on ${p.emaIntervalMinutes}m · ` +
    (p.uWickClear ? `break and re-break need the whole 1-min candle past the level (close and wick) · ` : "") +
    `way 1: back past ` +
    `the level and within ${p.uZonePct}% of the EMA, then a 1-min close past the level · way 2: never ` +
    `back past it, a close beyond the EMA, then a 1-min close at it · SL = the stock's ` +
    `${risk.atrIntervalMinutes}-min ATR(${risk.atrPeriod}) in premium points, max ₹${risk.atrMaxRiskRupees} · ` +
    `₹${ladder} ladder: cost at +₹${(risk.breakevenAtR ?? 0) * ladder}, +₹${ladder} locked at ` +
    `+₹${2 * ladder}, then every +₹${ladder} · no kill`
  );
}

/**
 * The most capital the day ever had committed at one moment.
 *
 * The sum of every trade's cost answers "what did the day turn over", not "what
 * did the account need" — eight sequential trades of a lakh each need a lakh,
 * not eight. Sweeping the opens and closes in time order and keeping the high
 * water mark gives the figure that actually sizes the account.
 */
function peakDeployed(trades: StrategyTrade[]): number {
  const events = trades.flatMap((trade) => {
    const cost = tradeCost(trade);
    return trade.sell
      ? [{ at: trade.buy.at, delta: cost }, { at: trade.sell.at, delta: -cost }]
      : // Still open: the capital is committed to the end of the day.
        [{ at: trade.buy.at, delta: cost }];
  });

  // Ties release before they commit — an exit and an entry on the same second
  // reuse the same rupees rather than needing both at once.
  events.sort((a, b) => a.at - b.at || a.delta - b.delta);

  let running = 0;
  let peak = 0;
  for (const event of events) {
    running += event.delta;
    if (running > peak) peak = running;
  }
  return peak;
}

export default function TradeBlotter({ data }: { data: TradesResult }) {
  /*
   * Tags live in their own collection and are loaded once for the day, not per
   * row: a hook inside TradeRow would be a request per trade, and the row would
   * then have to re-fetch every time the blotter polls.
   */
  const notes = useTradeNotes(true);
  const { trades, days, strategies, engines, date, loading, error, configured, select } = data;
  const [expanded, setExpanded] = useState<string | null>(null);

  const dates = useMemo(() => {
    const seen = new Set<string>(days.map((day) => day.tradingDate));
    seen.add(date);
    return [...seen].sort((a, b) => b.localeCompare(a));
  }, [days, date]);

  const totals = useMemo(() => {
    let realised = 0;
    let charges = 0;
    let running = 0;
    let wins = 0;
    let losses = 0;
    let open = 0;
    let deployed = 0;
    for (const trade of trades) {
      deployed += tradeCost(trade);
      if (trade.status === "open") {
        open += 1;
        running += trade.mtm?.profit ?? 0;
      } else if (trade.profit != null) {
        realised += trade.profit;
        charges += tradeCharges(trade);
        if (trade.profit > 0) wins += 1;
        else if (trade.profit < 0) losses += 1;
      }
    }
    return { realised, charges, running, wins, losses, open, deployed, peak: peakDeployed(trades) };
  }, [trades]);

  if (!configured) {
    return (
      <Shell>
        <p className="text-[12.5px] text-muted">
          Trades cannot be recorded —{" "}
          <code className="font-mono text-[11.5px]">MONGO_CONNECTION_STRING</code> is not set in{" "}
          <code className="font-mono text-[11.5px]">.env.local</code>.
        </p>
      </Shell>
    );
  }

  return (
    <>
      <ExecutionPanel />
      <ExecutionPanel desk="kotak" />
      <EngineStrip engines={engines} strategies={strategies} />

      <section
        aria-label="Strategy trades"
        className="mb-5 overflow-hidden rounded-md border border-line bg-surface"
      >
        <div className="flex flex-wrap items-center gap-3 border-b border-line px-4 py-3">
          <h2 className="font-display text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
            Trades
          </h2>

          <label className="flex items-center gap-1.5 text-[11px] text-muted">
            <Calendar size={12} aria-hidden />
            <span className="sr-only">Trading day</span>
            <select
              value={date}
              onChange={(event) => select(event.target.value)}
              className="rounded-md border border-line bg-sunken px-2 py-1 font-mono text-[11.5px] text-ink"
            >
              {dates.map((day) => (
                <option key={day} value={day}>
                  {day}
                </option>
              ))}
            </select>
          </label>

          {trades.length > 0 ? (
            <>
              <span className="rounded-[3px] border border-linestrong px-1.5 py-px text-[10px] uppercase tracking-[0.1em] text-muted">
                {trades.length} taken · {totals.wins}W / {totals.losses}L
                {totals.open > 0 ? ` · ${totals.open} open` : ""}
              </span>
              <Rupees label="Realised" value={totals.realised} />
              {totals.charges > 0 ? (
                <Rupees label="After est. charges" value={totals.realised - totals.charges} muted />
              ) : null}
              {totals.open > 0 ? <Rupees label="Running" value={totals.running} muted /> : null}
            </>
          ) : null}

          <p className="ml-auto max-w-[42ch] text-[10.5px] leading-snug text-faint">
            Paper fills, priced off the live book at the moment the rule fired. Real orders, when
            switched on, are listed under Live orders above.
          </p>
        </div>

        {loading && trades.length === 0 ? (
          <p className="px-4 py-4 text-[12px] text-muted">Loading…</p>
        ) : error ? (
          <p className="px-4 py-4 text-[12px] text-neg">{error}</p>
        ) : trades.length === 0 ? (
          <p className="px-4 py-4 text-[12px] text-muted">
            No trades on {date}. The engine records one the moment a setup fires.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-[12px]">
              <thead>
                <tr className="border-b border-line text-[10px] uppercase tracking-[0.08em] text-muted">
                  <Th className="text-left">In</Th>
                  <Th className="text-left">Stock</Th>
                  <Th className="text-left">Strategy</Th>
                  <Th className="text-left">Contract</Th>
                  <Th>Buy</Th>
                  <Th>Cost</Th>
                  <Th>Sell</Th>
                  <Th>Out</Th>
                  <Th>Stop</Th>
                  <Th>Target</Th>
                  <Th>P&amp;L</Th>
                </tr>
              </thead>
              <tbody>
                {trades.map((trade) => (
                  <TradeRow
                    key={trade._id}
                    trade={trade}
                    notes={notes}
                    expanded={expanded === trade._id}
                    onToggle={() =>
                      setExpanded((current) => (current === trade._id ? null : trade._id))
                    }
                  />
                ))}
              </tbody>

              {/*
                * The day's bottom line. Two different questions get two different
                * numbers: `deployed` is every rupee the day put to work, `peak` is
                * the most it ever needed at one time. They diverge whenever trades
                * close before the next opens, which is most days.
                */}
              <tfoot>
                <tr className="border-t-2 border-linestrong bg-sunken">
                  <td colSpan={5} className="px-3 py-2 text-left align-top">
                    <span className="font-display text-[9.5px] font-bold uppercase tracking-[0.12em] text-muted">
                      {trades.length} trade{trades.length === 1 ? "" : "s"} · {date}
                    </span>
                    <span className="ml-2 text-[10.5px] text-faint">
                      peak ₹{grouped(Math.round(totals.peak))} committed at once
                    </span>
                  </td>

                  <Td className="font-semibold">
                    ₹{grouped(Math.round(totals.deployed))}
                  </Td>

                  <td colSpan={4} className="px-3 py-2 text-right text-[10px] uppercase tracking-[0.08em] text-muted">
                    {totals.open > 0 ? "Realised + running" : "Realised"}
                  </td>

                  <Td>
                    <Money value={totals.realised + totals.running} pending={totals.open > 0} />
                  </Td>
                </tr>
              </tfoot>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

function TradeRow({
  trade,
  notes,
  expanded,
  onToggle,
}: {
  trade: StrategyTrade;
  notes: TradeNotes;
  expanded: boolean;
  onToggle: () => void;
}) {
  const open = trade.status === "open";
  const profit = open ? (trade.mtm?.profit ?? null) : trade.profit;
  const mark = open ? trade.mtm?.price ?? null : trade.sell?.price ?? null;

  return (
    <>
      <tr className="border-t border-line hover:bg-surface2">
        <Td className="text-left">{istClock(trade.buy.at)}</Td>

        <td className="px-3 py-1.5 text-left align-top">
          <button
            type="button"
            onClick={onToggle}
            aria-expanded={expanded}
            className="flex items-center gap-1 text-left"
          >
            {expanded ? (
              <ChevronDown size={11} className="text-faint" aria-hidden />
            ) : (
              <ChevronRight size={11} className="text-faint" aria-hidden />
            )}
            <span className="font-mono text-[12px] font-semibold">{trade.symbol}</span>
            <span
              className={`ml-1 rounded-[3px] border px-1 py-px text-[9.5px] font-bold uppercase tracking-[0.08em] ${
                trade.side === "SHORT"
                  ? "border-neg/40 text-neg"
                  : "border-pos/40 text-pos"
              }`}
            >
              {trade.side}
            </span>
          </button>
          <TagChips note={notes.notes[trade._id]} />
        </td>

        <td className="px-3 py-1.5 text-left align-top">
          <span className="text-[11.5px]">{trade.strategyName}</span>
          <span className="block text-[10px] text-faint">
            v{trade.strategyVersion} · {trade.setupLabel}
          </span>
        </td>

        <td className="px-3 py-1.5 text-left align-top">
          <span className="font-mono text-[11px]">{trade.instrument.tradingsymbol}</span>
          <span className="block text-[10px] text-faint">
            {trade.qty} qty · {trade.instrument.lotSize}/lot
            {trade.riskCapped ? (
              <span className="ml-1 text-alert" title="Premium was below the risk budget — the real stop was the premium going to zero">
                capped
              </span>
            ) : null}
          </span>
        </td>

        <Td>{fmtPrice(trade.buy.price)}</Td>
        <Td title={`${trade.qty} x ${fmtPrice(trade.buy.price)}`}>
          ₹{grouped(Math.round(tradeCost(trade)))}
        </Td>
        <Td className={open ? "text-muted" : ""}>{mark == null ? DASH : fmtPrice(mark)}</Td>
        <Td className="text-[11px]">
          {open ? (
            <span className="text-accent">open</span>
          ) : trade.sell ? (
            <span title={istClock(trade.sell.at)}>{trade.sell.reason}</span>
          ) : (
            DASH
          )}
        </Td>
        <Td>{fmtPrice(trade.stop)}</Td>
        <Td>
          {fmtPrice(trade.target)}
          {trade.step > 1 ? (
            <span className="ml-1 text-[10px] text-accent" title={`Trailed ${trade.step - 1}x`}>
              ×{trade.step - 1}
            </span>
          ) : null}
        </Td>
        <Td>
          <Money value={profit} pending={open} />
        </Td>
      </tr>

      {expanded ? (
        <tr className="bg-sunken">
          <td colSpan={11} className="px-4 py-3">
            <Detail trade={trade} notes={notes} />
          </td>
        </tr>
      ) : null}
    </>
  );
}

function Detail({ trade, notes }: { trade: StrategyTrade; notes: TradeNotes }) {
  const { trigger } = trade;
  const short = trade.side === "SHORT";
  return (
    <div className="flex flex-col gap-3">
    <div className="flex flex-wrap gap-x-10 gap-y-3 text-[11.5px]">
      <Field label="Trigger">
        {trigger.level.kind === "support" ? "Support" : "Resistance"} {trigger.level.pivot} at{" "}
        <strong>{fmtPrice(trigger.level.value)}</strong>, strike {grouped(trigger.level.strike, 2)}
        , skew{" "}
        {trigger.level.skew == null ? "one-sided" : `${grouped(trigger.level.skew, 1)}×`}, pivot and
        strike agree to {grouped(trigger.level.gapPct, 2)}%
      </Field>

      {trigger.basis ? (
        <Field label="Held above">
          Major support {trigger.basis.pivot} at {fmtPrice(trigger.basis.value)} (skew{" "}
          {trigger.basis.skew == null ? "one-sided" : `${grouped(trigger.basis.skew, 1)}×`})
        </Field>
      ) : null}

      <Field label="At entry">
        Spot {fmtPrice(trigger.spot)} · 21 EMA {fmtPrice(trigger.ema)}
        {trigger.crossedAt ? ` · crossed ${istClock(trigger.crossedAt)}` : ""}
      </Field>

      {trigger.retracement ? (
        <Field label="Retracement">
          {short ? "Rallied" : "Pulled back"} to{" "}
          <strong>{fmtPrice(trigger.retracement.extreme)}</strong> at{" "}
          {istClock(trigger.retracement.at)} — {grouped(trigger.retracement.emaGapPct, 2)}% off the
          21 EMA — then turned {short ? "down" : "up"}{" "}
          {grouped(trigger.retracement.turnPct, 2)}% into the entry
        </Field>
      ) : null}

      <Field label="Risk">
        ₹{grouped(Math.round(trade.riskPerUnit * trade.qty))} planned ·{" "}
        {fmtPrice(trade.riskPerUnit)}/unit
      </Field>

      {trade.ladder.length > 0 ? (
        <Field label="Trail">
          {trade.ladder.map((step) => (
            <span key={step.step} className="mr-3 inline-block">
              {istClock(step.at)} → stop {fmtPrice(step.stop)} locks ₹{grouped(Math.round(step.locked))}
            </span>
          ))}
        </Field>
      ) : null}

      <Field label="Record">
        <code className="font-mono text-[10.5px] text-faint">{trade._id}</code>
      </Field>
    </div>

    <div className="border-t border-line pt-3">
      <TradeTagger
        target={{
          id: trade._id,
          source: "live",
          tradingDate: trade.tradingDate,
          symbol: trade.symbol,
        }}
        note={notes.notes[trade._id]}
        tags={notes.tags}
        onSave={notes.save}
        disabled={!notes.configured}
      />
      {notes.error ? (
        <p className="mt-1 text-[10.5px] text-neg">{notes.error}</p>
      ) : null}
    </div>
    </div>
  );
}

function EngineStrip({
  engines,
  strategies,
}: {
  engines: EngineSnapshot[];
  strategies: StrategyDefinition[];
}) {
  const [shown, setShown] = useState<string | null>(null);
  if (engines.length === 0) return null;

  return (
    <section className="mb-4 flex flex-col gap-2">
      {engines.map((engine) => {
        const definition = strategies.find((s) => s.id === engine.strategyId);
        const live = engine.status === "running";
        const expanded = shown === engine.strategyId;

        return (
          <div
            key={engine.strategyId}
            className="rounded-md border border-line bg-surface px-4 py-2.5"
          >
            <div className="flex flex-wrap items-center gap-3 text-[11.5px]">
              <span
                className={`h-[7px] w-[7px] shrink-0 rounded-full ${
                  live ? "bg-pos" : engine.status === "error" ? "bg-neg" : "bg-faint"
                }`}
                aria-hidden
              />
              <span className="font-semibold">{engine.strategyName}</span>
              <span className="text-[10px] uppercase tracking-[0.1em] text-muted">
                v{engine.version} · {engine.status}
              </span>

              {live ? (
                <>
                  <Chip>{engine.watching} watching</Chip>
                  <Chip>{engine.emaReady} EMA ready</Chip>
                  <Chip>
                    {engine.entriesOpen ? "entries open" : `entries shut (${engine.entryCutoffIst})`}
                  </Chip>
                  {engine.basedOn ? <Chip>levels from {engine.basedOn}</Chip> : null}
                  {Object.entries(engine.rejected).map(([reason, count]) => (
                    <Chip key={reason}>
                      <span className="text-alert">{count}</span> {reason.replace(/-/g, " ")}
                    </Chip>
                  ))}
                </>
              ) : engine.detail ? (
                <span className="text-muted">{engine.detail}</span>
              ) : null}

              {definition ? (
                <button
                  type="button"
                  onClick={() =>
                    setShown((current) => (current === engine.strategyId ? null : engine.strategyId))
                  }
                  aria-expanded={expanded}
                  className="ml-auto text-[11px] text-accent"
                >
                  {expanded ? "Hide rule" : "Show rule"}
                </button>
              ) : null}
            </div>

            {expanded && definition ? (
              <div className="mt-3 border-t border-line pt-3">
                <ol className="flex flex-col gap-1 text-[11.5px] leading-snug text-ink2">
                  {definition.spec.map((line, index) => (
                    <li key={index}>{line}</li>
                  ))}
                </ol>
                {definition.params.uEntry && definition.legRisk ? (
                  <p className="mt-2 text-[10.5px] text-faint">
                    {legSummary(definition)}
                  </p>
                ) : null}
                <p className="mt-2 text-[10.5px] text-faint">
                  {definition.legRisk ? (
                    plainSetups(definition).length > 0 ? (
                      <>
                        {plainSetups(definition).join(", ")}: ₹{definition.risk.rupeesPerTrade} risk ·{" "}
                        {definition.risk.lots} lot · {definition.risk.moneyness} · 1:
                        {definition.risk.rewardMultiple} then laddered trail, first trail at 1:
                        {definition.risk.trailStartMultiple} to +₹
                        {definition.risk.trailLockMultiple * definition.risk.rupeesPerTrade} ·{" "}
                      </>
                    ) : null
                  ) : (
                    <>
                      ₹{definition.risk.rupeesPerTrade} risk · {definition.risk.lots} lot ·{" "}
                      {definition.risk.moneyness} · 1:{definition.risk.rewardMultiple} then{" "}
                      {definition.risk.trail === "ladder" ? "laddered trail" : "one trail step"} ·{" "}
                      {definition.params.emaPeriod} EMA on {definition.params.emaIntervalMinutes}m ·
                      {definition.params.entryBasis === "adr" ? (
                        <>
                          {" "}retrace within {definition.params.adrZoneMultiple} ADR of it, enter on
                          a {definition.params.adrTurnMultiple} ADR turn (ADR ={" "}
                          {definition.params.adrPeriod}-session average daily range)
                        </>
                      ) : (
                        <>
                          {" "}retrace within {definition.params.emaZonePct}% of it, enter on a{" "}
                          {definition.params.entryReboundPct}% turn
                        </>
                      )}{" "}
                      · first trail at 1:
                      {definition.risk.trailStartMultiple} to +₹
                      {definition.risk.trailLockMultiple * definition.risk.rupeesPerTrade}, then one
                      step behind ·{" "}
                    </>
                  )}
                  runs to {definition.params.entryCutoffIst}, flat at {definition.params.flattenIst} · max{" "}
                  {definition.params.maxOpenTrades} open across all strategies
                </p>
              </div>
            ) : null}

            {engine.errors.length > 0 ? (
              <ul className="mt-2 flex flex-col gap-0.5 text-[10.5px] text-faint">
                {engine.errors.map((note, index) => (
                  <li key={index}>{note}</li>
                ))}
              </ul>
            ) : null}
          </div>
        );
      })}
    </section>
  );
}

function Money({ value, pending }: { value: number | null; pending: boolean }) {
  if (value == null) return <span className="text-faint">{DASH}</span>;
  const rounded = Math.round(value);
  return (
    <span
      className={`font-semibold ${
        pending ? "text-muted" : rounded > 0 ? "text-pos" : rounded < 0 ? "text-neg" : ""
      }`}
    >
      {rounded >= 0 ? "+" : "−"}₹{grouped(Math.abs(rounded))}
    </span>
  );
}

function Rupees({ label, value, muted }: { label: string; value: number; muted?: boolean }) {
  const rounded = Math.round(value);
  return (
    <span className="flex items-center gap-1.5 text-[11px]">
      <span className="text-muted">{label}</span>
      <span
        className={`tnum font-mono font-semibold ${
          muted ? "text-muted" : rounded > 0 ? "text-pos" : rounded < 0 ? "text-neg" : "text-ink"
        }`}
      >
        {rounded >= 0 ? "+" : "−"}₹{grouped(Math.abs(rounded))}
      </span>
    </span>
  );
}

function Chip({ children }: { children: React.ReactNode }) {
  return (
    <span className="rounded-[3px] border border-linestrong px-1.5 py-px text-[10px] text-muted">
      {children}
    </span>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="max-w-[52ch]">
      <span className="block font-display text-[9.5px] font-bold uppercase tracking-[0.12em] text-faint">
        {label}
      </span>
      <span className="text-ink2">{children}</span>
    </div>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <section className="mb-5 overflow-hidden rounded-md border border-line bg-surface">
      <div className="border-b border-line px-4 py-3">
        <h2 className="font-display text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
          Trades
        </h2>
      </div>
      <div className="px-4 py-4">{children}</div>
    </section>
  );
}

function Th({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return <th className={`px-3 py-2 text-right font-medium ${className}`}>{children}</th>;
}

function Td({
  children,
  className = "",
  title,
}: {
  children: React.ReactNode;
  className?: string;
  title?: string;
}) {
  return (
    <td title={title} className={`tnum px-3 py-1.5 text-right align-top font-mono ${className}`}>
      {children}
    </td>
  );
}
