import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { mongoMessage } from "@/lib/mongo";
import { DAY_LIMIT, takesDayLimit } from "@/lib/backtest/dayLimit";
import { entryUntilFor } from "@/lib/backtest/entryUntil";
import { LOT_STEP_RUPEES, runKey } from "@/lib/backtest/key";
import {
  deleteRun,
  ensureIndexes,
  getRun,
  isConfigured,
  listRuns,
  queueRun,
  readCoverage,
  runTrades,
} from "@/lib/backtest/store";
import { instrumentOf, isKnownSetup, listSetups, mixError, strategiesFor } from "@/lib/backtest/setups";
import { deleteRunNotes } from "@/lib/strategy/notes";
import { deleteAnalysis } from "@/lib/backtest/analysis";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/**
 * Backtest runs.
 *
 *   GET    /api/backtest                 every stored run, newest first
 *   GET    /api/backtest?run=<id>        one run with its trades
 *   POST   /api/backtest                 ask for a run: { strategies, from, to }
 *   DELETE /api/backtest?run=<id>        throw a run and its trades away
 *
 * Nothing here replays anything. A POST writes a `queued` row and returns; the
 * worker on the VPS is the only process with the archive in reach, and it picks
 * the row up within its poll interval. A twenty-minute replay has no business
 * inside a web request, and the 70 GB of minute data it reads has no business
 * being reachable from here.
 */

const DATE = /^\d{4}-\d{2}-\d{2}$/;

export async function GET(request: NextRequest) {
  const id = request.nextUrl.searchParams.get("run")?.trim();

  try {
    if (id) {
      const run = await getRun(id);
      if (!run) {
        return NextResponse.json({ error: "no such run" }, { status: 404 });
      }
      return ok({ run, trades: run.status === "done" ? await runTrades(id) : [] });
    }
    if (request.nextUrl.searchParams.get("list") === "1") {
      // The Trade analytics tab's run picker: a few fields of each run, nothing else.
      return ok({ runs: await listRuns(50, { status: 1, setups: 1, from: 1, to: 1, capitalRupees: 1 }) });
    }

    const [runs, coverage] = await Promise.all([listRuns(), readCoverage()]);
    return ok({ runs, coverage, setups: listSetups() });
  } catch (err) {
    return NextResponse.json(
      { configured: isConfigured(), error: mongoMessage(err) },
      { status: 502, headers: { "cache-control": "no-store" } }
    );
  }
}

export async function POST(request: NextRequest) {
  if (!isConfigured()) {
    return NextResponse.json(
      { configured: false, error: "MONGO_CONNECTION_STRING is not set" },
      { status: 503, headers: { "cache-control": "no-store" } }
    );
  }

  let body: {
    setups?: unknown;
    from?: unknown;
    to?: unknown;
    capital?: unknown;
    growLots?: unknown;
    spreadTicks?: unknown;
    fixedCapital?: unknown;
    dayLossLimit?: unknown;
    topStocks?: unknown;
    entryUntil?: unknown;
  };
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ error: "expected a JSON body" }, { status: 400 });
  }

  const ids = Array.isArray(body.setups) ? body.setups.map(String) : [];
  const from = typeof body.from === "string" ? body.from.trim() : "";
  const to = typeof body.to === "string" ? body.to.trim() : "";
  // The capital ledger's starting amount; absent or empty means no ledger.
  const capital =
    body.capital === null || body.capital === undefined || body.capital === "" ? null : Number(body.capital);

  if (ids.length === 0) {
    return NextResponse.json({ error: "pick at least one setup" }, { status: 400 });
  }
  for (const id of ids) {
    if (!isKnownSetup(id)) {
      return NextResponse.json({ error: `unknown setup ${id}` }, { status: 400 });
    }
  }
  const mixed = mixError(ids);
  if (mixed) {
    return NextResponse.json({ error: mixed }, { status: 400 });
  }
  if (!DATE.test(from) || !DATE.test(to)) {
    return NextResponse.json({ error: "from/to must be YYYY-MM-DD" }, { status: 400 });
  }
  if (from > to) {
    return NextResponse.json({ error: "the start date is after the end date" }, { status: 400 });
  }
  if (capital !== null && (!Number.isFinite(capital) || capital < 1000 || capital > 100_000_000)) {
    return NextResponse.json({ error: "capital must be between ₹1,000 and ₹10 crore" }, { status: 400 });
  }

  const dayLossLimit =
    body.dayLossLimit === null || body.dayLossLimit === undefined || body.dayLossLimit === "" ? null : Math.round(Number(body.dayLossLimit));
  if (dayLossLimit !== null) {
    if (!(dayLossLimit >= DAY_LIMIT.min && dayLossLimit <= DAY_LIMIT.max)) {
      return NextResponse.json({ error: "the daily loss limit must be between ₹500 and ₹10 lakh" }, { status: 400 });
    }
    if (!takesDayLimit(listSetups().filter((s) => ids.includes(s.setup)))) {
      return NextResponse.json({ error: "the daily loss limit works on the desk's day trades only (A/B/C and their variants)" }, { status: 400 });
    }
  }

  // Top stocks: only the month's N most liquid option stocks. Empty = every stock in the month's list.
  const topStocks = body.topStocks === null || body.topStocks === undefined || body.topStocks === "" ? null : Number(body.topStocks);
  if (topStocks !== null) {
    if (!Number.isInteger(topStocks) || topStocks < 1 || topStocks > 200) {
      return NextResponse.json({ error: "top stocks must be a whole number from 1 to 200" }, { status: 400 });
    }
    // The same rules as the daily loss limit: the desk's day replay, the one that reads the month's list -
    // on stocks: NIFTY's legs trade the one index.
    const picked = listSetups().filter((s) => ids.includes(s.setup));
    if (!takesDayLimit(picked) || picked.some((s) => instrumentOf(s) !== "STOCKS")) {
      return NextResponse.json({ error: "top stocks works on the desk's day trades on stocks only (A/B/C and their variants)" }, { status: 400 });
    }
  }

  // Entries until: new entries until this time instead of the rule's 13:00. The rule's own 13:00 is no setting.
  let entryUntil: string | null;
  try {
    entryUntil = entryUntilFor(body.entryUntil);
  } catch (err) {
    return NextResponse.json({ error: (err as Error).message }, { status: 400 });
  }
  if (entryUntil !== null && !takesDayLimit(listSetups().filter((s) => ids.includes(s.setup)))) {
    return NextResponse.json({ error: "entries until works on the desk's day trades only (A/B/C and their variants)" }, { status: 400 });
  }

  try {
    await ensureIndexes();
    // Lots growing with the balance (1 per ₹35,000) only means something on a ledger.
    const lotStep = capital !== null && body.growLots === true ? LOT_STEP_RUPEES : null;
    // Realistic costs: 0, 1 or 2 ticks each way; fixed capital only means something with a capital.
    const spreadTicks = [1, 2].includes(Number(body.spreadTicks)) ? Number(body.spreadTicks) : 0;
    const fixedCapital = capital !== null && body.fixedCapital === true;
    const id = runKey(ids, from, to, capital, lotStep, spreadTicks, fixedCapital, dayLossLimit, topStocks, entryUntil);
    const setups = [...new Set(ids)].sort();
    const strategyIds = strategiesFor(setups);
    const catalogue = listSetups();
    const { run, created } = await queueRun(id, {
      setups,
      strategyIds,
      strategies: strategyIds.map((sid) => ({
        id: sid,
        version: catalogue.find((s) => s.strategy === sid)!.version,
      })),
      from,
      to,
      // Recorded by the worker, which is the only side that knows them. Placed
      // here so the shape of a queued row matches a finished one.
      fillRule: "entry-minute-close",
      gateFloors: {},
      dataRevision: "",
      requestedBy: null,
      capitalRupees: capital === null ? null : Math.round(capital),
      lotStepRupees: lotStep,
      spreadTicks: spreadTicks || null,
      fixedCapital: fixedCapital || null,
      dayLossLimitRupees: dayLossLimit,
      topStocks,
      entryUntilIst: entryUntil,
    });

    return ok({ run, created, queued: created || run.status === "queued" });
  } catch (err) {
    return NextResponse.json(
      { configured: true, error: mongoMessage(err) },
      { status: 502, headers: { "cache-control": "no-store" } }
    );
  }
}

export async function DELETE(request: NextRequest) {
  const id = request.nextUrl.searchParams.get("run")?.trim();
  if (!id) {
    return NextResponse.json({ error: "run is required" }, { status: 400 });
  }
  try {
    // The notes live in their own collection, so without this they would
    // outlive the run and attach themselves to nothing.
    await Promise.all([deleteRun(id), deleteRunNotes(id), deleteAnalysis(id)]);
    return ok({ deleted: id });
  } catch (err) {
    return NextResponse.json(
      { configured: isConfigured(), error: mongoMessage(err) },
      { status: 502, headers: { "cache-control": "no-store" } }
    );
  }
}

function ok(body: Record<string, unknown>) {
  return NextResponse.json(
    { configured: isConfigured(), ...body },
    { headers: { "cache-control": "no-store" } }
  );
}
