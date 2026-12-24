import { NextResponse } from "next/server";
import { requireAdmin } from "@/lib/auth";
import { db, publicAccount, type AccountRow, type AssignmentRow, type EventRow, type JobRow, type MachineRow, type WorkerRow } from "@/lib/db";
import { syncAccountStatuses } from "@/lib/prsocial";
import { getVmStats } from "@/lib/instabox";


type EarningsRow = {
  account_id: number;
  today: number;
  week: number;
  total: number;
  settled: number;
};

export async function GET() {
  const denied = await requireAdmin();
  if (denied) return denied;
  const database = db();
  await syncAccountStatuses(database);
  const vmStats = await getVmStats(database);
  const accounts = database.prepare("SELECT * FROM accounts ORDER BY id").all() as AccountRow[];
  const workers = database.prepare("SELECT * FROM workers ORDER BY name").all() as WorkerRow[];
  const machines = database.prepare("SELECT * FROM machines ORDER BY name").all() as MachineRow[];
  const jobs = database.prepare("SELECT * FROM jobs ORDER BY id DESC LIMIT 50").all() as JobRow[];
  const assignments = database
    .prepare("SELECT * FROM assignments ORDER BY id DESC LIMIT 100")
    .all() as AssignmentRow[];
  const events = database.prepare("SELECT * FROM events ORDER BY id DESC LIMIT 120").all() as EventRow[];
  // Only settled/on_check assignments carry a confirmed reward; sum per account.
  const earnings = database
    .prepare(
      `SELECT account_id,
         COALESCE(SUM(CASE WHEN date(finished_at) = date('now') THEN reward ELSE 0 END), 0) AS today,
         COALESCE(SUM(CASE WHEN finished_at >= datetime('now', '-7 days') THEN reward ELSE 0 END), 0) AS week,
         COALESCE(SUM(reward), 0) AS total,
         COUNT(*) AS settled
       FROM assignments
       WHERE reward IS NOT NULL AND status IN ('settled', 'on_check')
       GROUP BY account_id`
    )
    .all() as EarningsRow[];
  const meta = Object.fromEntries(
    (database.prepare("SELECT key, value FROM meta").all() as { key: string; value: string }[]).map(
      (row) => [row.key, row.value]
    )
  );
  return NextResponse.json({
    accounts: accounts.map(publicAccount),
    workers,
    machines,
    jobs,
    assignments,
    events,
    earnings,
    meta,
    vm_stats: vmStats,
  });
}
