import Database from "better-sqlite3";
import path from "node:path";

export type AccountRow = {
  id: number;
  name: string;
  ig_username: string;
  api_token: string;
  worker_id: string | null;
  vm_slug: string;
  employee_id: number | null;
  opencli_context_id: string;
  profile_path: string;
  profile_dir: string;
  status: string;
  confirm_state: string;
  confirm_until: string | null;
  ps_status: string;
  ps_check_status: string;
  ps_limit_wait: number;
  ps_limit_reason: string;
  ps_limit_until: string | null;
  ps_warmup: number;
  ps_linked_at: string | null;
  ps_synced_at: string | null;
  new_guard_follows: number;
  new_guard_done: number;
  new_guard_until: string | null;
  onboarded: number;
  follow_ready_at: string | null;
  follow_auto_started: number;
  ps_confirmed_at: string | null;
  tasks_completed: number;
  last_task_at: string | null;
  cooldown_until: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
};

export type UserRow = {
  id: number;
  username: string;
  password_hash: string;
  role: string;
  payout_destination: string;
  disabled: number;
  created_at: string;
};

export type WithdrawRow = {
  id: number;
  employee_id: number;
  amount: number;
  destination: string;
  status: string;
  note: string | null;
  created_at: string;
  decided_at: string | null;
};

export type MachineRow = {
  slug: string;
  name: string;
  machine_id: string;
  api_key: string;
  profile_base: string;
  created_at: string;
};

export type WorkerRow = {
  id: string;
  name: string;
  status: string;
  account_name: string | null;
  ig_username: string | null;
  profile_path: string | null;
  last_seen_at: string | null;
  current_job_id: number | null;
  current_order_id: string | null;
  message: string | null;
  retry_after: number | null;
  cooldown_until: string | null;
  follow_cooldown_until: string | null;
  like_cooldown_until: string | null;
  created_at: string;
  updated_at: string;
};

export type JobRow = {
  id: number;
  account_id: number;
  worker_id: string | null;
  service_id: number;
  action: string;
  target_count: number;
  unlimited: number;
  status: string;
  done_count: number;
  attempt_count: number;
  created_at: string;
  updated_at: string;
};

export type AssignmentRow = {
  id: number;
  job_id: number;
  account_id: number;
  worker_id: string | null;
  order_id: string;
  url: string;
  action: string;
  reward: number | null;
  status: string;
  detail: string | null;
  pulled_at: string;
  finished_at: string | null;
};

export type EventRow = {
  id: number;
  account_id: number | null;
  worker_id: string | null;
  job_id: number | null;
  level: string;
  message: string;
  created_at: string;
};

const DB_PATH =
  process.env.DATABASE_PATH ||
  path.join(process.cwd(), "data", "prsocial.db");

let _db: Database.Database | null = null;

export function db(): Database.Database {
  if (_db) return _db;
  const fs = require("node:fs") as typeof import("node:fs");
  fs.mkdirSync(path.dirname(DB_PATH), { recursive: true });
  _db = new Database(DB_PATH);
  _db.pragma("journal_mode = WAL");
  _db.pragma("foreign_keys = ON");
  migrate(_db);
  return _db;
}

function migrate(database: Database.Database) {
  database.exec(`
    CREATE TABLE IF NOT EXISTS accounts (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT NOT NULL UNIQUE,
      ig_username TEXT NOT NULL,
      api_token TEXT NOT NULL DEFAULT '',
      worker_id TEXT,
      vm_slug TEXT NOT NULL DEFAULT '',
      employee_id INTEGER,
      opencli_context_id TEXT NOT NULL DEFAULT '',
      profile_path TEXT NOT NULL DEFAULT '',
      profile_dir TEXT NOT NULL DEFAULT 'Default',
      status TEXT NOT NULL DEFAULT 'active',
      confirm_state TEXT NOT NULL DEFAULT 'none',
      confirm_until TEXT,
      ps_status TEXT NOT NULL DEFAULT '',
      ps_check_status TEXT NOT NULL DEFAULT '',
      ps_limit_wait INTEGER NOT NULL DEFAULT 0,
      ps_limit_reason TEXT NOT NULL DEFAULT '',
      ps_limit_until TEXT,
      ps_warmup INTEGER NOT NULL DEFAULT 0,
      ps_linked_at TEXT,
      ps_synced_at TEXT,
      new_guard_follows INTEGER NOT NULL DEFAULT 0,
      new_guard_done INTEGER NOT NULL DEFAULT 1,
      new_guard_until TEXT,
      onboarded INTEGER NOT NULL DEFAULT 0,
      follow_ready_at TEXT,
      follow_auto_started INTEGER NOT NULL DEFAULT 0,
      ps_confirmed_at TEXT,
      tasks_completed INTEGER NOT NULL DEFAULT 0,
      last_task_at TEXT,
      cooldown_until TEXT,
      last_error TEXT,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS workers (
      id TEXT PRIMARY KEY,
      name TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'offline',
      account_name TEXT,
      ig_username TEXT,
      profile_path TEXT,
      last_seen_at TEXT,
      current_job_id INTEGER,
      current_order_id TEXT,
      message TEXT,
      retry_after INTEGER,
      cooldown_until TEXT,
      follow_cooldown_until TEXT,
      like_cooldown_until TEXT,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS jobs (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
      worker_id TEXT,
      service_id INTEGER NOT NULL DEFAULT 1,
      action TEXT NOT NULL DEFAULT 'follow',
      target_count INTEGER NOT NULL DEFAULT 1,
      unlimited INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL DEFAULT 'queued',
      done_count INTEGER NOT NULL DEFAULT 0,
      attempt_count INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS assignments (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
      account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
      worker_id TEXT,
      order_id TEXT NOT NULL,
      url TEXT NOT NULL,
      action TEXT NOT NULL,
      reward REAL,
      status TEXT NOT NULL DEFAULT 'pulled',
      detail TEXT,
      pulled_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      finished_at TEXT
    );

    CREATE TABLE IF NOT EXISTS events (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
      worker_id TEXT,
      job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
      level TEXT NOT NULL DEFAULT 'info',
      message TEXT NOT NULL,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS meta (
      key TEXT PRIMARY KEY,
      value TEXT,
      updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS users (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      username TEXT NOT NULL UNIQUE,
      password_hash TEXT NOT NULL,
      role TEXT NOT NULL DEFAULT 'employee',
      payout_destination TEXT NOT NULL DEFAULT '',
      disabled INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS sessions (
      token_hash TEXT PRIMARY KEY,
      user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      expires_at TEXT NOT NULL,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS withdraw_requests (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      employee_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      amount REAL NOT NULL,
      destination TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'pending',
      note TEXT,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      decided_at TEXT
    );

    CREATE TABLE IF NOT EXISTS onboarding_sessions (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      employee_id INTEGER,
      vm_slug TEXT NOT NULL,
      user_data_dir TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending',
      context_id TEXT NOT NULL DEFAULT '',
      known_contexts TEXT NOT NULL DEFAULT '[]',
      detected_username TEXT NOT NULL DEFAULT '',
      port INTEGER NOT NULL DEFAULT 6100,
      token_url TEXT NOT NULL DEFAULT '',
      vnc_password TEXT NOT NULL DEFAULT '',
      account_id INTEGER,
      expires_at TEXT NOT NULL,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS machines (
      slug TEXT PRIMARY KEY,
      name TEXT NOT NULL,
      machine_id TEXT NOT NULL DEFAULT '',
      api_key TEXT NOT NULL DEFAULT '',
      profile_base TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, id);
    CREATE INDEX IF NOT EXISTS idx_assignments_job ON assignments(job_id, id);
    CREATE INDEX IF NOT EXISTS idx_assignments_status ON assignments(status, id);
    CREATE INDEX IF NOT EXISTS idx_events_created ON events(id DESC);
  `);
  // Additive migrations for databases created before these columns existed.
  for (const column of [
    "retry_after INTEGER",
    "cooldown_until TEXT",
    "follow_cooldown_until TEXT",
    "like_cooldown_until TEXT",
  ]) {
    try {
      database.exec(`ALTER TABLE workers ADD COLUMN ${column}`);
    } catch {
      /* column already exists */
    }
  }
  for (const column of [
    "vm_slug TEXT NOT NULL DEFAULT ''",
    "employee_id INTEGER",
    "opencli_context_id TEXT NOT NULL DEFAULT ''",
  ]) {
    try {
      database.exec(`ALTER TABLE accounts ADD COLUMN ${column}`);
    } catch {
      /* column already exists */
    }
  }
  for (const column of [
    "confirm_until TEXT",
    "ps_status TEXT NOT NULL DEFAULT ''",
    "ps_check_status TEXT NOT NULL DEFAULT ''",
    "ps_limit_wait INTEGER NOT NULL DEFAULT 0",
    "ps_limit_reason TEXT NOT NULL DEFAULT ''",
    "ps_limit_until TEXT",
    "ps_warmup INTEGER NOT NULL DEFAULT 0",
    "ps_linked_at TEXT",
    "ps_synced_at TEXT",
    "new_guard_follows INTEGER NOT NULL DEFAULT 0",
    "new_guard_done INTEGER NOT NULL DEFAULT 1",
    "new_guard_until TEXT",
    "onboarded INTEGER NOT NULL DEFAULT 0",
    "follow_ready_at TEXT",
    "follow_auto_started INTEGER NOT NULL DEFAULT 0",
    "ps_confirmed_at TEXT",
  ]) {
    try {
      database.exec(`ALTER TABLE accounts ADD COLUMN ${column}`);
    } catch {
      /* column already exists */
    }
  }
  // Seed the VM registry from the deployment env, then bind legacy accounts
  // to it by their worker-id prefix (worker ids are <vm slug>-<account name>).
  const vmSlug = process.env.INSTABOX_VM_SLUG || "instabox-rozyy";
  try {
    database.exec("ALTER TABLE machines ADD COLUMN api_key TEXT NOT NULL DEFAULT ''");
  } catch {
    /* column already exists */
  }
  try {
    database.exec("ALTER TABLE onboarding_sessions ADD COLUMN known_contexts TEXT NOT NULL DEFAULT '[]'");
  } catch {
    /* table or column already exists */
  }
  try {
    database.exec("ALTER TABLE machines ADD COLUMN profile_base TEXT NOT NULL DEFAULT ''");
  } catch {
    /* column already exists */
  }
  database
    .prepare("INSERT OR IGNORE INTO machines (slug, name, machine_id) VALUES (?, ?, ?)")
    .run(vmSlug, process.env.INSTABOX_VM_NAME || "rozyy", process.env.INSTABOX_MACHINE_ID || "");
  database
    .prepare("UPDATE machines SET api_key = ? WHERE api_key = '' AND slug = ?")
    .run(process.env.INSTABOX_API_KEY || "", vmSlug);
  database
    .prepare("UPDATE machines SET profile_base = ? WHERE profile_base = '' AND slug = ?")
    .run(process.env.PROFILE_BASE_DIR || "/data/prsocial/profiles", vmSlug);
  database
    .prepare("UPDATE accounts SET vm_slug = ? WHERE vm_slug = '' AND worker_id LIKE ?")
    .run(vmSlug, `${vmSlug}-%`);
}

export function addEvent(input: {
  accountId?: number | null;
  workerId?: string | null;
  jobId?: number | null;
  level?: string;
  message: string;
}) {
  db()
    .prepare(
      `INSERT INTO events (account_id, worker_id, job_id, level, message)
       VALUES (@accountId, @workerId, @jobId, @level, @message)`
    )
    .run({
      accountId: input.accountId ?? null,
      workerId: input.workerId ?? null,
      jobId: input.jobId ?? null,
      level: input.level ?? "info",
      message: input.message,
    });
}

export const COMMISSION_RATE = 0.4;
export const WITHDRAW_MIN = 0.1;

function round4(value: number) {
  return Math.round(value * 10000) / 10000;
}

/** Settled-than-3-days commission balance for one employee (see withdraw rules). */
export function employeePayout(database: Database.Database, employeeId: number) {
  const gross = (
    database
      .prepare(
        `SELECT COALESCE(SUM(reward), 0) AS gross FROM assignments
         WHERE account_id IN (SELECT id FROM accounts WHERE employee_id = ?)
           AND status = 'settled' AND reward IS NOT NULL
           AND finished_at <= datetime('now', '-3 days')`
      )
      .get(employeeId) as { gross: number }
  ).gross;
  const sums = database
    .prepare(
      `SELECT status, COALESCE(SUM(amount), 0) AS total FROM withdraw_requests
       WHERE employee_id = ? GROUP BY status`
    )
    .all(employeeId) as Array<{ status: string; total: number }>;
  const byStatus = Object.fromEntries(sums.map((row) => [row.status, row.total]));
  const commission = round4(gross * COMMISSION_RATE);
  const reserved = round4((byStatus.pending || 0) + (byStatus.paid || 0));
  return {
    gross_settled_3d: round4(gross),
    commission: round4(commission),
    pending: round4(byStatus.pending || 0),
    paid: round4(byStatus.paid || 0),
    withdrawable: round4(Math.max(0, commission - reserved)),
  };
}

export function publicAccount(row: AccountRow) {
  const globalToken = Boolean(process.env.PRSOCIAL_API_TOKEN);
  return {
    ...row,
    api_token_set: Boolean(row.api_token || globalToken),
    api_token_hint: row.api_token ? `…${row.api_token.slice(-4)}` : globalToken ? "global" : "",
    api_token_source: row.api_token ? "account" : globalToken ? "global" : "none",
    api_token: undefined,
  };
}
