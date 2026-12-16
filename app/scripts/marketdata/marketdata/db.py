"""PostgreSQL helpers: connect, create the tables, bulk insert, done markers, gaps, the call log."""
import datetime as dt

import psycopg

from .config import ROOT, need

SCHEMA = ROOT / "sql" / "schema.sql"


def connect():
    return psycopg.connect(need("DATABASE_URL"))


class SchemaLocked(Exception):
    """Another session holds the archive tables, so the schema script could not take its locks."""


def init_schema(conn, wait="2min"):
    """The schema script's ALTER TABLEs need a moment of exclusive access, even when there is nothing
    to add. A session left idle in a transaction blocks that for as long as it stays open (the backtest
    worker, 2026-12-16: hours, silently) - so wait at most `wait`, then say who is in the way."""
    conn.execute(f"SET LOCAL lock_timeout = '{wait}'")   # this transaction only: ends with it
    try:
        conn.execute(SCHEMA.read_text(encoding="utf-8"))
        conn.commit()
    except psycopg.errors.LockNotAvailable:
        conn.rollback()
        holders = conn.execute(
            "SELECT pid, coalesce(nullif(application_name, ''), usename), state, "
            "date_trunc('second', now() - xact_start) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid() AND xact_start IS NOT NULL "
            "ORDER BY xact_start").fetchall()
        conn.rollback()
        raise SchemaLocked("; ".join(f"pid {p} ({who}, {state}, transaction open {age})"
                                     for p, who, state, age in holders) or "unknown") from None


def insert_rows(conn, table, columns, rows, fill=None, key=None):
    """Bulk insert through COPY into a temp table, then INSERT ... ON CONFLICT DO NOTHING, so a
    re-run never duplicates and never fails on rows already stored. Returns rows added.
    Does not commit - the caller commits together with the done markers.

    `fill` (with the table's primary-key columns as `key`): columns a row already stored may be
    missing - e.g. `oi` on option rows saved before it was kept. On a conflict those columns are
    filled in where they are still empty; nothing else about the stored row changes."""
    if not rows:
        return 0
    cols = ", ".join(columns)
    tmp = f"_load_{table}"
    conn.execute(f"CREATE TEMP TABLE IF NOT EXISTS {tmp} (LIKE {table} INCLUDING DEFAULTS) ON COMMIT DELETE ROWS")
    with conn.cursor() as cur:
        with cur.copy(f"COPY {tmp} ({cols}) FROM STDIN") as cp:
            for r in rows:
                cp.write_row(r)
        if fill:
            conflict = (f"ON CONFLICT ({', '.join(key)}) DO UPDATE SET "
                        + ", ".join(f"{c} = EXCLUDED.{c}" for c in fill)
                        + " WHERE " + " OR ".join(f"({table}.{c} IS NULL AND EXCLUDED.{c} IS NOT NULL)"
                                                  for c in fill))
        else:
            conflict = "ON CONFLICT DO NOTHING"
        cur.execute(f"INSERT INTO {table} ({cols}) SELECT {cols} FROM {tmp} {conflict}")
        added = cur.rowcount
        cur.execute(f"DELETE FROM {tmp}")
    return added


def done_keys(conn, dataset, symbol=None):
    """{(symbol, series, d)} already finished for a dataset."""
    q = "SELECT symbol, series, d FROM done WHERE dataset = %s" + (" AND symbol = %s" if symbol else "")
    return {tuple(r) for r in conn.execute(q, (dataset, symbol) if symbol else (dataset,))}


def mark_done(conn, dataset, symbol, series, d, rows):
    conn.execute(
        "INSERT INTO done (dataset, symbol, series, d, rows) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (dataset, symbol, series, d) DO UPDATE SET rows = EXCLUDED.rows, finished_at = now()",
        (dataset, symbol, series, d, rows))
    conn.execute("DELETE FROM gaps WHERE dataset = %s AND symbol = %s AND series = %s AND d = %s",
                 (dataset, symbol, series, d))


def add_gap(conn, dataset, symbol, series, d, reason):
    """Record a failed try; every further failure of the same piece adds one to `attempts`."""
    conn.execute(
        "INSERT INTO gaps (dataset, symbol, series, d, reason) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (dataset, symbol, series, d) DO UPDATE SET reason = EXCLUDED.reason, logged_at = now(), "
        "attempts = gaps.attempts + 1", (dataset, symbol, series, d, reason[:300]))


def gaps(conn, dataset, retryable_only=False, max_attempts=None):
    """[(symbol, series, d, reason, attempts)] for a dataset; retryable_only drops the given-up ones."""
    q = "SELECT symbol, series, d, reason, attempts FROM gaps WHERE dataset = %s"
    args = [dataset]
    if retryable_only:
        q += " AND attempts < %s"
        args.append(max_attempts)
    return [tuple(r) for r in conn.execute(q + " ORDER BY d, symbol, series", args)]


def given_up(conn, dataset, max_attempts):
    """{(symbol, series, d)} that failed max_attempts times - no longer retried."""
    return {tuple(r) for r in conn.execute(
        "SELECT symbol, series, d FROM gaps WHERE dataset = %s AND attempts >= %s", (dataset, max_attempts))}


def log_call(conn, run_id, dataset, what, win, status, rows, seconds, workers=1, note=""):
    conn.execute(
        "INSERT INTO download_log (run_id, dataset, what, win, status, rows, seconds, workers, note) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (run_id, dataset, what, win, status, rows, round(seconds, 2), workers, note))


def calls_today(conn):
    """Dhan calls logged since midnight IST - for the 100,000-a-day limit."""
    return conn.execute(
        "SELECT count(*) FROM download_log WHERE dataset NOT IN ('fo_bhavcopy', 'cm_bhavcopy', "
        "'corporate_actions', 'fo_ban', 'stock_list') AND logged_at >= "
        "date_trunc('day', now() AT TIME ZONE 'Asia/Kolkata') AT TIME ZONE 'Asia/Kolkata'").fetchone()[0]


def get_meta(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key = %s", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn, key, value):
    conn.execute("INSERT INTO meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                 (key, str(value)))


def calendar(conn):
    return {d: t for d, t in conn.execute("SELECT d, trading_day FROM trading_calendar")}


def set_calendar(conn, d, trading):
    conn.execute("INSERT INTO trading_calendar (d, trading_day) VALUES (%s, %s) "
                 "ON CONFLICT (d) DO UPDATE SET trading_day = EXCLUDED.trading_day", (d, trading))


def compress_before(conn, table, before):
    """Compress every chunk of `table` that ends before `before` (a date or datetime).
    Chunks still being filled are left alone. Returns the number of chunks compressed."""
    if not isinstance(before, dt.datetime):
        before = dt.datetime.combine(before, dt.time(), tzinfo=dt.timezone.utc)
    chunks = conn.execute(
        "SELECT format('%%I.%%I', chunk_schema, chunk_name) FROM timescaledb_information.chunks "
        "WHERE hypertable_name = %s AND NOT is_compressed AND range_end <= %s", (table, before)).fetchall()
    for (chunk,) in chunks:
        conn.execute("SELECT compress_chunk(%s::regclass, if_not_compressed => true)", (chunk,))
    conn.commit()
    return len(chunks)
