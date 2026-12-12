import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { mongoMessage } from "@/lib/mongo";
import { getRun } from "@/lib/backtest/store";
import { getAnalysis, queueAnalysis } from "@/lib/backtest/analysis";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/**
 * Trade analytics & strategy optimization engine.
 *
 *   GET  /api/backtest/analysis?run=<id>[&light=1]   the stored analysis (light: status only)
 *   POST /api/backtest/analysis { run }              queue it - the VPS worker computes it
 */

export async function GET(request: NextRequest) {
  const id = request.nextUrl.searchParams.get("run")?.trim();
  if (!id) return NextResponse.json({ error: "run is required" }, { status: 400 });
  try {
    const doc = await getAnalysis(id, request.nextUrl.searchParams.get("light") === "1");
    return NextResponse.json({ analysis: doc }, { headers: { "cache-control": "no-store" } });
  } catch (err) {
    return NextResponse.json({ error: mongoMessage(err) }, { status: 502 });
  }
}

export async function POST(request: NextRequest) {
  let id: string | undefined;
  try {
    id = String(((await request.json()) as { run?: unknown }).run ?? "").trim() || undefined;
  } catch {
    // fall through to the 400
  }
  if (!id) return NextResponse.json({ error: "run is required" }, { status: 400 });
  try {
    const run = await getRun(id, { status: 1 });
    if (!run || run.status !== "done") {
      return NextResponse.json({ error: "the run is not finished" }, { status: 409 });
    }
    return NextResponse.json({ analysis: await queueAnalysis(id) }, { headers: { "cache-control": "no-store" } });
  } catch (err) {
    return NextResponse.json({ error: mongoMessage(err) }, { status: 502 });
  }
}
