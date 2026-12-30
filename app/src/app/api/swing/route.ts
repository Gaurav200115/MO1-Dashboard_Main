import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { mongoMessage } from "@/lib/mongo";
import { swingReply } from "@/lib/swing/service";
import { listDays, loadDay, loadPicks } from "@/lib/swing/store";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** The Swing list now; `?days=1` the stored days; `?day=YYYY-MM-DD` one of them; `?picks=1` the record. */
export async function GET(request: NextRequest) {
  const params = request.nextUrl.searchParams;
  const headers = { "cache-control": "no-store" };
  try {
    if (params.get("days")) return NextResponse.json({ days: await listDays() }, { headers });
    if (params.get("picks")) return NextResponse.json({ picks: await loadPicks() }, { headers });
    const day = params.get("day");
    if (day) {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return NextResponse.json({ error: "day must be YYYY-MM-DD" }, { status: 400 });
      return NextResponse.json({ day: await loadDay(day), scanning: false, detail: null }, { headers });
    }
    return NextResponse.json(swingReply(), { headers });
  } catch (err) {
    return NextResponse.json({ error: `Stored lists unavailable - ${mongoMessage(err)}` }, { status: 503, headers });
  }
}
