import { NextRequest, NextResponse } from "next/server";
import { requireWorker } from "@/lib/auth";
import { addEvent, db, type AccountRow, type JobRow } from "@/lib/db";


export async function POST(req: NextRequest) {
  const denied = requireWorker(req);
  if (denied) return denied;
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;
  const workerId = String(body.worker_id || body.workerId || "").trim();
  if (!workerId) return NextResponse.json({ error: "worker_id is required" }, { status: 400 });

  const database = db();
  const job = database.transaction(() => {
    // One worker runs one action at a time, but follow and like have separate
    // cooldowns. Follow wins when both are ready; a cooling action is skipped
    // so the other task can use the slot.
    const worker = database
      .prepare("SELECT follow_cooldown_until, like_cooldown_until FROM workers WHERE id = ?")
      .get(workerId) as
      | { follow_cooldown_until: string | null; like_cooldown_until: string | null }
      | undefined;
    const now = Date.now();
    const cooling = (action: string) => {
      const until = action === "follow" ? worker?.follow_cooldown_until : worker?.like_cooldown_until;
      return until ? Date.parse(until) > now : false;
    };
    const candidates = database
      .prepare(
        `SELECT j.* FROM jobs j
         JOIN accounts a ON a.id = j.account_id
         WHERE a.status = 'active'
           AND (j.worker_id IS NULL OR j.worker_id = ?)
           AND j.status IN ('queued', 'running', 'waiting')
         ORDER BY CASE j.action WHEN 'follow' THEN 0 WHEN 'like' THEN 1 ELSE 2 END, j.id`
      )
      .all(workerId) as JobRow[];
    const next = candidates.find((job) => !cooling(job.action));
    if (!next) return null;

    const account = database.prepare("SELECT * FROM accounts WHERE id = ?").get(next.account_id) as
      | AccountRow
      | undefined;
    if (!account) return null;

    database
      .prepare(
        "UPDATE jobs SET status = 'running', worker_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?"
      )
      .run(workerId, next.id);
    database
      .prepare(
        `UPDATE workers SET status='running', account_name=@account_name, ig_username=@ig_username,
         profile_path=@profile_path, current_job_id=@job_id, current_order_id=NULL,
         last_seen_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=@worker_id`
      )
      .run({
        account_name: account.name,
        ig_username: account.ig_username,
        profile_path: account.profile_path,
        job_id: next.id,
        worker_id: workerId,
      });

    return {
      job_id: next.id,
      account_id: account.id,
      account_name: account.name,
      ig_username: account.ig_username,
      api_token: account.api_token || process.env.PRSOCIAL_API_TOKEN || "",
      profile_path: account.profile_path,
      profile_dir: account.profile_dir,
      service_id: next.service_id,
      action: next.action,
      target_count: next.target_count,
      unlimited: Boolean(next.unlimited),
      done_count: next.done_count,
      attempt_count: next.attempt_count,
    };
  })();

  if (!job) {
    return NextResponse.json({ job: null });
  }
  addEvent({
    accountId: job.account_id,
    workerId,
    jobId: job.job_id,
    message: `Worker ${workerId} claimed job #${job.job_id}`,
  });
  return NextResponse.json({ job });
}
