import { NextRequest, NextResponse } from "next/server";
import { requireWorker } from "@/lib/auth";
import { addEvent, db } from "@/lib/db";


export async function POST(req: NextRequest) {
  const denied = requireWorker(req);
  if (denied) return denied;
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;

  const workerId = String(body.worker_id || body.workerId || "").trim();
  if (!workerId) return NextResponse.json({ error: "worker_id is required" }, { status: 400 });

  const name = String(body.name || workerId);
  const status = String(body.status || "online");
  const accountName = body.account_name ? String(body.account_name) : null;
  const igUsername = body.ig_username ? String(body.ig_username) : null;
  const profilePath = body.profile_path ? String(body.profile_path) : null;
  const currentJobId = body.current_job_id ? Number(body.current_job_id) : null;
  const currentOrderId = body.current_order_id ? String(body.current_order_id) : null;
  const message = body.message ? String(body.message) : null;
  const retryAfter = body.retry_after == null ? null : Number(body.retry_after);
  const cooldownUntil = body.cooldown_until ? String(body.cooldown_until) : null;
  const action = body.action ? String(body.action).toLowerCase() : null;

  // A suspended account's worker must stay offline; its idle heartbeat would
  // otherwise flip the row back to online/running.
  const suspendedAccount = db()
    .prepare("SELECT id FROM accounts WHERE worker_id = ? AND status = 'suspended'")
    .get(workerId) as { id: number } | undefined;
  if (suspendedAccount) {
    db()
      .prepare(
        `UPDATE workers SET status='offline', message='account suspended', current_job_id=NULL,
         current_order_id=NULL, follow_cooldown_until=NULL, like_cooldown_until=NULL,
         last_seen_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?`
      )
      .run(workerId);
    const worker = db().prepare("SELECT * FROM workers WHERE id = ?").get(workerId);
    return NextResponse.json({ ok: true, worker: worker ?? null });
  }

  const worker = db()
    .prepare(
      `INSERT INTO workers (id, name, status, account_name, ig_username, profile_path, last_seen_at, current_job_id, current_order_id, message, retry_after, cooldown_until, follow_cooldown_until, like_cooldown_until)
       VALUES (@id, @name, @status, @account_name, @ig_username, @profile_path, CURRENT_TIMESTAMP, @current_job_id, @current_order_id, @message, @retry_after, @cooldown_until,
               CASE WHEN @action = 'follow' THEN @cooldown_until ELSE NULL END,
               CASE WHEN @action = 'like' THEN @cooldown_until ELSE NULL END)
       ON CONFLICT(id) DO UPDATE SET
         name=@name, status=@status, account_name=@account_name, ig_username=@ig_username,
         profile_path=@profile_path, last_seen_at=CURRENT_TIMESTAMP,
         current_job_id=@current_job_id, current_order_id=@current_order_id,
         message=@message,
         retry_after=COALESCE(@retry_after, retry_after),
         cooldown_until=COALESCE(@cooldown_until, cooldown_until),
         follow_cooldown_until=CASE WHEN @action = 'follow' AND @cooldown_until IS NOT NULL THEN @cooldown_until ELSE follow_cooldown_until END,
         like_cooldown_until=CASE WHEN @action = 'like' AND @cooldown_until IS NOT NULL THEN @cooldown_until ELSE like_cooldown_until END,
         updated_at=CURRENT_TIMESTAMP
       RETURNING *`
    )
    .get({
      id: workerId,
      name,
      status,
      account_name: accountName,
      ig_username: igUsername,
      profile_path: profilePath,
      current_job_id: currentJobId,
      current_order_id: currentOrderId,
      message,
      retry_after: retryAfter,
      cooldown_until: cooldownUntil,
      action,
    });

  if (message) {
    addEvent({ workerId, level: status === "error" ? "error" : "info", message });
  }
  return NextResponse.json({ ok: true, worker });
}
