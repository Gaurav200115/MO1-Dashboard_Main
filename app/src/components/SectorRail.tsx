"use client";

import { fmtSignedPct } from "@/lib/format";
import type { SectorIndex } from "@/lib/sectorIndex";

export const ALL = "__all__";
/** Stage one — everything the overnight confluence confirmed. */
export const SPECIAL = "__special__";
/** Stage two — the subset live price has arrived at. */
export const CURRENT = "__current__";
/** Leading sectors' stocks in a range whose EMAs have just crossed, for studying by hand (2026-12-30). */
export const SWING = "__swing__";
/** The stored history, for checking the rule rather than trading it. */
export const ARCHIVE = "__archive__";
/** Paper trades taken by the strategy engine, by day. */
export const TRADES = "__trades__";
/** Where money is moving between sectors, off the stored index chain. */
export const ROTATION = "__rotation__";
/** The whole paper-trade record, filtered and broken down. */
export const ANALYSIS = "__analysis__";
/** Replays of the rules over the archive, and the runs already stored. */
export const BACKTEST = "__backtest__";
/** Trade analytics & strategy optimization engine: a backtest run measured and its exits what-if'd. */
export const OPTIMIZE = "__optimize__";
/** The overnight market-data download (Dhan + NSE -> PostgreSQL on the VPS). */
export const DOWNLOAD = "__download__";
/** History analysis: the archive by month — charts, OI and option chains of each month's most liquid stocks. */
export const HIST_MONTHS = "__hist_months__";
/** History analysis: NIFTY against India VIX. */
export const HIST_VIX = "__hist_vix__";
/** History analysis: NIFTY's option chain replayed minute by minute (2026-12-18). */
export const HIST_CHAIN = "__hist_chain__";

export default function SectorRail({
  sectors,
  indices,
  total,
  active,
  onSelect,
  special,
  swing,
  trades,
  rotation,
}: {
  sectors: Map<string, number>;
  indices: Map<string, SectorIndex>;
  total: number;
  active: string;
  onSelect: (sector: string) => void;
  /** Null until the EOD scan has produced a report. */
  special: { today: number; current: number } | null;
  /** Stocks on the Swing list; null before the first one is made. */
  swing: number | null;
  /** Today's paper trades — null while the strategy engine is not running. */
  trades: { taken: number; open: number } | null;
  /** Stored sessions behind the rotation view; null before the first backfill. */
  rotation: { sessions: number; leader: string | null } | null;
}) {
  // Indexed sectors first, sorted by today's move so the rail reads as a
  // heatmap; the sectors too thin to index sit below, ordered by size.
  const names = [...sectors.keys()].sort((a, b) => {
    const ia = indices.get(a);
    const ib = indices.get(b);
    if (ia && ib) return ib.changePct - ia.changePct;
    if (ia) return -1;
    if (ib) return 1;
    return (sectors.get(b) ?? 0) - (sectors.get(a) ?? 0);
  });

  return (
    <nav aria-label="Watchlist and sectors" className="flex flex-col gap-2">
      {special ? (
        <div className="mb-1 flex flex-col gap-2 border-b border-line pb-3">
          <h2 className="font-display text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
            Watchlist
          </h2>

          <WatchItem
            label="Current Special"
            count={special.current}
            value={CURRENT}
            active={active}
            onSelect={onSelect}
            title={`${special.current} of the ${special.today} confirmed stocks have price within the band of a level right now`}
            live={special.current > 0}
            liveLabel="Price is inside the band of a confirmed level right now"
          />

          <WatchItem
            label="Today's Special"
            count={special.today}
            value={SPECIAL}
            active={active}
            onSelect={onSelect}
            title={`${special.today} stocks where a pivot and the option chain agree`}
            live={false}
            liveLabel=""
          />

          <button
            type="button"
            onClick={() => onSelect(ARCHIVE)}
            aria-current={active === ARCHIVE}
            title="Stored levels by session, for checking how the rule performed"
            className={`flex w-full items-center rounded-[5px] px-2 py-1.5 text-left text-[12.5px] ${
              active === ARCHIVE
                ? "bg-accentsoft font-semibold text-accent"
                : "text-ink2 hover:bg-surface2"
            }`}
          >
            Archive
          </button>
        </div>
      ) : null}

      <div className="mb-1 flex flex-col gap-2 border-b border-line pb-3">
        <WatchItem
          label="Swing"
          count={swing ?? "—"}
          value={SWING}
          active={active}
          onSelect={onSelect}
          title="Stocks of the top sectors that are moving sideways and have just crossed the EMA, with news"
          live={false}
          liveLabel=""
        />
      </div>

      {/*
        Outside the `special` block on purpose: trades are worth reaching even on
        a day the scan produced nothing, because that is exactly when you want to
        check whether the engine took anything it should not have.
      */}
      <div className="mb-1 flex flex-col gap-2 border-b border-line pb-3">
        <h2 className="font-display text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
          Strategies
        </h2>
        <WatchItem
          label="Trades"
          count={trades?.taken ?? 0}
          value={TRADES}
          active={active}
          onSelect={onSelect}
          title={
            trades
              ? `${trades.taken} paper trades today, ${trades.open} still open`
              : "Paper trades taken by the strategy engine"
          }
          live={(trades?.open ?? 0) > 0}
          liveLabel="A paper position is open right now"
        />
        <button
          type="button"
          onClick={() => onSelect(ANALYSIS)}
          aria-current={active === ANALYSIS}
          title="Every paper trade on record — filter by side, time, hold, strategy and more"
          className={`flex w-full items-center rounded-[5px] px-2 py-1.5 text-left text-[12.5px] ${
            active === ANALYSIS
              ? "bg-accentsoft font-semibold text-accent"
              : "text-ink2 hover:bg-surface2"
          }`}
        >
          Trade analysis
        </button>
        <button
          type="button"
          onClick={() => onSelect(BACKTEST)}
          aria-current={active === BACKTEST}
          title="Replay the rules over the archived minute data on the VPS, and the runs already stored"
          className={`flex w-full items-center rounded-[5px] px-2 py-1.5 text-left text-[12.5px] ${
            active === BACKTEST
              ? "bg-accentsoft font-semibold text-accent"
              : "text-ink2 hover:bg-surface2"
          }`}
        >
          Backtest
        </button>
        <button
          type="button"
          onClick={() => onSelect(OPTIMIZE)}
          aria-current={active === OPTIMIZE}
          title="Trade analytics & strategy optimization: a backtest run's trades measured, and its exits replayed with one setting changed"
          className={`flex w-full items-center rounded-[5px] px-2 py-1.5 text-left text-[12.5px] ${
            active === OPTIMIZE
              ? "bg-accentsoft font-semibold text-accent"
              : "text-ink2 hover:bg-surface2"
          }`}
        >
          Trade analytics &amp; optimization
        </button>
      </div>

      <div className="mb-1 flex flex-col gap-2 border-b border-line pb-3">
        <h2 className="font-display text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
          Data
        </h2>
        <button
          type="button"
          onClick={() => onSelect(DOWNLOAD)}
          aria-current={active === DOWNLOAD}
          title="Progress of the overnight market-data download (16:00–06:00 IST)"
          className={`flex w-full items-center rounded-[5px] px-2 py-1.5 text-left text-[12.5px] ${
            active === DOWNLOAD
              ? "bg-accentsoft font-semibold text-accent"
              : "text-ink2 hover:bg-surface2"
          }`}
        >
          Data download
        </button>
      </div>

      <div className="mb-1 flex flex-col gap-2 border-b border-line pb-3">
        <h2 className="font-display text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
          History analysis
        </h2>
        <button
          type="button"
          onClick={() => onSelect(HIST_MONTHS)}
          aria-current={active === HIST_MONTHS}
          title="Each month's most liquid F&O stocks: spot with India VIX, ATM±3 options, open interest and option chain"
          className={`flex w-full items-center rounded-[5px] px-2 py-1.5 text-left text-[12.5px] ${
            active === HIST_MONTHS
              ? "bg-accentsoft font-semibold text-accent"
              : "text-ink2 hover:bg-surface2"
          }`}
        >
          Stocks by month
        </button>
        <button
          type="button"
          onClick={() => onSelect(HIST_VIX)}
          aria-current={active === HIST_VIX}
          title="NIFTY spot against India VIX, 1 minute to daily"
          className={`flex w-full items-center rounded-[5px] px-2 py-1.5 text-left text-[12.5px] ${
            active === HIST_VIX
              ? "bg-accentsoft font-semibold text-accent"
              : "text-ink2 hover:bg-surface2"
          }`}
        >
          NIFTY vs India VIX
        </button>
        <button
          type="button"
          onClick={() => onSelect(HIST_CHAIN)}
          aria-current={active === HIST_CHAIN}
          title="NIFTY's option chain minute by minute: OI, change in OI, volume, IV and Greeks, with a time slider"
          className={`flex w-full items-center rounded-[5px] px-2 py-1.5 text-left text-[12.5px] ${
            active === HIST_CHAIN
              ? "bg-accentsoft font-semibold text-accent"
              : "text-ink2 hover:bg-surface2"
          }`}
        >
          NIFTY option chain
        </button>
      </div>

      <h2 className="font-display text-[10px] font-bold uppercase tracking-[0.13em] text-muted">
        Sectors
      </h2>

      {/*
        Above the sector list rather than in the watchlist block: it is the way
        into the list, not a sibling of it — the question "which sector" comes
        before "which stock in it".
      */}
      <button
        type="button"
        onClick={() => onSelect(ROTATION)}
        aria-current={active === ROTATION}
        title={
          rotation
            ? `${rotation.sessions} stored sessions` +
              (rotation.leader ? ` · ${rotation.leader} leads on one-month excess` : "")
            : "Sector rotation — needs the stored index chain"
        }
        className={`flex w-full items-center justify-between gap-2 rounded-[5px] px-2 py-1.5 text-left text-[12.5px] ${
          active === ROTATION
            ? "bg-accentsoft font-semibold text-accent"
            : "text-ink2 hover:bg-surface2"
        }`}
      >
        <span className="shrink-0">Rotation</span>
        {/* The leader name is the useful thing to see without opening the panel,
            but it is long enough to shove the label out of its own button — so
            it truncates and the label keeps its width. */}
        <span
          className={`tnum min-w-0 truncate text-right font-mono text-[10.5px] ${
            active === ROTATION ? "text-accent" : "text-faint"
          }`}
          title={rotation?.leader ?? undefined}
        >
          {rotation?.leader ?? (rotation ? `${rotation.sessions}d` : "—")}
        </span>
      </button>

      <div className="flex flex-row flex-wrap gap-px lg:flex-col">
        <Item
          label="All companies"
          count={total}
          value={ALL}
          active={active}
          onSelect={onSelect}
        />
        {names.map((name) => (
          <Item
            key={name}
            label={name}
            count={sectors.get(name) ?? 0}
            index={indices.get(name)}
            value={name}
            active={active}
            onSelect={onSelect}
          />
        ))}
      </div>
      <p className="mt-1 max-w-[22ch] text-[10px] leading-snug text-faint">
        Indices cover sectors with more than 7 constituents.
      </p>
    </nav>
  );
}

function WatchItem({
  label,
  count,
  value,
  active,
  onSelect,
  title,
  live,
  liveLabel,
}: {
  label: string;
  count: number | string;
  value: string;
  active: string;
  onSelect: (s: string) => void;
  title: string;
  /** Something is happening right now — the only thing that pulses. */
  live: boolean;
  liveLabel: string;
}) {
  const isActive = active === value;

  return (
    <button
      type="button"
      onClick={() => onSelect(value)}
      aria-current={isActive}
      title={title}
      className={`flex w-full items-center justify-between gap-2 rounded-[5px] px-2 py-1.5 text-left text-[12.5px] ${
        isActive ? "bg-accentsoft font-semibold text-accent" : "text-ink2 hover:bg-surface2"
      }`}
    >
      <span className="flex min-w-0 items-center gap-1.5">
        {live ? (
          <span
            className="h-[7px] w-[7px] shrink-0 rounded-full bg-alert animate-report-pulse"
            aria-label={liveLabel}
          />
        ) : null}
        <span className="truncate">{label}</span>
      </span>
      <span
        className={`tnum shrink-0 font-mono text-[11px] font-semibold ${
          live ? "text-alert" : isActive ? "text-accent" : "text-faint"
        }`}
      >
        {count}
      </span>
    </button>
  );
}

function Item({
  label,
  count,
  index,
  value,
  active,
  onSelect,
}: {
  label: string;
  count: number;
  index?: SectorIndex;
  value: string;
  active: string;
  onSelect: (s: string) => void;
}) {
  const isActive = active === value;
  const rising = index ? index.changePct >= 0 : false;

  return (
    <button
      type="button"
      onClick={() => onSelect(value)}
      aria-current={isActive}
      title={index ? `${count} companies · index ${index.level.toFixed(2)}` : `${count} companies`}
      className={`flex w-auto items-center justify-between gap-2 rounded-[5px] px-2 py-1.5 text-left text-[12.5px] lg:w-full ${
        isActive ? "bg-accentsoft font-semibold text-accent" : "text-ink2 hover:bg-surface2"
      }`}
    >
      <span className="truncate">{label}</span>
      {index ? (
        <span
          className={`tnum shrink-0 font-mono text-[11px] font-semibold ${
            rising ? "text-pos" : "text-neg"
          }`}
        >
          {fmtSignedPct(index.changePct)}
        </span>
      ) : (
        <span
          className={`tnum shrink-0 font-mono text-[11px] ${
            isActive ? "text-accent" : "text-faint"
          }`}
        >
          {count}
        </span>
      )}
    </button>
  );
}
