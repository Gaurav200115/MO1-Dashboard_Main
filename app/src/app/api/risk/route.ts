import { NextResponse } from "next/server";
import { deskRunDays, isConfigured } from "@/lib/backtest/store";
import { mongoMessage } from "@/lib/mongo";
import { accountOf } from "@/lib/strategy/capital";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/**
 * GET /api/risk — the days the live rule's Value at Risk is read from: the longest finished backtest
 * of the desk's own legs at their live versions, null when none has been run since the rule changed -
 * and the paper desk's account, to read it against.
 */
export async function GET() {
  try {
    return NextResponse.json(
      { yardstick: await deskRunDays(), account: accountOf("paper").rupees },
      { headers: { "cache-control": "no-store" } }
    );
  } catch (err) {
    return NextResponse.json(
      { configured: isConfigured(), error: mongoMessage(err) },
      { status: 502, headers: { "cache-control": "no-store" } }
    );
  }
}
