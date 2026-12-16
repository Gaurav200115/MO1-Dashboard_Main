import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { mongoMessage } from "@/lib/mongo";
import { isConfigured, readVpsSectors } from "@/lib/backtest/sectors";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/**
 * The sector chain rebuilt from the VPS archive (backtest/sectors.py) — backtest only.
 *
 *   GET /api/backtest/sectors               the summary, the latest session, the weekly quadrant map
 *   GET /api/backtest/sectors?date=D        the same, with session D in the table
 *
 * Read-only. The chain is written on the VPS by `run.py sectors`, or by a -SEC run itself.
 */
const DATE = /^\d{4}-\d{2}-\d{2}$/;

export async function GET(request: NextRequest) {
  if (!isConfigured()) {
    return NextResponse.json({ configured: false }, { headers: { "cache-control": "no-store" } });
  }
  const date = request.nextUrl.searchParams.get("date");
  try {
    const view = await readVpsSectors(date && DATE.test(date) ? date : null);
    return NextResponse.json({ configured: true, ...view }, { headers: { "cache-control": "no-store" } });
  } catch (err) {
    return NextResponse.json(
      { configured: true, error: mongoMessage(err) },
      { status: 502, headers: { "cache-control": "no-store" } }
    );
  }
}
