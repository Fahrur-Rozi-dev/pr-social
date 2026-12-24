import { NextRequest, NextResponse } from "next/server";
import { requireWorker } from "@/lib/auth";
import { addEvent, db, type AccountRow, type AssignmentRow, type JobRow } from "@/lib/db";

// New-account guard: at most 5 follows on unlimited tasks, then one 12h rest.
const NEW_ACCOUNT_FOLLOW_LIMIT = 5;
const NEW_ACCOUNT_REST_MS = 12 * 60 * 60 * 1000;


export async function POST(req: NextRequest) {
  const denied = requireWorker(req);
  if (denied) return denied;
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;

  const workerId = String(body.worker_id || body.workerId || "").trim();
  const jobId = Number(body.job_id || body.jobId || 0);
  const orderId = String(body.order_id || body.orderId || "").trim();
  const result = String(body.result || body.status || "").trim().toLowerCase();
  const detail = body.detail ? String(body.detail) : null;
  const reward = body.reward == null ? null : Number(body.reward);
  const retryAfter = body.retry_after == null ? 0 : Number(body.retry_after);
  const action = String(body.action || "").toLowerCase();
  // The Python runner classifies failures: retryable (flood/empty/account_limit/
  // account_paused/order_not_taken or an ignored assignment) vs fatal (skip).
  const retryable = body.retryable == null ? result !== "failed" : Boolean(body.retryable);

  if (!workerId || !jobId || !orderId || !["done", "failed", "ignored", "on_check", "suspended"].includes(result)) {
    return NextResponse.json(
      { error: "worker_id, job_id, order_id and result done|failed|ignored|on_check|suspended are required" },
      { status: 400 }
    );
  }

  const database = db();
  const outcome = database.transaction(() => {
    const job = database.prepare("SELECT * FROM jobs WHERE id = ?").get(jobId) as JobRow | undefined;
    if (!job) return null;
    const account = database.prepare("SELECT * FROM accounts WHERE id = ?").get(job.account_id) as
      | AccountRow
      | undefined;
    if (!account) return null;

    const existing = database
      .prepare("SELECT * FROM assignments WHERE job_id = ? AND order_id = ? ORDER BY id DESC LIMIT 1")
      .get(jobId, orderId) as AssignmentRow | undefined;

    const finished = result === "done" || result === "on_check";
    const dbStatus = result === "on_check" ? "on_check" : finished ? "settled" : result;

    if (existing) {
      database
        .prepare(
          `UPDATE assignments
           SET status=@status, detail=@detail, reward=COALESCE(@reward, reward), finished_at=CURRENT_TIMESTAMP
           WHERE id=@id`
        )
        .run({ status: dbStatus, detail, reward, id: existing.id });
    } else {
      database
        .prepare(
          `INSERT INTO assignments (job_id, account_id, worker_id, order_id, url, action, reward, status, detail, finished_at)
           VALUES (@job_id, @account_id, @worker_id, @order_id, @url, @action, @reward, @status, @detail, CURRENT_TIMESTAMP)`
        )
        .run({
          job_id: jobId,
          account_id: account.id,
          worker_id: workerId,
          order_id: orderId,
          url: String(body.url || ""),
          action: String(body.action || job.action),
          reward,
          status: dbStatus,
          detail,
        });
    }

    if (result === "suspended") {
      // Instagram suspended the acting account: stop everything for it and
      // make the account card show it until the operator re-activates it.
      database
        .prepare(
          "UPDATE accounts SET status='suspended', last_error='Account has been suspended', updated_at=CURRENT_TIMESTAMP WHERE id=?"
        )
        .run(account.id);
      database
        .prepare(
          "UPDATE jobs SET status='paused', updated_at=CURRENT_TIMESTAMP WHERE account_id=? AND status IN ('queued','running','waiting')"
        )
        .run(account.id);
      database
        .prepare(
          `UPDATE workers SET status='offline', message='account suspended', current_job_id=NULL,
           current_order_id=NULL, follow_cooldown_until=NULL, like_cooldown_until=NULL,
           last_seen_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?`
        )
        .run(workerId);
    } else if (finished) {
      database
        .prepare(
          `UPDATE accounts
           SET tasks_completed = tasks_completed + 1, last_task_at = CURRENT_TIMESTAMP,
               last_error = NULL, updated_at = CURRENT_TIMESTAMP
           WHERE id = ?`
        )
        .run(account.id);
      database
        .prepare(
          `UPDATE jobs
           SET done_count = done_count + 1,
               status = CASE
                 WHEN status <> 'running' THEN status
                 WHEN unlimited = 1 OR done_count + 1 < target_count THEN 'running'
                 ELSE 'done' END,
               updated_at = CURRENT_TIMESTAMP
           WHERE id = ?`
        )
        .run(jobId);
    } else {
      if (result === "failed") {
        database
          .prepare(
            `UPDATE accounts SET last_error = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?`
          )
          .run(detail || result, account.id);
      }
      // Retryable outcomes (ignored assignment, flood, empty, ...) keep the job
      // running with no attempt cap, exactly like the Python runner. A fatal
      // failure stops the job (the Python runner's "skip").
      database
        .prepare(
          `UPDATE jobs
           SET attempt_count = attempt_count + 1,
               status = CASE WHEN @fatal = 1 THEN 'failed' ELSE status END,
               updated_at = CURRENT_TIMESTAMP
           WHERE id = @job_id`
        )
        .run({ fatal: retryable ? 0 : 1, job_id: jobId });
    }

    if (result !== "suspended") {
      database
        .prepare(
          `UPDATE workers SET status='online', current_order_id=NULL, last_seen_at=CURRENT_TIMESTAMP,
           message=@message, updated_at=CURRENT_TIMESTAMP,
           follow_cooldown_until=CASE
             WHEN @action = 'follow' AND @clear = 1 THEN NULL
             WHEN @action = 'follow' AND @until IS NOT NULL THEN @until
             ELSE follow_cooldown_until END,
           like_cooldown_until=CASE
             WHEN @action = 'like' AND @clear = 1 THEN NULL
             WHEN @action = 'like' AND @until IS NOT NULL THEN @until
             ELSE like_cooldown_until END
           WHERE id=@worker_id`
        )
        .run({
          message: detail || result,
          worker_id: workerId,
          action,
          clear: finished ? 1 : 0,
          until: !finished && retryAfter > 0 ? new Date(Date.now() + retryAfter * 1000).toISOString() : null,
        });
    }

    // New-account guard, once per account: on an unlimited follow task, after
    // 5 follows give the account a 12h rest from follow and mark it done.
    if (finished && action === "follow" && job.unlimited === 1) {
      const fresh = database.prepare("SELECT * FROM accounts WHERE id = ?").get(account.id) as AccountRow;
      if (fresh.new_guard_done === 0) {
        const follows = fresh.new_guard_follows + 1;
        if (follows >= NEW_ACCOUNT_FOLLOW_LIMIT) {
          const until = new Date(Date.now() + NEW_ACCOUNT_REST_MS).toISOString();
          database
            .prepare(
              `UPDATE accounts SET new_guard_follows = ?, new_guard_done = 1,
               new_guard_until = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?`
            )
            .run(follows, until, fresh.id);
          database
            .prepare(
              `UPDATE workers SET follow_cooldown_until = CASE
                 WHEN follow_cooldown_until IS NULL OR follow_cooldown_until < @until THEN @until
                 ELSE follow_cooldown_until END,
               updated_at = CURRENT_TIMESTAMP WHERE id = @worker_id`
            )
            .run({ until, worker_id: workerId });
          addEvent({
            accountId: fresh.id,
            workerId,
            jobId,
            message: `New-account guard: ${follows} follow tercapai, jeda 12 jam sampai ${until}`,
          });
        } else {
          database
            .prepare("UPDATE accounts SET new_guard_follows = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?")
            .run(follows, fresh.id);
        }
      }
    }

    return { job: database.prepare("SELECT * FROM jobs WHERE id = ?").get(jobId), account };
  })();

  if (!outcome) {
    return NextResponse.json({ error: "job or account not found" }, { status: 404 });
  }

  addEvent({
    accountId: outcome.account.id,
    workerId,
    jobId,
    level:
      result === "suspended" ? "error" : !retryable ? "error" : result === "failed" ? "warn" : "info",
    message:
      result === "suspended"
        ? `Account @${outcome.account.ig_username} has been suspended by Instagram; tasks stopped`
        : `Order ${orderId} ${result}${detail ? ` - ${detail}` : ""}`,
  });
  return NextResponse.json({ ok: true, job: outcome.job });
}
