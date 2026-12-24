import { NextRequest, NextResponse } from "next/server";
import { requireWorker } from "@/lib/auth";
import { addEvent } from "@/lib/db";


export async function POST(req: NextRequest) {
  const denied = requireWorker(req);
  if (denied) return denied;
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;
  const workerId = String(body.worker_id || body.workerId || "").trim();
  const message = String(body.message || "").trim();
  if (!workerId || !message) {
    return NextResponse.json({ error: "worker_id and message are required" }, { status: 400 });
  }
  addEvent({
    accountId: body.account_id ? Number(body.account_id) : null,
    workerId,
    jobId: body.job_id ? Number(body.job_id) : null,
    level: String(body.level || "info"),
    message,
  });
  return NextResponse.json({ ok: true });
}
