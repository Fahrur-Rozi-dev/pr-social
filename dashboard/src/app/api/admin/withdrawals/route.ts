import { NextRequest, NextResponse } from "next/server";
import { requireAdmin } from "@/lib/auth";
import { addEvent, db } from "@/lib/db";

export async function POST(req: NextRequest) {
  const denied = await requireAdmin();
  if (denied) return denied;
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;
  const id = Number(body.id || 0);
  const action = String(body.action || "");
  if (!id || !["paid", "reject"].includes(action)) {
    return NextResponse.json({ error: "id and action paid|reject are required" }, { status: 400 });
  }
  const note = body.note ? String(body.note) : null;
  const request = db()
    .prepare(
      `UPDATE withdraw_requests
       SET status = ?, note = COALESCE(?, note), decided_at = CURRENT_TIMESTAMP
       WHERE id = ? AND status = 'pending' RETURNING *`
    )
    .get(action === "paid" ? "paid" : "rejected", note, id);
  if (!request) {
    return NextResponse.json({ error: "request not found or already decided" }, { status: 404 });
  }
  addEvent({ level: action === "paid" ? "info" : "warn", message: `Withdraw #${id} ${action === "paid" ? "paid" : "rejected"}` });
  return NextResponse.json({ request });
}
