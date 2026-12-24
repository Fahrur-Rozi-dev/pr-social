import { NextRequest, NextResponse } from "next/server";
import { requireAdmin } from "@/lib/auth";
import { addEvent, db, type AccountRow, type JobRow } from "@/lib/db";


export async function GET() {
  const denied = await requireAdmin();
  if (denied) return denied;
  const jobs = db().prepare("SELECT * FROM jobs ORDER BY id DESC LIMIT 100").all() as JobRow[];
  return NextResponse.json({ jobs });
}

export async function POST(req: NextRequest) {
  const denied = await requireAdmin();
  if (denied) return denied;
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;

  const accountId = Number(body.account_id || body.accountId || 0);
  const account = db().prepare("SELECT * FROM accounts WHERE id = ?").get(accountId) as
    | AccountRow
    | undefined;
  if (!account) {
    return NextResponse.json({ error: "account not found" }, { status: 404 });
  }

  const serviceId = Number(body.service_id || body.serviceId || 1);
  const action = String(body.action || (serviceId === 2 ? "like" : "follow")).toLowerCase();
  if (!["follow", "like"].includes(action)) {
    return NextResponse.json({ error: "action must be follow or like" }, { status: 400 });
  }
  const unlimited = body.unlimited ? 1 : 0;
  const targetCount = unlimited ? 0 : Math.max(1, Number(body.count || body.target_count || 1));

  const job = db()
    .prepare(
      `INSERT INTO jobs (account_id, worker_id, service_id, action, target_count, unlimited, status)
       VALUES (@account_id, @worker_id, @service_id, @action, @target_count, @unlimited, 'queued')
       RETURNING *`
    )
    .get({
      account_id: account.id,
      worker_id: account.worker_id,
      service_id: serviceId,
      action,
      target_count: targetCount,
      unlimited,
    }) as JobRow;

  addEvent({
    accountId: account.id,
    jobId: job.id,
    message: `Job #${job.id} queued (${action}, ${unlimited ? "unlimited" : targetCount + " task"})`,
  });
  return NextResponse.json({ job }, { status: 201 });
}

export async function PATCH(req: NextRequest) {
  const denied = await requireAdmin();
  if (denied) return denied;
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;
  const id = Number(body.id || 0);
  const action = String(body.action || "");
  if (!id || !["cancel", "pause", "resume"].includes(action)) {
    return NextResponse.json({ error: "id and action cancel|pause|resume are required" }, { status: 400 });
  }
  const job = db().prepare("SELECT * FROM jobs WHERE id = ?").get(id) as JobRow | undefined;
  if (!job) return NextResponse.json({ error: "job not found" }, { status: 404 });

  const status = action === "cancel" ? "cancelled" : action === "pause" ? "paused" : "queued";
  const updated = db()
    .prepare("UPDATE jobs SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? RETURNING *")
    .get(status, id) as JobRow;
  addEvent({ accountId: job.account_id, jobId: id, level: "warn", message: `Job #${id} ${status}` });
  return NextResponse.json({ job: updated });
}
