"""The long-running worker: takes queued runs one at a time and replays them.

A separate service from the downloader on purpose. A three-month backtest should
not be able to delay the nightly download, and a download failure should not be
able to stop a backtest.

One run at a time, deliberately. The replay is PostgreSQL-bound and two of them
would mostly contend for the same pages; and a queue that is visibly one-deep is
easier to reason about from the dashboard than a pool.

    py -3.12 -m backtest.worker           # runs until stopped
    py -3.12 -m backtest.worker --once    # takes one run, then exits
"""
import argparse
import datetime as dt
import sys
import time
import traceback

from . import analysis
from . import db as archive
from . import market_hours
from . import results
from .config import LOGS, S
from .runner import ENTRY_UNTIL_OWN, data_revision, entry_until_for, fingerprint, run_range
from .strategies import SETUPS, check_against_registry, describe


def log(message):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {message}"
    print(line, flush=True)
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        with (LOGS / "worker.log").open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass          # a log that cannot be written is not a reason to stop a run


def _setups_of(strategy_ids):
    """Every leg of the named strategies - for a row queued before runs named setups."""
    return sorted(s for s, meta in SETUPS.items() if meta["strategy"] in strategy_ids)


def execute(run, conn, db):
    """Replays one claimed run and records the result."""
    run_id = run["_id"]
    start = dt.date.fromisoformat(run["from"])
    end = dt.date.fromisoformat(run["to"])
    # Older rows name strategies; a run is a set of setups now.
    setup_ids = run.get("setups") or _setups_of(run.get("strategyIds") or [])

    # A run queued from the dashboard carries no floors and no data revision -
    # the dashboard cannot see PostgreSQL, so it cannot know either. They are
    # filled in here and written back onto the run, which is also what makes
    # them visible next to the result rather than implicit in it.
    floors = run.get("gateFloors") or S.GATE_FLOORS
    # The capital ledger's starting amount, when the run was asked with one.
    capital = run.get("capitalRupees") or None
    # Lots growing with the balance (1 lot per this many rupees), when asked for.
    lot_step = (run.get("lotStepRupees") or None) if capital else None
    # Realistic costs (costs.py): N ticks of spread each way; profits not traded with.
    spread_ticks = int(run.get("spreadTicks") or 0)
    fixed_capital = bool(run.get("fixedCapital")) and bool(capital)
    # No new trade once the day's closed trades have lost this much, after charges.
    day_loss_limit = run.get("dayLossLimitRupees") or None
    # Only the month's N most liquid option stocks, when asked for.
    top_stocks = run.get("topStocks") or None
    # New entries until this time (runner.entry_until_for): every run asked from 2027-01-01 stores one (15:00
    # unless 13:00 was picked); a run stored without one was asked before that, under the rule's 13:00.
    entry_until = entry_until_for(setup_ids, run.get("entryUntilIst"), default=ENTRY_UNTIL_OWN)
    _, payload = fingerprint(setup_ids, start, end, floors,
                             data_revision(conn, start, end, setup_ids), capital, lot_step,
                             spread_ticks, fixed_capital, day_loss_limit, top_stocks, entry_until)
    results.record_conditions(db, run_id, payload)

    log(f"run {run_id}: setups {describe(setup_ids)} from {start} to {end}")

    def on_progress(done, total, day):
        results.set_progress(db, run_id, done, total, day)
        # Mon-Fri 09:15-15:15 IST the run waits here, between two days (market_hours.py).
        market_hours.wait_out(log, f"run {run_id}", before_wait=conn.rollback)

    positions, report = run_range(conn, setup_ids, start, end,
                                  floors, log=None, on_progress=on_progress, capital=capital,
                                  lot_step=lot_step, spread_ticks=spread_ticks, fixed_capital=fixed_capital,
                                  day_loss_limit=day_loss_limit, top_stocks=top_stocks, entry_until=entry_until)
    results.save_results(db, run_id, positions, report)

    summary = report["summary"]
    counts = report["gateCounts"]
    log(f"run {run_id}: done - {summary['trades']} trades, net {summary['net']:,.0f}, "
        f"{counts.get('clear', 0)} clear / {counts.get('approx', 0)} approx / "
        f"{counts.get('rejected', 0)} refused")


def end_transaction(conn):
    """psycopg keeps a transaction open after any read until commit/rollback. Left open while the
    worker sleeps, it holds share locks on the archive tables, and the downloader - which needs a
    moment of exclusive access to start (schema) and to compress chunks - waits behind it for
    hours (2026-12-16). So the worker never sleeps inside a transaction."""
    try:
        conn.rollback()
    except Exception as exc:
        log(f"could not end the archive transaction: {exc}")


def publish_coverage(conn, db):
    """Refreshes the archive snapshot the dashboard shows beside the date pickers."""
    try:
        results.save_coverage(db, archive.archive_coverage(conn))
    except Exception as exc:                       # a snapshot is not worth failing over
        log(f"could not publish coverage: {exc}")
    finally:
        end_transaction(conn)


def poll_once(conn, db):
    """Claims and runs one queued run. Returns True if one was found."""
    run = results.claim_next(db)
    if run is None:
        return False
    try:
        execute(run, conn, db)
    except Exception as exc:                       # a bad run must not kill the worker
        log(f"run {run['_id']}: FAILED - {exc}")
        log(traceback.format_exc())
        results.fail_run(db, run["_id"], exc)
    return True


def main():
    parser = argparse.ArgumentParser(description="Backtest worker")
    parser.add_argument("--once", action="store_true",
                        help="take one queued run, then exit")
    args = parser.parse_args()

    # A run of a rule that is not the rule the desk trades is worse than no run
    # at all, because it looks like evidence. Checked before anything is claimed.
    drift = check_against_registry()
    if drift:
        log("refusing to start - the strategy mirror has drifted from registry.ts:")
        for line in drift:
            log("  " + line)
        return 1

    mongo = results.client()
    db = results.database(mongo)
    results.ensure_indexes(db)
    # One worker: an analysis left "running" was cut off by a restart - queue it again.
    db[analysis.ANALYSIS].update_many({"status": "running"}, {"$set": {"status": "queued"}})
    # The same for a backtest run (2026-12-17): the auto-deploy restarts this worker when the backtest
    # code changes, and a run it cut off would otherwise sit at "running" for ever. It replays from
    # the start; its trades are upserted by id, so nothing is doubled. (A foreground `run.py now` on
    # the VPS at that very moment would be queued too - harmless, it is the same run.)
    stranded = db[results.RUNS].update_many({"status": "running"},
                                            {"$set": {"status": "queued", "error": None}}).modified_count
    if stranded:
        log(f"queued again {stranded} run(s) cut off by the last restart")

    with archive.connect() as conn:
        publish_coverage(conn, db)

        if args.once:
            if not poll_once(conn, db) and not analysis.poll_once(conn, db, log):
                log("nothing queued")
            return 0

        log(f"worker started - polling every {S.POLL_SECONDS}s, idle Mon-Fri 09:15-15:15 IST")
        idle = 0
        while True:
            try:
                # Nothing new is claimed in market hours; the queue waits till 15:15.
                market_hours.wait_out(log, "queue", before_wait=conn.rollback)
                if poll_once(conn, db):
                    publish_coverage(conn, db)     # a run may have been waiting on new data
                    idle = 0
                elif analysis.poll_once(conn, db, log, pause=lambda: market_hours.wait_out(
                        log, "analysis", before_wait=conn.rollback)):
                    idle = 0                       # Trade analytics: only when no run is waiting
                else:
                    idle += 1
                    # The archive only changes overnight, so once an hour is
                    # plenty and keeps the poll loop cheap.
                    if idle % max(1, 3600 // S.POLL_SECONDS) == 0:
                        publish_coverage(conn, db)
                    end_transaction(conn)
                    time.sleep(S.POLL_SECONDS)
            except KeyboardInterrupt:
                log("stopped")
                return 0
            except Exception as exc:
                log(f"worker error: {exc}")
                end_transaction(conn)
                time.sleep(S.POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
