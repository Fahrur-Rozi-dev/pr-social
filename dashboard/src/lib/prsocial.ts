import type Database from "better-sqlite3";
import { addEvent } from "@/lib/db";

// pr.social Worker API: /accounts carries the real account status
// (status, check_status, confirm.state) and /accounts/limits the caps.
const API_BASE = "https://api.pr.social/api/v1";
const UA =
  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0 Safari/537.36";
const SYNC_INTERVAL_MS = 60_000;

type PsAccount = {
  username?: string;
  status?: string;
  check_status?: string | null;
  check_reason?: string | null;
  linked_at?: string | null;
  confirm?: { state?: string; until?: string | null; confirmed_at?: string | null } | null;
};

// Second suspended signal (besides the browser redirect): pr.social's own
// checker reports the Instagram profile is gone/suspended/not found.
const SUSPENDED_REASONS = new Set(["ig_gone", "account_suspended", "account_not_found"]);

type PsLimitEntry = {
  username?: string;
  warmup?: boolean;
  like?: { wait?: number };
  follow?: { wait?: number; limit?: string | null };
};

async function psGet(
  path: string,
  token: string,
  params: Record<string, string>
): Promise<Record<string, unknown>> {
  const query = new URLSearchParams({ api_token: token, ...params });
  const res = await fetch(`${API_BASE}${path}?${query}`, {
    headers: { Accept: "application/json", "User-Agent": UA },
    signal: AbortSignal.timeout(8000),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(`pr.social ${path} HTTP ${res.status}`);
  return (await res.json()) as Record<string, unknown>;
}

/** Refresh confirm/limit columns from pr.social, at most once per minute. */
export async function syncAccountStatuses(database: Database.Database): Promise<void> {
  const last = database.prepare("SELECT value FROM meta WHERE key = 'account_sync_at'").get() as
    | { value: string }
    | undefined;
  if (last && Date.now() - Date.parse(last.value) < SYNC_INTERVAL_MS) return;
  database
    .prepare(
      `INSERT INTO meta (key, value, updated_at) VALUES ('account_sync_at', ?, CURRENT_TIMESTAMP)
       ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP`
    )
    .run(new Date().toISOString());

  const accounts = database
    .prepare("SELECT id, ig_username, api_token, worker_id, status, confirm_state, onboarded, follow_ready_at FROM accounts")
    .all() as Array<{
      id: number;
      ig_username: string;
      api_token: string;
      worker_id: string | null;
      status: string;
      confirm_state: string;
      onboarded: number;
      follow_ready_at: string | null;
    }>;
  const tokens = [
    ...new Set(accounts.map((account) => account.api_token || process.env.PRSOCIAL_API_TOKEN || "").filter(Boolean)),
  ];
  if (!accounts.length || !tokens.length) return;

  // /accounts returns every account of a token, so call it once per token.
  const byUsername = new Map<string, PsAccount>();
  for (const token of tokens) {
    try {
      const data = await psGet("/accounts", token, { page: "1", limit: "100" });
      for (const entry of (data.accounts as PsAccount[]) || []) {
        if (entry.username) byUsername.set(entry.username, entry);
      }
    } catch {
      /* keep the last known status */
    }
  }

  const update = database.prepare(
    `UPDATE accounts
     SET confirm_state=@confirm_state, confirm_until=@confirm_until, ps_status=@ps_status,
         ps_check_status=@ps_check_status, ps_limit_wait=@ps_limit_wait,
         ps_limit_reason=@ps_limit_reason, ps_limit_until=@ps_limit_until,
         ps_warmup=@ps_warmup, ps_linked_at=COALESCE(@ps_linked_at, ps_linked_at),
         ps_confirmed_at=COALESCE(@ps_confirmed_at, ps_confirmed_at),
         ps_synced_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
     WHERE id=@id`
  );
  const limitToken = tokens[0];
  for (const account of accounts) {
    const ps = byUsername.get(account.ig_username);
    let limitWait = 0;
    let limitReason = "";
    let warmup = 0;
    try {
      const limits = await psGet("/accounts/limits", limitToken, {
        usernames: account.ig_username,
      });
      const entry = ((limits.accounts as PsLimitEntry[]) || [])[0];
      limitWait = Math.max(Number(entry?.like?.wait || 0), Number(entry?.follow?.wait || 0));
      limitReason = String(entry?.follow?.limit || "");
      warmup = entry?.warmup ? 1 : 0;
    } catch {
      /* keep the last known limits */
    }
    update.run({
      id: account.id,
      confirm_state: String(ps?.confirm?.state || confirmDefault(account.id, database)),
      confirm_until: ps?.confirm?.until ? String(ps.confirm.until) : null,
      ps_status: ps ? String(ps.status || "") : "",
      ps_check_status: ps ? String(ps.check_status || "") : "",
      ps_limit_wait: limitWait,
      ps_limit_reason: limitReason,
      ps_limit_until: limitWait > 0 ? new Date(Date.now() + limitWait * 1000).toISOString() : null,
      ps_warmup: warmup,
      ps_linked_at: ps?.linked_at ? String(ps.linked_at) : null,
      ps_confirmed_at: ps?.confirm?.confirmed_at ? String(ps.confirm.confirmed_at) : null,
    });

    // First detection wins: mark suspended right away (same handling as the
    // browser-redirect signal in the result route).
    const reason = String(ps?.check_reason || "");
    if (ps && SUSPENDED_REASONS.has(reason) && account.status !== "suspended") {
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
      if (account.worker_id) {
        database
          .prepare(
            `UPDATE workers SET status='offline', message='account suspended', current_job_id=NULL,
             current_order_id=NULL, follow_cooldown_until=NULL, like_cooldown_until=NULL,
             last_seen_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP WHERE id=?`
          )
          .run(account.worker_id);
      }
      addEvent({
        accountId: account.id,
        workerId: account.worker_id || undefined,
        level: "error",
        message: `Account @${account.ig_username} has been suspended by Instagram (pr.social ${reason}); tasks stopped`,
      });
    }

    // Onboarded accounts: once pr.social reports confirmed, hold follow for
    // one day before the automatic unlimited follow job may start.
    if (
      ps &&
      !SUSPENDED_REASONS.has(reason) &&
      account.onboarded === 1 &&
      !account.follow_ready_at &&
      ps.confirm?.state === "confirmed" &&
      ps.confirm.confirmed_at &&
      account.status !== "suspended"
    ) {
      const readyAt = new Date(Date.parse(ps.confirm.confirmed_at) + 86400000)
        .toISOString()
        .slice(0, 19)
        .replace("T", " ");
      database
        .prepare("UPDATE accounts SET follow_ready_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?")
        .run(readyAt, account.id);
      if (account.worker_id) {
        database
          .prepare(
            `UPDATE workers SET follow_cooldown_until = CASE
               WHEN follow_cooldown_until IS NULL OR follow_cooldown_until < ? THEN ?
               ELSE follow_cooldown_until END, updated_at = CURRENT_TIMESTAMP WHERE id = ?`
          )
          .run(readyAt, readyAt, account.worker_id);
      }
      addEvent({
        accountId: account.id,
        workerId: account.worker_id || undefined,
        message: `Confirmed; follow tasks held until ${readyAt} (1-day post-confirm rest)`,
      });
    }
  }
}

function confirmDefault(accountId: number, database: Database.Database): string {
  const row = database.prepare("SELECT confirm_state FROM accounts WHERE id = ?").get(accountId) as
    | { confirm_state: string }
    | undefined;
  return row?.confirm_state || "unknown";
}
