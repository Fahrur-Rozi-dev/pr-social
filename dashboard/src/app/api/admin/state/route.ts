import { NextRequest, NextResponse } from "next/server";
import { userFromRequest } from "@/lib/auth";
import { db, employeePayout, publicAccount, type AccountRow, type AssignmentRow, type EventRow, type JobRow, type MachineRow, type UserRow, type WithdrawRow, type WorkerRow } from "@/lib/db";
import { syncAccountStatuses } from "@/lib/prsocial";
import { getVmStats } from "@/lib/instabox";


type EarningsRow = {
  account_id: number;
  today: number;
  week: number;
  total: number;
  settled: number;
};

export async function GET(req: NextRequest) {
  const user = userFromRequest(req);
  if (!user) return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  const database = db();
  await syncAccountStatuses(database);
  const vmStats = await getVmStats(database);

  const isEmployee = user.role === "employee";
  const scope = isEmployee ? "WHERE employee_id = ?" : "";
  const scopeArgs = isEmployee ? [user.id] : [];
  const ownAccounts = "(SELECT id FROM accounts WHERE employee_id = ?)";

  const accounts = database
    .prepare(`SELECT * FROM accounts ${scope} ORDER BY id`)
    .all(...scopeArgs) as AccountRow[];
  const workers = isEmployee
    ? (database
        .prepare(
          `SELECT * FROM workers WHERE id IN (
             SELECT worker_id FROM accounts WHERE employee_id = ? AND worker_id IS NOT NULL
           ) ORDER BY name`
        )
        .all(user.id) as WorkerRow[])
    : (database.prepare("SELECT * FROM workers ORDER BY name").all() as WorkerRow[]);
  const slotRows = database
    .prepare("SELECT vm_slug, COUNT(*) AS c FROM accounts GROUP BY vm_slug")
    .all() as Array<{ vm_slug: string; c: number }>;
  const slotsBySlug = Object.fromEntries(slotRows.map((row) => [row.vm_slug, row.c]));
  const machines = (
    database.prepare("SELECT * FROM machines ORDER BY name").all() as MachineRow[]
  ).map((machine) => ({ ...machine, slots_used: slotsBySlug[machine.slug] || 0 }));
  const jobs = isEmployee
    ? (database
        .prepare(`SELECT * FROM jobs WHERE account_id IN ${ownAccounts} ORDER BY id DESC LIMIT 50`)
        .all(user.id) as JobRow[])
    : (database.prepare("SELECT * FROM jobs ORDER BY id DESC LIMIT 50").all() as JobRow[]);
  const assignments = isEmployee
    ? (database
        .prepare(`SELECT * FROM assignments WHERE account_id IN ${ownAccounts} ORDER BY id DESC LIMIT 100`)
        .all(user.id) as AssignmentRow[])
    : (database
        .prepare("SELECT * FROM assignments ORDER BY id DESC LIMIT 100")
        .all() as AssignmentRow[]);
  const events = isEmployee
    ? (database
        .prepare(
          `SELECT * FROM events
           WHERE account_id IN ${ownAccounts}
              OR worker_id IN (SELECT worker_id FROM accounts WHERE employee_id = ? AND worker_id IS NOT NULL)
           ORDER BY id DESC LIMIT 120`
        )
        .all(user.id, user.id) as EventRow[])
    : (database.prepare("SELECT * FROM events ORDER BY id DESC LIMIT 120").all() as EventRow[]);
  // Only settled/on_check assignments carry a confirmed reward; sum per account.
  const earnings = (
    isEmployee
      ? database.prepare(
          `SELECT account_id,
             COALESCE(SUM(CASE WHEN date(finished_at) = date('now') THEN reward ELSE 0 END), 0) AS today,
             COALESCE(SUM(CASE WHEN finished_at >= datetime('now', '-7 days') THEN reward ELSE 0 END), 0) AS week,
             COALESCE(SUM(reward), 0) AS total,
             COUNT(*) AS settled
           FROM assignments
           WHERE reward IS NOT NULL AND status IN ('settled', 'on_check')
             AND account_id IN ${ownAccounts}
           GROUP BY account_id`
        )
      : database.prepare(
          `SELECT account_id,
             COALESCE(SUM(CASE WHEN date(finished_at) = date('now') THEN reward ELSE 0 END), 0) AS today,
             COALESCE(SUM(CASE WHEN finished_at >= datetime('now', '-7 days') THEN reward ELSE 0 END), 0) AS week,
             COALESCE(SUM(reward), 0) AS total,
             COUNT(*) AS settled
           FROM assignments
           WHERE reward IS NOT NULL AND status IN ('settled', 'on_check')
           GROUP BY account_id`
        )
  ).all(...scopeArgs) as EarningsRow[];
  const meta = Object.fromEntries(
    (database.prepare("SELECT key, value FROM meta").all() as { key: string; value: string }[]).map(
      (row) => [row.key, row.value]
    )
  );
  const usersById = new Map(
    (database.prepare("SELECT id, username FROM users").all() as Array<{ id: number; username: string }>).map(
      (row) => [row.id, row.username]
    )
  );
  const publicUsers =
    user.role === "admin"
      ? (database
          .prepare(
            "SELECT id, username, role, payout_destination, disabled, created_at FROM users ORDER BY id"
          )
          .all() as Array<Omit<UserRow, "password_hash">>)
      : [];
  const withdrawals = (
    isEmployee
      ? database
          .prepare("SELECT * FROM withdraw_requests WHERE employee_id = ? ORDER BY id DESC LIMIT 50")
          .all(user.id)
      : database
          .prepare("SELECT * FROM withdraw_requests ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, id DESC LIMIT 100")
          .all()
  ) as WithdrawRow[];
  const payout = isEmployee ? employeePayout(database, user.id) : null;
  const activeOnboarding = database
    .prepare(
      "SELECT id, vm_slug, expires_at FROM onboarding_sessions WHERE status IN ('pending','active') AND expires_at > datetime('now') AND employee_id IS ? ORDER BY id DESC LIMIT 1"
    )
    .get(isEmployee ? user.id : null) as { id: number; vm_slug: string; expires_at: string } | undefined;
  const meRow = isEmployee
    ? (database.prepare("SELECT payout_destination FROM users WHERE id = ?").get(user.id) as
        | { payout_destination: string }
        | undefined)
    : undefined;

  return NextResponse.json({
    me: { id: user.id, username: user.username, role: user.role },
    accounts: accounts.map((account) => ({
      ...publicAccount(account),
      employee_name: account.employee_id ? (usersById.get(account.employee_id) ?? null) : null,
    })),
    workers,
    machines,
    jobs,
    assignments,
    events,
    earnings,
    meta,
    vm_stats: vmStats,
    users: publicUsers,
    withdrawals,
    payout,
    payout_destination: meRow?.payout_destination || "",
    onboarding: activeOnboarding
      ? { id: activeOnboarding.id, vm: activeOnboarding.vm_slug, expiresAt: activeOnboarding.expires_at }
      : null,
  });
}
