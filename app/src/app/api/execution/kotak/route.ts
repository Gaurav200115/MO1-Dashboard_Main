import { NextResponse } from "next/server";
import { kotakDesk } from "@/lib/execution/desk";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/**
 * The Kotak desk's live-orders switch and kill switch - the same as /api/execution, for
 * Kotak Neo (Stage 1, 2026-12-21). Its own switch: turning it on needs KOTAK_LIVE_ALLOWED=true
 * on the server and the word LIVE typed at the desk, and never touches Zerodha's.
 *
 *   GET                                   status and today's Kotak positions
 *   POST { action: "mode", mode, confirm }  "live" | "paper"
 *   POST { action: "kill" }               off, and exit every Kotak position
 */
export async function GET() {
  return NextResponse.json(await kotakDesk().status(), { headers: { "cache-control": "no-store" } });
}

export async function POST(request: Request) {
  let body: { action?: string; mode?: string; confirm?: string };
  try {
    body = (await request.json()) as typeof body;
  } catch {
    return NextResponse.json({ error: "Expected a JSON body" }, { status: 400 });
  }

  if (body.action === "kill") {
    const result = await kotakDesk().kill();
    return NextResponse.json({ ok: true, ...result, status: await kotakDesk().status() });
  }

  if (body.action === "mode" && (body.mode === "live" || body.mode === "paper")) {
    const result = await kotakDesk().setMode(body.mode, body.confirm);
    if (!result.ok) return NextResponse.json(result, { status: 409 });
    return NextResponse.json({ ok: true, status: await kotakDesk().status() });
  }

  return NextResponse.json({ error: 'Expected { action: "mode", mode } or { action: "kill" }' }, { status: 400 });
}
