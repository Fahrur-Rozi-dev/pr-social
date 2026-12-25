"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

type Account = {
  id: number;
  name: string;
  ig_username: string;
  api_token_set?: boolean;
  api_token_hint?: string;
  worker_id: string | null;
  vm_slug: string;
  employee_id: number | null;
  employee_name?: string | null;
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
  tasks_completed: number;
  last_task_at: string | null;
  last_error: string | null;
};

type Machine = {
  slug: string;
  name: string;
  machine_id: string;
  slots_used?: number;
};

type Me = { id: number; username: string; role: string };

type Payout = {
  gross_settled_3d: number;
  commission: number;
  pending: number;
  paid: number;
  withdrawable: number;
};

type Withdraw = {
  id: number;
  employee_id: number;
  employee_name?: string | null;
  amount: number;
  destination: string;
  status: string;
  note: string | null;
  created_at: string;
  decided_at: string | null;
};

type PublicUser = {
  id: number;
  username: string;
  role: string;
  payout_destination: string;
  disabled: number;
  created_at: string;
};

type Worker = {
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
};

type Job = {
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
};

type Assignment = {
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

type EventRow = {
  id: number;
  level: string;
  message: string;
  created_at: string;
};

type Earnings = {
  account_id: number;
  today: number;
  week: number;
  total: number;
  settled: number;
};

type VmStats = {
  state: string;
  cpuPct: number | null;
  cpuCount: number | null;
  memUsed: number | null;
  memTotal: number | null;
  diskTotal: number | null;
  diskGiB: number | null;
  diskFreeGiB: number | null;
  netIn: number | null;
  netOut: number | null;
  runStartedAt: string | null;
  sampledAt: string | null;
};

type State = {
  me: Me | null;
  accounts: Account[];
  workers: Worker[];
  machines: Machine[];
  jobs: Job[];
  assignments: Assignment[];
  events: EventRow[];
  earnings: Earnings[];
  meta: Record<string, string>;
  vm_stats: Record<string, VmStats>;
  users: PublicUser[];
  withdrawals: Withdraw[];
  payout: Payout | null;
  payout_destination: string;
  onboarding: { id: number; vm: string; expiresAt: string } | null;
};

const emptyState: State = {
  me: null,
  accounts: [],
  workers: [],
  machines: [],
  jobs: [],
  assignments: [],
  events: [],
  earnings: [],
  meta: {},
  vm_stats: {},
  users: [],
  withdrawals: [],
  payout: null,
  payout_destination: "",
  onboarding: null,
};

const TONES: Record<string, string> = {
  online: "bg-emerald-400/10 text-emerald-300 ring-emerald-400/30",
  running: "bg-sky-400/10 text-sky-300 ring-sky-400/30",
  waiting: "bg-amber-400/10 text-amber-300 ring-amber-400/30",
  queued: "bg-indigo-400/10 text-indigo-300 ring-indigo-400/30",
  paused: "bg-amber-400/10 text-amber-300 ring-amber-400/30",
  done: "bg-emerald-400/10 text-emerald-300 ring-emerald-400/30",
  settled: "bg-emerald-400/10 text-emerald-300 ring-emerald-400/30",
  on_check: "bg-sky-400/10 text-sky-300 ring-sky-400/30",
  failed: "bg-rose-400/10 text-rose-300 ring-rose-400/30",
  ignored: "bg-zinc-400/10 text-zinc-300 ring-zinc-400/20",
  cancelled: "bg-zinc-400/10 text-zinc-400 ring-zinc-400/20",
  offline: "bg-zinc-400/10 text-zinc-400 ring-zinc-400/20",
  suspended: "bg-amber-400/10 text-amber-300 ring-amber-400/30",
  active: "bg-emerald-400/10 text-emerald-300 ring-emerald-400/30",
  none: "bg-zinc-400/10 text-zinc-400 ring-zinc-400/20",
};

function toneFor(label: string) {
  return TONES[label.toLowerCase()] || "bg-white/5 text-zinc-300 ring-white/15";
}

function Pill({ label, tone, title }: { label: string; tone?: string; title?: string }) {
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-medium ring-1 ring-inset ${toneFor(
        tone || label
      )}`}
    >
      <span className="h-1.5 w-1.5 rounded-full bg-current" />
      {label}
    </span>
  );
}

function confirmLabel(state: string) {
  const labels: Record<string, string> = {
    confirmed: "confirmed",
    none: "not confirmed",
    pending: "pending",
    to_confirm: "to confirm",
    rejected: "rejected",
  };
  return labels[state] || state;
}

function confirmTone(state: string) {
  if (state === "confirmed") return "online";
  if (state === "none" || state === "rejected") return "failed";
  if (state === "unknown") return "none";
  return "waiting";
}

function usd(value: number) {
  return "$" + (Math.abs(value) >= 1 ? value.toFixed(2) : value.toFixed(4));
}

const USD_IDR = 18000;

function idr(value: number) {
  const v = value * USD_IDR;
  if (!v) return "Rp0";
  if (Math.abs(v) >= 1000) return "Rp" + Math.round(v).toLocaleString("id-ID");
  return "Rp" + v.toFixed(2).replace(".", ",");
}

function linkedAgeLabel(iso: string | null, now: number) {
  if (!iso || !now) return "";
  const days = Math.max(0, Math.floor((now - Date.parse(iso)) / 86400000));
  if (days === 0) return "today";
  if (days === 1) return "1d";
  if (days < 30) return `${days}d`;
  if (days < 365) return `${Math.floor(days / 30)}mo`;
  return `${Math.floor(days / 365)}y`;
}

function fmtDuration(total: number) {
  if (total < 60) return `${total}s`;
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  if (minutes < 60) return `${minutes}m ${seconds.toString().padStart(2, "0")}s`;
  const hours = Math.floor(minutes / 60);
  return `${hours}h ${(minutes % 60).toString().padStart(2, "0")}m`;
}

function profileName(path: string) {
  return path.split("/").filter(Boolean).pop() || "";
}

function fmtGb(bytes: number | null) {
  return bytes == null ? "-" : `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

function fmtRate(bytes: number | null) {
  if (bytes == null) return "-";
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB/s`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB/s`;
  return `${bytes} B/s`;
}

function Gauge({ label, pct, detail }: { label: string; pct: number | null; detail: string }) {
  const value = Math.max(0, Math.min(100, pct ?? 0));
  const tone =
    value >= 85
      ? "from-rose-400 to-red-400"
      : value >= 60
        ? "from-amber-400 to-orange-400"
        : "from-emerald-400 to-cyan-400";
  return (
    <div>
      <div className="flex items-baseline justify-between text-[11px]">
        <span className="text-zinc-400">{label}</span>
        <span className="font-mono text-zinc-200">{pct == null ? "-" : `${value.toFixed(1)}%`}</span>
      </div>
      <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-white/10">
        <div className={`h-full rounded-full bg-gradient-to-r ${tone}`} style={{ width: `${value}%` }} />
      </div>
      <p className="mt-1 text-[10px] text-zinc-500">{detail}</p>
    </div>
  );
}

function StatCard({
  label,
  value,
  sub,
  accent,
}: {
  label: string;
  value: string;
  sub?: string;
  accent: "emerald" | "indigo" | "sky" | "amber";
}) {
  const glow: Record<string, string> = {
    emerald: "from-emerald-400/25 to-teal-400/0",
    indigo: "from-indigo-400/25 to-violet-400/0",
    sky: "from-sky-400/25 to-cyan-400/0",
    amber: "from-amber-400/25 to-orange-400/0",
  };
  return (
    <div className="glass relative overflow-hidden rounded-2xl p-4">
      <div
        className={`pointer-events-none absolute -right-10 -top-12 h-32 w-32 rounded-full bg-gradient-to-br blur-2xl ${glow[accent]}`}
      />
      <p className="relative text-[11px] font-medium uppercase tracking-[0.14em] text-zinc-400">{label}</p>
      <p className="relative mt-2 text-2xl font-semibold tracking-tight text-zinc-50">{value}</p>
      {sub ? <p className="relative mt-1 truncate text-xs text-zinc-400">{sub}</p> : null}
    </div>
  );
}

function MiniStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-white/[0.06] bg-white/[0.03] px-3 py-2">
      <p className="text-[10px] uppercase tracking-wider text-zinc-500">{label}</p>
      <p className="mt-0.5 font-mono text-sm font-medium text-zinc-100">{value}</p>
    </div>
  );
}

function SectionTitle({ children, hint }: { children: string; hint?: string }) {
  return (
    <div className="mb-3 flex items-baseline justify-between gap-3">
      <h2 className="text-[11px] font-semibold uppercase tracking-[0.18em] text-zinc-400">{children}</h2>
      {hint ? <span className="text-[11px] text-zinc-500">{hint}</span> : null}
    </div>
  );
}

function Countdown({ worker, now }: { worker: Worker; now: number }) {
  if (!now) return null;
  const entries = [
    { label: "follow", until: worker.follow_cooldown_until },
    { label: "like", until: worker.like_cooldown_until },
  ]
    .map((entry) => ({
      label: entry.label,
      left: entry.until ? Math.max(0, Math.ceil((Date.parse(entry.until) - now) / 1000)) : 0,
    }))
    .filter((entry) => entry.left > 0);
  if (!entries.length) return null;
  return (
    <div className="mt-2 flex flex-wrap gap-1.5">
      {entries.map((entry) => (
        <span
          key={entry.label}
          className="inline-flex items-center gap-1.5 rounded-lg border border-amber-400/20 bg-amber-400/10 px-2 py-1 text-[11px] text-amber-200"
        >
          <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-amber-300" />
          {entry.label} <span className="font-mono font-medium">{fmtDuration(entry.left)}</span>
        </span>
      ))}
    </div>
  );
}

function LimitCountdown({ account, now }: { account: Account; now: number }) {
  const until = account.ps_limit_until ? Date.parse(account.ps_limit_until) : 0;
  const left = until && now ? Math.max(0, Math.ceil((until - now) / 1000)) : account.ps_limit_wait || 0;
  if (left <= 0) return null;
  return <Pill label={`limit ${fmtDuration(left)}`} tone="waiting" title={account.ps_limit_reason || undefined} />;
}

function GuardPill({ account, now }: { account: Account; now: number }) {
  if (account.new_guard_done === 0) {
    return (
      <Pill
        label={`guard ${account.new_guard_follows}/5`}
        tone="waiting"
        title="Akun baru: maks 5 follow di task unlimited, lalu jeda 12 jam"
      />
    );
  }
  if (!account.new_guard_until || !now) return null;
  const left = Math.max(0, Math.ceil((Date.parse(account.new_guard_until) - now) / 1000));
  if (left <= 0) return null;
  return <Pill label={`rest ${fmtDuration(left)}`} tone="waiting" title="Jeda 12 jam akun baru" />;
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    ...init,
  });
  const data = (await res.json().catch(() => ({}))) as Record<string, unknown>;
  if (!res.ok) throw new Error(String(data.error || `HTTP ${res.status}`));
  return data as T;
}

const inputCls = "glass-input mt-1.5 w-full rounded-xl px-3 py-2 text-sm text-zinc-100 transition";
const labelCls = "text-[11px] font-medium uppercase tracking-wider text-zinc-400";
const primaryBtn =
  "inline-flex items-center justify-center rounded-xl bg-gradient-to-r from-indigo-500 to-violet-500 px-4 py-2 text-sm font-semibold text-white shadow-lg shadow-indigo-500/25 transition hover:brightness-110 disabled:opacity-50";
const ghostBtn =
  "inline-flex items-center justify-center rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs font-medium text-zinc-200 transition hover:bg-white/10 disabled:opacity-50";

export default function Home() {
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [password, setPassword] = useState("");
  const [loginUsername, setLoginUsername] = useState("");
  const [payoutDestination, setPayoutDestination] = useState("");
  const [withdrawAmount, setWithdrawAmount] = useState("");
  const [newEmployee, setNewEmployee] = useState({ username: "", password: "" });
  const [onboardingOpen, setOnboardingOpen] = useState(false);
  const [obVm, setObVm] = useState("");
  const [obSession, setObSession] = useState<{
    id: number;
    vm: string;
    novncUrl: string;
    vncPassword: string;
    expiresAt: string;
  } | null>(null);
  const [obDetected, setObDetected] = useState<{ username: string; contextId: string; suspended: boolean } | null>(null);
  const [obCopied, setObCopied] = useState(false);
  const [loginError, setLoginError] = useState("");
  const [state, setState] = useState<State>(emptyState);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [now, setNow] = useState(0);
  const [accountForm, setAccountForm] = useState({
    name: "",
    vm: "",
    ig_username: "",
    chrome_profile: "",
    opencli_context_id: "",
    api_token: "",
    profile_dir: "Default",
    status: "active",
  });
  const [accountModalOpen, setAccountModalOpen] = useState(false);
  const [editingAccountId, setEditingAccountId] = useState<number | null>(null);
  const [jobForm, setJobForm] = useState({
    account_id: "",
    service_id: "1",
    count: "1",
    unlimited: false,
  });
  const stateRef = useRef(state);
  stateRef.current = state;

  const loadState = useCallback(async () => {
    try {
      const data = await api<State>("/api/admin/state");
      setState({
        ...data,
        earnings: data.earnings ?? [],
        meta: data.meta ?? {},
        machines: data.machines ?? [],
        vm_stats: data.vm_stats ?? {},
        users: data.users ?? [],
        withdrawals: data.withdrawals ?? [],
        payout: data.payout ?? null,
        payout_destination: data.payout_destination ?? "",
        me: data.me ?? null,
        onboarding: data.onboarding ?? null,
      });
      setAuthed(true);
    } catch {
      setAuthed(false);
    }
  }, []);

  useEffect(() => {
    void loadState();
    const timer = window.setInterval(async () => {
      if (stateRef.current.accounts.length || stateRef.current.jobs.length) await loadState();
      else {
        try {
          await loadState();
        } catch {
          /* stay on login */
        }
      }
    }, 5000);
    return () => window.clearInterval(timer);
  }, [loadState]);

  useEffect(() => {
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (state.payout_destination) setPayoutDestination(state.payout_destination);
  }, [state.payout_destination]);

  useEffect(() => {
    if (!accountModalOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setAccountModalOpen(false);
        setEditingAccountId(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [accountModalOpen]);

  const accountById = useMemo(() => {
    const map = new Map<number, Account>();
    for (const account of state.accounts) map.set(account.id, account);
    return map;
  }, [state.accounts]);

  const earningsById = useMemo(() => {
    const map = new Map<number, Earnings>();
    for (const entry of state.earnings) map.set(entry.account_id, entry);
    return map;
  }, [state.earnings]);

  const machinesBySlug = useMemo(() => {
    const map = new Map<string, Machine>();
    for (const machine of state.machines) map.set(machine.slug, machine);
    return map;
  }, [state.machines]);

  const jobRows = useMemo(() => {
    const rank = (status: string) => {
      if (status === "running") return 0;
      if (status === "waiting cooldown" || status === "waiting follow task") return 1;
      if (status === "queued") return 2;
      if (status === "paused") return 3;
      if (status === "done") return 4;
      if (status === "failed") return 5;
      return 6;
    };
    return state.jobs
      .map((j) => {
        const activeJob = ["running", "queued", "waiting"].includes(j.status);
        const worker = state.workers.find((w) => w.id === j.worker_id);
        const actionUntil =
          j.action === "follow" ? worker?.follow_cooldown_until : worker?.like_cooldown_until;
        const coolingLeft =
          activeJob && now && actionUntil
            ? Math.max(0, Math.ceil((Date.parse(actionUntil) - now) / 1000))
            : 0;
        const followReady = now
          ? !worker?.follow_cooldown_until || Date.parse(worker.follow_cooldown_until) <= now
          : false;
        const waitingFollow =
          activeJob &&
          now > 0 &&
          j.action === "like" &&
          ["running", "waiting"].includes(j.status) &&
          followReady &&
          state.jobs.some(
            (other) =>
              other.worker_id === j.worker_id &&
              other.action === "follow" &&
              ["running", "queued", "waiting"].includes(other.status)
          );
        const displayStatus =
          coolingLeft > 0 ? "waiting cooldown" : waitingFollow ? "waiting follow task" : j.status;
        const pct = j.unlimited
          ? 100
          : Math.min(100, Math.round((j.done_count / Math.max(1, j.target_count)) * 100));
        return { j, pct, displayStatus, coolingLeft, waitingFollow };
      })
      .sort((a, b) => rank(a.displayStatus) - rank(b.displayStatus) || b.j.id - a.j.id);
  }, [state.jobs, state.workers, now]);

  const totals = useMemo(
    () =>
      state.earnings.reduce(
        (acc, entry) => ({
          today: acc.today + entry.today,
          week: acc.week + entry.week,
          total: acc.total + entry.total,
          settled: acc.settled + entry.settled,
        }),
        { today: 0, week: 0, total: 0, settled: 0 }
      ),
    [state.earnings]
  );

  const onlineWorkers = state.workers.filter((worker) =>
    ["online", "running", "waiting"].includes(worker.status)
  ).length;
  const vmStateOf = (slug: string) =>
    state.meta[`vm_state:${slug}`] || state.vm_stats[slug]?.state || "unknown";
  const runningVms = state.machines.filter((m) => ["running", "resuming"].includes(vmStateOf(m.slug))).length;
  const nearestWake = now
    ? state.machines.reduce((min, m) => {
        const at = state.meta[`vm_wake_at:${m.slug}`];
        if (!at) return min;
        return Math.min(min, Math.max(0, Math.ceil((Date.parse(at) - now) / 1000)));
      }, Number.POSITIVE_INFINITY)
    : Number.POSITIVE_INFINITY;

  async function login(e: React.FormEvent) {
    e.preventDefault();
    setLoginError("");
    try {
      await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ username: loginUsername.trim() || undefined, password }),
      });
      setPassword("");
      setAuthed(true);
      await loadState();
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : "Login gagal");
    }
  }

  async function logout() {
    try {
      await api("/api/auth/logout", { method: "POST" });
    } finally {
      setAuthed(false);
      setState(emptyState);
    }
  }

  function openAccountModal(account?: Account) {
    if (account) {
      setEditingAccountId(account.id);
      setAccountForm({
        name: account.name,
        vm: account.vm_slug || state.machines[0]?.slug || "",
        ig_username: account.ig_username,
        chrome_profile: profileName(account.profile_path),
        opencli_context_id: account.opencli_context_id || "",
        api_token: "",
        profile_dir: account.profile_dir,
        status: account.status,
      });
    } else {
      setEditingAccountId(null);
      setAccountForm({
        name: "",
        vm: state.machines[0]?.slug || "",
        ig_username: "",
        chrome_profile: "",
        opencli_context_id: "",
        api_token: "",
        profile_dir: "Default",
        status: "active",
      });
    }
    setNotice("");
    setAccountModalOpen(true);
  }

  function closeAccountModal() {
    setAccountModalOpen(false);
    setEditingAccountId(null);
  }

  async function createAccount(e: React.FormEvent) {
    e.preventDefault();
    const wasEditing = editingAccountId !== null;
    setBusy(true);
    setNotice("");
    try {
      await api("/api/admin/accounts", { method: "POST", body: JSON.stringify(accountForm) });
      setAccountForm({
        name: "",
        vm: state.machines[0]?.slug || "",
        ig_username: "",
        chrome_profile: "",
        opencli_context_id: "",
        api_token: "",
        profile_dir: "Default",
        status: "active",
      });
      closeAccountModal();
      setNotice(wasEditing ? "Akun diperbarui." : "Akun tersimpan.");
      await loadState();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal menyimpan akun");
    } finally {
      setBusy(false);
    }
  }

  async function createJob(e: React.FormEvent) {
    e.preventDefault();
    if (!jobForm.account_id) {
      setNotice("Pilih akun dulu.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      await api("/api/admin/jobs", {
        method: "POST",
        body: JSON.stringify({
          account_id: Number(jobForm.account_id),
          service_id: Number(jobForm.service_id),
          action: Number(jobForm.service_id) === 2 ? "like" : "follow",
          count: Number(jobForm.count || 1),
          unlimited: jobForm.unlimited,
        }),
      });
      setNotice("Job dibuat. Worker akan mengambilnya begitu online.");
      await loadState();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal membuat job");
    } finally {
      setBusy(false);
    }
  }

  async function patchJob(id: number, action: "cancel" | "pause" | "resume") {
    setBusy(true);
    try {
      await api("/api/admin/jobs", { method: "PATCH", body: JSON.stringify({ id, action }) });
      await loadState();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal mengubah job");
    } finally {
      setBusy(false);
    }
  }

  async function vmPower(machine: string, action: "on" | "off") {
    setBusy(true);
    setNotice("");
    try {
      const res = await api<{ ok: boolean; state?: string; changed?: boolean }>("/api/admin/vm", {
        method: "POST",
        body: JSON.stringify({ action, machine }),
      });
      setNotice(
        res.changed === false
          ? `VM ${action}: tidak ada perubahan (state ${res.state})`
          : `VM ${action} dikirim (state ${res.state})`
      );
      await loadState();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal mengubah VM");
    } finally {
      setBusy(false);
    }
  }

  async function requestWithdraw() {
    setBusy(true);
    setNotice("");
    try {
      const amountIdr = withdrawAmount.trim() ? Number(withdrawAmount) : undefined;
      const amount = amountIdr == null ? undefined : amountIdr / USD_IDR;
      await api("/api/employee/withdraw", {
        method: "POST",
        body: JSON.stringify({ amount, destination: payoutDestination.trim() }),
      });
      setWithdrawAmount("");
      setNotice("Request withdraw terkirim. Menunggu diproses admin.");
      await loadState();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal withdraw");
    } finally {
      setBusy(false);
    }
  }

  async function saveDestination() {
    setBusy(true);
    try {
      await api("/api/employee/withdraw", {
        method: "PATCH",
        body: JSON.stringify({ destination: payoutDestination }),
      });
      setNotice("Tujuan pembayaran disimpan.");
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal menyimpan tujuan");
    } finally {
      setBusy(false);
    }
  }

  async function decideWithdraw(id: number, action: "paid" | "reject") {
    const note = window.prompt(action === "paid" ? "Catatan / referensi transfer (opsional):" : "Alasan ditolak (opsional):");
    if (note === null) return;
    setBusy(true);
    try {
      await api("/api/admin/withdrawals", {
        method: "POST",
        body: JSON.stringify({ id, action, note: note || undefined }),
      });
      setNotice(action === "paid" ? `Withdraw #${id} ditandai lunas.` : `Withdraw #${id} ditolak.`);
      await loadState();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal memproses withdraw");
    } finally {
      setBusy(false);
    }
  }

  async function createEmployee(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setNotice("");
    try {
      await api("/api/admin/users", { method: "POST", body: JSON.stringify(newEmployee) });
      setNewEmployee({ username: "", password: "" });
      setNotice("Karyawan dibuat.");
      await loadState();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal membuat karyawan");
    } finally {
      setBusy(false);
    }
  }

  async function toggleUser(id: number, disabled: boolean) {
    setBusy(true);
    try {
      await api("/api/admin/users", {
        method: "PATCH",
        body: JSON.stringify({ id, action: disabled ? "enable" : "disable" }),
      });
      await loadState();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal mengubah user");
    } finally {
      setBusy(false);
    }
  }

  async function openOnboarding() {
    setObDetected(null);
    setObCopied(false);
    setObSession(null);
    setObVm(
      state.machines.find((m) => {
        const free = state.vm_stats[m.slug]?.diskFreeGiB;
        return free == null || free >= 1;
      })?.slug || state.machines[0]?.slug || ""
    );
    setNotice("");
    setOnboardingOpen(true);
    try {
      const res = await api<{
        session: { id: number; vm: string; novncUrl: string; vncPassword: string; expiresAt: string } | null;
      }>("/api/employee/onboarding", { method: "POST", body: JSON.stringify({ action: "current" }) });
      if (res.session) {
        setObSession({
          id: res.session.id,
          vm: res.session.vm,
          novncUrl: res.session.novncUrl,
          vncPassword: res.session.vncPassword,
          expiresAt: res.session.expiresAt,
        });
        setObVm(res.session.vm);
      }
    } catch {
      /* wizard step 1 still usable */
    }
  }

  async function startOnboarding() {
    setBusy(true);
    setNotice("");
    try {
      const res = await api<{ sessionId: number; vm?: string; novncUrl: string; vncPassword: string; expiresAt: string }>(
        "/api/employee/onboarding",
        { method: "POST", body: JSON.stringify({ action: "start", vm: obVm }) }
      );
      setObSession({ id: res.sessionId, vm: res.vm || obVm, novncUrl: res.novncUrl, vncPassword: res.vncPassword, expiresAt: res.expiresAt });
      setObDetected(null);
      setObCopied(false);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal memulai sesi");
    } finally {
      setBusy(false);
    }
  }

  async function copyVncPassword() {
    if (!obSession) return;
    try {
      await navigator.clipboard.writeText(obSession.vncPassword);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = obSession.vncPassword;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    setObCopied(true);
  }

  async function checkOnboarding() {
    if (!obSession) return;
    setBusy(true);
    setNotice("");
    try {
      const res = await api<{ detectedUsername: string; contextId: string; suspended: boolean }>(
        "/api/employee/onboarding",
        { method: "POST", body: JSON.stringify({ action: "check", sessionId: obSession.id }) }
      );
      if (res.detectedUsername) {
        setObDetected({ username: res.detectedUsername, contextId: res.contextId, suspended: res.suspended });
      } else {
        setObDetected(null);
        setNotice("Belum terdeteksi login. Selesaikan login di desktop VM, lalu cek lagi.");
      }
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Deteksi gagal");
    } finally {
      setBusy(false);
    }
  }

  async function confirmOnboarding() {
    if (!obSession) return;
    setBusy(true);
    setNotice("");
    try {
      const res = await api<{ account: { ig_username: string }; warning?: string | null }>(
        "/api/employee/onboarding",
        { method: "POST", body: JSON.stringify({ action: "confirm", sessionId: obSession.id }) }
      );
      setOnboardingOpen(false);
      setObSession(null);
      setObDetected(null);
      setNotice(
        `Akun @${res.account.ig_username} terdaftar.${res.warning ? ` ${res.warning}` : ""} Like konfirmasi berjalan otomatis; follow dimulai setelah akun terkonfirmasi + 1 hari.`
      );
      await loadState();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Konfirmasi gagal");
    } finally {
      setBusy(false);
    }
  }

  async function cancelOnboarding() {
    if (obSession) {
      await api("/api/employee/onboarding", {
        method: "POST",
        body: JSON.stringify({ action: "cancel", sessionId: obSession.id }),
      }).catch(() => undefined);
    }
    setOnboardingOpen(false);
    setObSession(null);
    setObDetected(null);
    setObCopied(false);
    await loadState();
  }

  async function runVerify(account: Account) {
    setBusy(true);
    setNotice("");
    try {
      await api("/api/admin/jobs", {
        method: "POST",
        body: JSON.stringify({
          account_id: account.id,
          service_id: 2,
          action: "like",
          count: 1,
          unlimited: false,
        }),
      });
      setNotice(`Job like 1x dibuat untuk @${account.ig_username}.`);
      await loadState();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal membuat job verifikasi");
    } finally {
      setBusy(false);
    }
  }

  async function deleteAccount(id: number, name: string) {
    if (!window.confirm(`Hapus akun ${name}? Job dan assignment terkait ikut terhapus.`)) return;
    setBusy(true);
    try {
      await api(`/api/admin/accounts?id=${id}`, { method: "DELETE" });
      await loadState();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Gagal menghapus akun");
    } finally {
      setBusy(false);
    }
  }

  if (authed === null) {
    return (
      <main className="grid min-h-screen place-items-center px-4">
        <div className="glass rounded-2xl px-6 py-4 text-sm text-zinc-400">Memuat dashboard…</div>
      </main>
    );
  }

  if (!authed) {
    return (
      <main className="grid min-h-screen place-items-center px-4">
        <form onSubmit={login} className="glass w-full max-w-md rounded-3xl p-6 sm:p-8">
          <div className="flex items-center gap-3">
            <div className="grid h-11 w-11 place-items-center rounded-2xl bg-gradient-to-br from-indigo-500 to-cyan-400 text-lg font-bold text-white shadow-lg shadow-indigo-500/30">
              P
            </div>
            <div>
              <h1 className="text-lg font-semibold tracking-tight text-zinc-50">
                PR.Social <span className="brand-gradient">Runner</span>
              </h1>
              <p className="text-xs text-zinc-400">Control plane untuk worker Instabox</p>
            </div>
          </div>
          <label className={`${labelCls} mt-6 block`}>Username</label>
          <input
            type="text"
            value={loginUsername}
            onChange={(e) => setLoginUsername(e.target.value)}
            className={inputCls}
            placeholder="Karyawan: username dari admin · Admin: kosongkan"
            autoComplete="username"
          />
          <label className={`${labelCls} mt-4 block`}>Password</label>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className={inputCls}
            placeholder="Password"
            autoFocus
          />
          {loginError ? <p className="mt-3 text-sm text-rose-300">{loginError}</p> : null}
          <button className={`${primaryBtn} mt-4 w-full`}>Masuk</button>
        </form>
      </main>
    );
  }

  return (
    <main className="mx-auto w-full max-w-[1400px] overflow-x-clip px-4 pb-16 pt-4 sm:px-6">
      <header className="glass z-20 flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-[#070a12]/75 px-3 py-3 sm:sticky sm:top-3 sm:px-4">
        <div className="flex items-center gap-3">
          <div className="grid h-9 w-9 place-items-center rounded-xl bg-gradient-to-br from-indigo-500 to-cyan-400 text-sm font-bold text-white shadow-lg shadow-indigo-500/30">
            P
          </div>
          <div>
            <p className="text-sm font-semibold tracking-tight text-zinc-50">
              PR.Social <span className="brand-gradient">Runner</span>
            </p>
            <p className="hidden text-[11px] text-zinc-500 sm:block">Instabox · operations cockpit</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button onClick={() => void openOnboarding()} className="inline-flex items-center justify-center rounded-xl bg-gradient-to-r from-indigo-500 to-violet-500 px-3 py-1.5 text-xs font-semibold text-white shadow-lg shadow-indigo-500/25 transition hover:brightness-110">
            + Tambah akun
          </button>
          {state.me ? (
            <Pill label={`${state.me.username} · ${state.me.role}`} tone={state.me.role === "admin" ? "queued" : "online"} />
          ) : null}
          <Pill label={`VM ${runningVms}/${state.machines.length} on`} tone={runningVms ? "online" : "waiting"} />
          <Pill label={`${onlineWorkers} worker online`} tone={onlineWorkers ? "online" : "offline"} />
          <button onClick={() => void loadState()} className={ghostBtn}>
            Refresh
          </button>
          <button onClick={() => void logout()} className={ghostBtn}>
            Logout
          </button>
        </div>
      </header>

      {notice ? (
        <p className="mt-4 rounded-xl border border-amber-400/20 bg-amber-400/10 px-3 py-2 text-sm text-amber-200">
          {notice}
        </p>
      ) : null}

      {state.onboarding && !onboardingOpen ? (
        <div className="glass mt-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border-amber-400/25 px-4 py-3">
          <p className="flex min-w-0 items-center gap-2 text-sm text-amber-100">
            <span className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-amber-300" />
            <span className="truncate">
              Sesi onboarding aktif di <span className="font-semibold">{state.onboarding.vm}</span> — berakhir{" "}
              <span className="font-mono text-xs">{state.onboarding.expiresAt}</span>
            </span>
          </p>
          <button onClick={() => void openOnboarding()} className={primaryBtn}>
            Lanjutkan sesi
          </button>
        </div>
      ) : null}

      <section className="mt-5 grid grid-cols-1 gap-3 sm:grid-cols-2 sm:gap-4 xl:grid-cols-4">
        <StatCard
          label="Earnings today"
          value={state.me?.role === "employee" ? idr(totals.today) : usd(totals.today)}
          sub={`${state.me?.role === "employee" ? idr(totals.week) : usd(totals.week)} · 7 hari terakhir`}
          accent="emerald"
        />
        <StatCard
          label="All-time earnings"
          value={state.me?.role === "employee" ? idr(totals.total) : usd(totals.total)}
          sub={`${totals.settled} task settled`}
          accent="indigo"
        />
        <StatCard
          label="Workers online"
          value={`${onlineWorkers}/${state.workers.length}`}
          sub="heartbeat Instabox"
          accent="sky"
        />
        <StatCard
          label="VM status"
          value={`${runningVms}/${state.machines.length} running`}
          sub={
            Number.isFinite(nearestWake)
              ? `wake terdekat ${fmtDuration(nearestWake)}`
              : `${state.machines.length} VM terdaftar`
          }
          accent="amber"
        />
      </section>

      {state.me?.role === "employee" && state.payout ? (
        <section className="glass mt-6 rounded-2xl p-5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-zinc-100">Komisi saya</h2>

            </div>
            <div className="text-right">
              <p className="text-[11px] uppercase tracking-wider text-zinc-500">Bisa ditarik</p>
              <p className="font-mono text-2xl font-semibold text-emerald-300">{idr(state.payout.withdrawable)}</p>
              <p className="mt-0.5 font-mono text-[11px] text-zinc-500">
                pending {idr(state.payout.pending)} · sudah dibayar {idr(state.payout.paid)}
              </p>
            </div>
          </div>
          <div className="mt-4 grid gap-3 sm:grid-cols-[1fr_180px_auto_auto]">
            <div>
              <label className={labelCls}>Tujuan pembayaran (e-wallet/bank)</label>
              <input
                className={inputCls}
                value={payoutDestination}
                onChange={(e) => setPayoutDestination(e.target.value)}
                placeholder="mis. DANA 08xx / BCA 1234567890 a.n. Nama"
              />
            </div>
            <div>
              <label className={labelCls}>Nominal (Rp)</label>
              <input
                className={inputCls}
                type="number"
                min="1800"
                step="100"
                value={withdrawAmount}
                onChange={(e) => setWithdrawAmount(e.target.value)}
                placeholder="semua saldo"
              />
            </div>
            <button disabled={busy} onClick={() => void saveDestination()} className={`${ghostBtn} self-end`}>
              Simpan tujuan
            </button>
            <button
              disabled={busy || state.payout.withdrawable < 0.1}
              onClick={() => void requestWithdraw()}
              className={`${primaryBtn} self-end`}
            >
              Withdraw
            </button>
          </div>
          {state.withdrawals.length ? (
            <div className="mt-4 space-y-1.5">
              {state.withdrawals.slice(0, 5).map((w) => (
                <div key={w.id} className="flex flex-wrap items-center gap-2 rounded-lg border border-white/[0.06] bg-white/[0.03] px-3 py-2 text-[11px]">
                  <span className="font-mono text-zinc-200">{idr(w.amount)}</span>
                  <Pill label={w.status} tone={w.status} />
                  <span className="min-w-0 flex-1 truncate text-zinc-500">{w.destination}</span>
                  <span className="text-zinc-600">{w.created_at}</span>
                </div>
              ))}
            </div>
          ) : null}
        </section>
      ) : null}

      {state.me?.role !== "employee" ? (
      <section className="mt-6">
        <form onSubmit={createJob} className="glass rounded-2xl p-5">
          <h2 className="text-sm font-semibold text-zinc-100">Buat job</h2>
          <p className="mt-1 text-xs text-zinc-500">Worker akan poll job ini dan menarik order sesuai target.</p>
          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            <div>
              <label className={labelCls}>Akun</label>
              <select className={inputCls} value={jobForm.account_id} onChange={(e) => setJobForm({ ...jobForm, account_id: e.target.value })} required>
                <option value="">Pilih akun…</option>
                {state.accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name} (@{a.ig_username})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className={labelCls}>Layanan</label>
              <select className={inputCls} value={jobForm.service_id} onChange={(e) => setJobForm({ ...jobForm, service_id: e.target.value })}>
                <option value="1">Follow on Instagram</option>
                <option value="2">Like on Instagram</option>
              </select>
            </div>
            <div>
              <label className={labelCls}>Jumlah task</label>
              <input className={inputCls} type="number" min={1} max={1000} value={jobForm.count} disabled={jobForm.unlimited} onChange={(e) => setJobForm({ ...jobForm, count: e.target.value })} />
            </div>
            <label className="flex items-end gap-2 pb-2 text-sm text-zinc-300">
              <input type="checkbox" checked={jobForm.unlimited} onChange={(e) => setJobForm({ ...jobForm, unlimited: e.target.checked })} className="accent-indigo-400" />
              Jalan terus (unlimited)
            </label>
          </div>
          <button disabled={busy || state.accounts.length === 0} className={`${primaryBtn} mt-4`}>
            Buat job
          </button>
        </form>
      </section>
      ) : null}

      <section className="mt-6 sm:mt-8">
        <SectionTitle hint={`${state.accounts.length} binding`}>Akun</SectionTitle>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {state.accounts.map((a) => {
            const earnings = earningsById.get(a.id);
            const worker = state.workers.find((w) => w.id === a.worker_id);
            const activeJobs = jobRows.filter(
              (row) =>
                row.j.account_id === a.id && ["running", "queued", "waiting"].includes(row.j.status)
            );
            return (
              <article
                key={a.id}
                className={`glass min-w-0 overflow-hidden rounded-2xl ${a.status === "suspended" ? "ring-1 ring-rose-500/40" : ""}`}
              >
                {/* Username on its own top line, then meta + actions */}
                <div className="px-4 pt-4">
                  <div className="flex min-w-0 items-center gap-2">
                    <p className="truncate text-base font-semibold tracking-tight text-zinc-50">
                      @{a.ig_username}
                    </p>
                    {a.ps_linked_at && now ? (
                      <span className="shrink-0">
                        <Pill
                          label={linkedAgeLabel(a.ps_linked_at, now)}
                          tone="queued"
                          title={`Di-link ke pr.social ${a.ps_linked_at.slice(0, 10)}`}
                        />
                      </span>
                    ) : null}
                  </div>
                  <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                    <p
                      className="min-w-0 truncate font-mono text-[10px] text-zinc-500"
                      title={`${a.name} · ${a.worker_id || "tanpa worker"}`}
                    >
                      {a.name !== a.ig_username ? `${a.name} · ` : ""}
                      {a.worker_id || "tanpa worker"}
                      {a.employee_name ? ` · ${a.employee_name}` : ""}
                    </p>
                    <div className="flex shrink-0 items-center gap-1.5">
                    <button
                      disabled={busy || a.status === "suspended"}
                      onClick={() => void runVerify(a)}
                      title={a.status === "suspended" ? "Akun suspended - aktifkan dulu lewat Edit" : "Jalankan 1x tugas like untuk verifikasi akun"}
                      className="rounded-lg border border-emerald-400/25 bg-emerald-400/10 px-2.5 py-1.5 text-[11px] font-medium text-emerald-300 transition hover:bg-emerald-400/20 disabled:opacity-50"
                    >
                      Run
                    </button>
                    <button disabled={busy} onClick={() => openAccountModal(a)} className="rounded-lg border border-white/10 bg-white/5 px-2.5 py-1.5 text-[11px] text-zinc-200 transition hover:bg-white/10">
                      Edit
                    </button>
                    <button disabled={busy} onClick={() => void deleteAccount(a.id, a.name)} className="rounded-lg border border-rose-400/20 bg-rose-400/10 px-2.5 py-1.5 text-[11px] text-rose-300 transition hover:bg-rose-400/20">
                      Hapus
                    </button>
                    </div>
                  </div>
                </div>

                {/* Status strip */}
                <div className="mt-3 flex flex-wrap items-center gap-1.5 px-4">
                  <Pill label={machinesBySlug.get(a.vm_slug)?.name || a.vm_slug || "no-vm"} tone="queued" />
                  <Pill label={a.ps_status || a.status} />
                  <Pill label={a.status} tone={a.status === "suspended" ? "failed" : a.status} />
                  <Pill
                    label={a.ps_synced_at ? confirmLabel(a.confirm_state) : "unknown"}
                    tone={a.ps_synced_at ? confirmTone(a.confirm_state) : "none"}
                    title={a.confirm_until ? `until ${a.confirm_until}` : undefined}
                  />
                  <LimitCountdown account={a} now={now} />
                  <GuardPill account={a} now={now} />
                  {a.ps_warmup ? (
                    <Pill label="warmup" tone="waiting" title="Minggu pertama: cap jam/harian dipotong setengah" />
                  ) : null}
                </div>

                {a.status === "suspended" ? (
                  <div className="mx-4 mt-3 flex items-center gap-2 rounded-lg border border-rose-400/30 bg-rose-500/15 px-3 py-2 text-xs font-semibold text-rose-200">
                    <span className="h-2 w-2 animate-pulse rounded-full bg-rose-400" />
                    Account has been suspended
                  </div>
                ) : null}

                {/* Running task */}
                <div className="mx-4 mt-3 rounded-xl border border-white/[0.06] bg-white/[0.03] px-3 py-2.5">
                  <p className="flex items-center gap-2 text-[10px] font-semibold uppercase tracking-[0.14em] text-zinc-500">
                    <span
                      className={`h-1.5 w-1.5 rounded-full ${activeJobs.length ? "animate-pulse bg-sky-400" : "bg-zinc-600"}`}
                    />
                    Task berjalan
                    {worker ? (
                      <span className="ml-auto font-mono normal-case tracking-normal text-zinc-600">
                        worker {worker.status}
                      </span>
                    ) : null}
                  </p>
                  {activeJobs.length ? (
                    <ul className="mt-2 space-y-2">
                      {activeJobs.map(({ j, pct, displayStatus, coolingLeft }) => (
                        <li key={j.id}>
                          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px]">
                            <span className="font-mono font-medium text-zinc-100">#{j.id}</span>
                            <span className="capitalize text-zinc-300">{j.action}</span>
                            <span className="text-zinc-600">service {j.service_id}</span>
                            <Pill
                              label={displayStatus}
                              tone={coolingLeft > 0 || displayStatus.startsWith("waiting follow") ? "waiting" : j.status}
                            />
                            {coolingLeft > 0 ? (
                              <span className="font-mono text-[10px] text-amber-300">{fmtDuration(coolingLeft)}</span>
                            ) : null}
                            {worker?.current_job_id === j.id && worker.current_order_id ? (
                              <span className="font-mono text-[10px] text-zinc-500">
                                order {worker.current_order_id}
                              </span>
                            ) : null}
                          </div>
                          <div className="mt-1.5 flex items-center gap-2">
                            <div className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-white/10">
                              <div
                                className="h-full rounded-full bg-gradient-to-r from-indigo-400 to-cyan-300"
                                style={{ width: `${pct}%` }}
                              />
                            </div>
                            <span className="shrink-0 font-mono text-[11px] text-zinc-300">
                              {j.done_count}/{j.unlimited ? "∞" : j.target_count}
                            </span>
                            <span className="shrink-0 text-[10px] text-zinc-500">att {j.attempt_count}</span>
                          </div>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-1.5 text-[11px] text-zinc-600">Idle - tidak ada task berjalan</p>
                  )}
                </div>

                {/* Earnings */}
                <div className="mx-4 mt-3 grid grid-cols-3 gap-1.5 sm:gap-2">
                  <MiniStat label="Today" value={state.me?.role === "employee" ? idr(earnings?.today ?? 0) : usd(earnings?.today ?? 0)} />
                  <MiniStat label="7 days" value={state.me?.role === "employee" ? idr(earnings?.week ?? 0) : usd(earnings?.week ?? 0)} />
                  <MiniStat label="All time" value={state.me?.role === "employee" ? idr(earnings?.total ?? 0) : usd(earnings?.total ?? 0)} />
                </div>

                {/* Meta footer */}
                <div className="px-4 pb-4 pt-3">
                  <div className="flex items-center justify-between gap-2 text-[11px] text-zinc-500">
                    <span className="min-w-0 truncate font-mono">
                      chrome: {profileName(a.profile_path)} · opencli: {a.opencli_context_id || "-"} · {a.profile_dir}
                    </span>
                    <span className="shrink-0">{a.tasks_completed} task</span>
                  </div>
                  {a.ps_synced_at ? (
                    <p className="mt-1 truncate text-[10px] text-zinc-600" title={`pr.social check: ${a.ps_check_status || "-"} · sync ${a.ps_synced_at}${a.ps_linked_at ? ` · linked ${a.ps_linked_at}` : ""}`}>
                      pr.social check: {a.ps_check_status || "-"}
                      {a.ps_linked_at ? (
                        <>
                          {" · linked "}
                          {a.ps_linked_at.slice(0, 10)}
                        </>
                      ) : null}
                      {` · sync ${a.ps_synced_at}`}
                    </p>
                  ) : null}
                  {a.last_error ? (
                    <p className="mt-2 break-words rounded-lg border border-rose-400/20 bg-rose-400/10 px-2.5 py-1.5 text-[11px] text-rose-200">
                      {a.last_error}
                    </p>
                  ) : null}
                </div>
              </article>
            );
          })}
          {state.accounts.length === 0 ? (
            <p className="glass rounded-2xl p-5 text-sm text-zinc-500">Belum ada akun. Tambahkan binding pertama di form atas.</p>
          ) : null}
        </div>
      </section>

      {state.me?.role !== "employee" ? (
      <section className="mt-6 sm:mt-8">
        <SectionTitle hint="heartbeat 5s">Worker</SectionTitle>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 xl:grid-cols-3">
          {state.workers.map((w) => (
            <article key={w.id} className="glass min-w-0 rounded-2xl p-4">
              <div className="flex items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-2">
                  <span
                    className={`h-2 w-2 shrink-0 rounded-full ${
                      w.status === "online"
                        ? "bg-emerald-400"
                        : w.status === "running"
                          ? "bg-sky-400"
                          : w.status === "waiting"
                            ? "bg-amber-400"
                            : "bg-zinc-500"
                    }`}
                  />
                  <p className="truncate text-sm font-medium text-zinc-100">{w.name}</p>
                </div>
                <Pill label={w.status} />
              </div>
              <p className="mt-2 text-xs text-zinc-400">
                {w.account_name ? `${w.account_name} (@${w.ig_username || "-"})` : "belum memegang job"}
                {w.current_job_id ? ` · job #${w.current_job_id}` : ""}
                {w.current_order_id ? ` · order ${w.current_order_id}` : ""}
              </p>
              <p className="mt-1 truncate font-mono text-[11px] text-zinc-500">{w.profile_path || "-"}</p>
              <p className="mt-1 text-[11px] text-zinc-500">
                {w.message || "—"} · {w.last_seen_at || "-"}
              </p>
              <Countdown worker={w} now={now} />
            </article>
          ))}
          {state.workers.length === 0 ? (
            <p className="glass rounded-2xl p-5 text-sm text-zinc-500">Belum ada worker yang heartbeat. Jalankan worker browser dengan DISPATCH_MODE=remote.</p>
          ) : null}
        </div>
      </section>
      ) : null}

      {state.me?.role !== "employee" ? (
      <section className="mt-6 sm:mt-8">
        <SectionTitle hint="instabox metrics · cache 30s">VM</SectionTitle>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 xl:grid-cols-3">
          {state.machines.map((m) => {
            const vm = state.vm_stats[m.slug];
            const memPct =
              vm?.memUsed != null && vm?.memTotal ? (vm.memUsed / vm.memTotal) * 100 : null;
            const vmStateNow = vmStateOf(m.slug);
            const wakeAt = state.meta[`vm_wake_at:${m.slug}`]
              ? Date.parse(state.meta[`vm_wake_at:${m.slug}`])
              : 0;
            const wakeIn = now && wakeAt ? Math.max(0, Math.ceil((wakeAt - now) / 1000)) : 0;
            return (
              <article key={m.slug} className="glass min-w-0 rounded-2xl p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-0">
                    <p className="text-sm font-semibold text-zinc-100">{m.name}</p>
                    <p className="truncate font-mono text-[11px] text-zinc-500">{m.machine_id || m.slug}</p>
                  </div>
                  <div className="flex items-center gap-2">
                    <Pill label={vm?.state || vmStateNow} tone={vm?.state || vmStateNow} />
                    <div className="flex items-center overflow-hidden rounded-lg border border-white/10 bg-white/5">
                      <button
                        onClick={() => void vmPower(m.slug, "on")}
                        disabled={busy || ["running", "resuming"].includes(vmStateNow)}
                        className="px-2 py-1 text-[11px] font-medium text-emerald-300 transition hover:bg-emerald-400/10 disabled:opacity-40"
                      >
                        On
                      </button>
                      <span className="h-3.5 w-px bg-white/10" />
                      <button
                        onClick={() => void vmPower(m.slug, "off")}
                        disabled={busy || ["suspended", "suspending"].includes(vmStateNow)}
                        className="px-2 py-1 text-[11px] font-medium text-rose-300 transition hover:bg-rose-400/10 disabled:opacity-40"
                      >
                        Off
                      </button>
                    </div>
                  </div>
                </div>
                {wakeIn > 0 ? (
                  <p className="mt-1 text-[10px] text-amber-300">⏳ wake dalam {fmtDuration(wakeIn)}</p>
                ) : null}
                <div className="mt-4 grid gap-4 sm:grid-cols-2">
                  <Gauge label="CPU" pct={vm?.cpuPct ?? null} detail={`${vm?.cpuCount ?? "-"} vCPU`} />
                  <Gauge
                    label="RAM"
                    pct={memPct}
                    detail={`${fmtGb(vm?.memUsed ?? null)} / ${fmtGb(vm?.memTotal ?? null)}`}
                  />
                </div>
                <div className="mt-3 grid grid-cols-3 gap-1.5 sm:gap-2">
                  <MiniStat
                    label="Disk bebas"
                    value={
                      vm?.diskFreeGiB != null
                        ? `${vm.diskFreeGiB} GB${vm.diskGiB != null ? ` / ${vm.diskGiB} GB` : ""}`
                        : "-"
                    }
                  />
                  <MiniStat label="Net in" value={fmtRate(vm?.netIn ?? null)} />
                  <MiniStat label="Net out" value={fmtRate(vm?.netOut ?? null)} />
                </div>
                <p className="mt-2 text-[10px] text-zinc-600">
                  {vm?.sampledAt ? `sample ${vm.sampledAt}` : "belum ada sample"} ·{" "}
                  {vm?.runStartedAt ? `started ${vm.runStartedAt.slice(0, 19)}Z` : "uptime -"}
                </p>
              </article>
            );
          })}
          {state.machines.length === 0 ? (
            <p className="glass rounded-2xl p-5 text-sm text-zinc-500">Belum ada VM terdaftar.</p>
          ) : null}
        </div>
      </section>
      ) : null}

      {state.me?.role === "admin" ? (
        <>
          <section className="mt-6 sm:mt-8">
            <SectionTitle hint={`${state.withdrawals.filter((w) => w.status === "pending").length} pending`}>
              Request withdraw
            </SectionTitle>
            <div className="glass space-y-2 rounded-2xl p-4">
              {state.withdrawals.length === 0 ? (
                <p className="text-sm text-zinc-500">Belum ada request withdraw.</p>
              ) : null}
              {state.withdrawals.map((w) => (
                <div
                  key={w.id}
                  className="flex flex-wrap items-center gap-2 rounded-xl border border-white/[0.06] bg-white/[0.03] px-3 py-2.5 text-xs"
                >
                  <span className="font-medium text-zinc-100">{w.employee_name || `#${w.employee_id}`}</span>
                  <span className="font-mono font-semibold text-emerald-300">{usd(w.amount)}</span>
                  <Pill label={w.status} tone={w.status} />
                  <span className="min-w-0 flex-1 truncate text-zinc-400" title={w.destination}>
                    {w.destination}
                  </span>
                  <span className="text-zinc-600">{w.created_at}</span>
                  {w.note ? <span className="text-zinc-500">· {w.note}</span> : null}
                  {w.status === "pending" ? (
                    <span className="flex gap-1.5">
                      <button
                        disabled={busy}
                        onClick={() => void decideWithdraw(w.id, "paid")}
                        className="rounded-lg border border-emerald-400/25 bg-emerald-400/10 px-2.5 py-1 text-[11px] text-emerald-300 transition hover:bg-emerald-400/20 disabled:opacity-50"
                      >
                        Sudah dibayar
                      </button>
                      <button
                        disabled={busy}
                        onClick={() => void decideWithdraw(w.id, "reject")}
                        className="rounded-lg border border-rose-400/20 bg-rose-400/10 px-2.5 py-1 text-[11px] text-rose-300 transition hover:bg-rose-400/20 disabled:opacity-50"
                      >
                        Tolak
                      </button>
                    </span>
                  ) : null}
                </div>
              ))}
            </div>
          </section>

          <section className="mt-6 sm:mt-8">
            <SectionTitle hint="invite-only · maks 20 akun/karyawan">Karyawan</SectionTitle>
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <form onSubmit={createEmployee} className="glass rounded-2xl p-4">
                <h3 className="text-sm font-semibold text-zinc-100">Tambah karyawan</h3>
                <div className="mt-3 grid gap-3 sm:grid-cols-2">
                  <div>
                    <label className={labelCls}>Username</label>
                    <input
                      className={inputCls}
                      value={newEmployee.username}
                      onChange={(e) => setNewEmployee({ ...newEmployee, username: e.target.value })}
                      placeholder="nama.karyawan"
                      required
                    />
                  </div>
                  <div>
                    <label className={labelCls}>Password awal (min. 8 karakter)</label>
                    <input
                      className={inputCls}
                      type="password"
                      value={newEmployee.password}
                      onChange={(e) => setNewEmployee({ ...newEmployee, password: e.target.value })}
                      placeholder="••••••••"
                      required
                    />
                  </div>
                </div>
                <button disabled={busy} className={`${primaryBtn} mt-4`}>
                  Buat karyawan
                </button>
              </form>
              <div className="glass space-y-2 rounded-2xl p-4">
                {state.users.length === 0 ? (
                  <p className="text-sm text-zinc-500">Belum ada user karyawan.</p>
                ) : null}
                {state.users.map((u) => (
                  <div
                    key={u.id}
                    className="flex flex-wrap items-center gap-2 rounded-xl border border-white/[0.06] bg-white/[0.03] px-3 py-2.5 text-xs"
                  >
                    <span className="font-medium text-zinc-100">{u.username}</span>
                    <Pill label={u.role} tone={u.role} />
                    <Pill label={u.disabled ? "disabled" : "active"} tone={u.disabled ? "failed" : "online"} />
                    <span className="min-w-0 flex-1 truncate text-zinc-500">{u.payout_destination || "tujuan belum diisi"}</span>
                    <button disabled={busy} onClick={() => void toggleUser(u.id, u.disabled === 1)} className={ghostBtn}>
                      {u.disabled ? "Aktifkan" : "Nonaktifkan"}
                    </button>
                  </div>
                ))}
              </div>
            </div>
          </section>
        </>
      ) : null}

      <section className="mt-6 sm:mt-8">
        <SectionTitle hint={`${state.jobs.length} job terakhir`}>Job</SectionTitle>
        <div className="glass overflow-hidden rounded-2xl">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[560px] text-left text-sm">
              <thead className="border-b border-white/[0.06] bg-white/[0.03] text-[10px] uppercase tracking-[0.14em] text-zinc-500">
                <tr>
                  <th className="hidden px-4 py-3 font-medium sm:table-cell">ID</th>
                  <th className="px-3 py-3 font-medium">Akun</th>
                  <th className="hidden px-3 py-3 font-medium md:table-cell">Layanan</th>
                  <th className="px-3 py-3 font-medium">Progres</th>
                  <th className="px-3 py-3 font-medium">Status</th>
                  <th className="px-4 py-3 text-right font-medium">Aksi</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.05]">
                {jobRows.map(({ j, pct, displayStatus, coolingLeft, waitingFollow }) => {
                  return (
                    <tr key={j.id} className="transition hover:bg-white/[0.02]">
                      <td className="hidden px-4 py-3 font-mono text-xs text-zinc-300 sm:table-cell">#{j.id}</td>
                      <td className="px-3 py-3 text-zinc-300">{accountById.get(j.account_id)?.name || j.account_id}</td>
                      <td className="hidden px-3 py-3 text-zinc-400 md:table-cell">
                        {j.action} <span className="text-zinc-600">· service {j.service_id}</span>
                      </td>
                      <td className="px-3 py-3">
                        <div className="flex items-center gap-2">
                          <div className="h-1.5 w-16 overflow-hidden rounded-full bg-white/10 sm:w-24">
                            <div
                              className="h-full rounded-full bg-gradient-to-r from-indigo-400 to-cyan-300"
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                          <span className="font-mono text-xs text-zinc-300">
                            {j.done_count}/{j.unlimited ? "∞" : j.target_count}
                          </span>
                          <span className="text-[11px] text-zinc-500">att {j.attempt_count}</span>
                        </div>
                      </td>
                      <td className="px-3 py-3">
                        <Pill
                          label={displayStatus}
                          tone={coolingLeft > 0 || waitingFollow ? "waiting" : j.status}
                        />
                        {coolingLeft > 0 ? (
                          <p className="mt-1 font-mono text-[10px] text-amber-300">{fmtDuration(coolingLeft)}</p>
                        ) : null}
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex justify-end gap-1">
                          {j.status === "running" || j.status === "queued" ? (
                            <button disabled={busy} onClick={() => void patchJob(j.id, "pause")} className={ghostBtn}>
                              Pause
                            </button>
                          ) : null}
                          {j.status === "paused" ? (
                            <button disabled={busy} onClick={() => void patchJob(j.id, "resume")} className={ghostBtn}>
                              Resume
                            </button>
                          ) : null}
                          {j.status !== "done" && j.status !== "cancelled" ? (
                            <button
                              disabled={busy}
                              onClick={() => void patchJob(j.id, "cancel")}
                              className="inline-flex items-center justify-center rounded-xl border border-rose-400/20 bg-rose-400/10 px-3 py-1.5 text-xs font-medium text-rose-300 transition hover:bg-rose-400/20 disabled:opacity-50"
                            >
                              Cancel
                            </button>
                          ) : null}
                        </div>
                      </td>
                    </tr>
                  );
                })}
                {state.jobs.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="px-4 py-6 text-zinc-500">
                      Belum ada job.
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <section className="mt-6 grid grid-cols-1 gap-4 sm:mt-8 xl:grid-cols-2">
        <div className="glass rounded-2xl p-4">
          <SectionTitle hint="100 terakhir">Assignment</SectionTitle>
          <div className="max-h-[320px] space-y-2 overflow-y-auto pr-1 sm:max-h-[420px]">
            {state.assignments.map((a) => (
              <div key={a.id} className="rounded-xl border border-white/[0.06] bg-white/[0.03] p-3">
                <div className="flex items-center justify-between gap-2">
                  <p className="min-w-0 truncate font-mono text-xs text-zinc-200">#{a.order_id}</p>
                  <Pill label={a.status} />
                </div>
                <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-zinc-400">
                  <span className="font-medium text-zinc-300">
                    @{accountById.get(a.account_id)?.ig_username || a.account_id}
                  </span>
                  <span className="text-zinc-600">·</span>
                  <span>job #{a.job_id}</span>
                  <span className="text-zinc-600">·</span>
                  <span className="min-w-0 truncate font-mono text-[10px]">{a.worker_id || "-"}</span>
                </div>
                <div className="mt-1 flex items-center justify-between gap-2 text-[11px]">
                  <span className="text-zinc-400">{a.action}</span>
                  <span className="font-mono text-emerald-300">{a.reward != null ? usd(a.reward) : "—"}</span>
                </div>
                <p className="mt-1 truncate font-mono text-[10px] text-zinc-500">{a.url}</p>
                {a.detail ? (
                  <p className="mt-0.5 truncate text-[10px] text-zinc-600" title={a.detail}>
                    {a.detail}
                  </p>
                ) : null}
                <p className="mt-0.5 text-[10px] text-zinc-600">
                  {a.finished_at ? `selesai ${a.finished_at}` : `ditarik ${a.pulled_at}`}
                </p>
              </div>
            ))}
            {state.assignments.length === 0 ? <p className="text-sm text-zinc-500">Belum ada assignment dari worker.</p> : null}
          </div>
        </div>

        <div className="glass rounded-2xl p-4">
          <SectionTitle hint="live">Log</SectionTitle>
          <div className="max-h-[320px] space-y-1 overflow-y-auto font-mono text-[11px] leading-5 sm:max-h-[420px]">
            {state.events.map((ev) => (
              <p
                key={ev.id}
                className={
                  ev.level === "error" ? "break-words text-rose-300" : ev.level === "warn" ? "break-words text-amber-300" : "break-words text-zinc-400"
                }
              >
                <span className="text-zinc-600">[{ev.created_at.slice(11, 19)}]</span>{" "}
                <span className="text-zinc-300">{ev.message}</span>
              </p>
            ))}
            {state.events.length === 0 ? <p className="text-zinc-500">Belum ada log.</p> : null}
          </div>
        </div>
      </section>

      {onboardingOpen ? (
        <div
          className="fixed inset-0 z-50 grid place-items-center bg-black/60 p-4 backdrop-blur-sm"
          onClick={() => obSession ? undefined : setOnboardingOpen(false)}
          role="presentation"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            role="dialog"
            aria-modal="true"
            aria-labelledby="onboarding-title"
            className="glass max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-2xl p-5"
          >
            <div className="flex items-center justify-between gap-3">
              <div>
                <h2 id="onboarding-title" className="text-sm font-semibold text-zinc-100">Tambah akun</h2>
                <p className="mt-0.5 text-[11px] text-zinc-500">Kami buatkan Chrome profile baru khusus akun ini di VM pilihanmu.</p>
              </div>
              <button type="button" onClick={() => void cancelOnboarding()} className={ghostBtn}>
                {obSession ? "Batalkan sesi" : "Tutup"}
              </button>
            </div>

            {!obSession ? (
              <>
                <div className="mt-4">
                  <label className={labelCls}>VM</label>
                  <select className={inputCls} value={obVm} onChange={(e) => setObVm(e.target.value)} required>
                    <option value="">Pilih VM…</option>
                    {state.machines.map((m) => (
                      <option
                        key={m.slug}
                        value={m.slug}
                        disabled={
                          state.vm_stats[m.slug]?.diskFreeGiB != null &&
                          (state.vm_stats[m.slug]?.diskFreeGiB as number) < 1
                        }
                      >
                        {m.name} ({m.slug}) — disk{" "}
                        {state.vm_stats[m.slug]?.diskFreeGiB ?? "?"} GB
                        {state.vm_stats[m.slug]?.diskFreeGiB != null &&
                        (state.vm_stats[m.slug]?.diskFreeGiB as number) < 1
                          ? " (penuh)"
                          : ""}
                      </option>
                    ))}
                  </select>
                </div>
                <ol className="mt-4 list-decimal space-y-1 pl-5 text-xs leading-5 text-zinc-400">
                  <li>Kami siapkan profile Chrome baru dan desktop VM untukmu.</li>
                  <li>Login (atau buat akun baru) di Chrome yang terbuka — selesaikan captcha bila diminta.</li>
                  <li>Kembali ke sini dan tekan <span className="text-zinc-200">Saya sudah login</span>.</li>
                </ol>
                <div className="mt-5 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
                  {state.me?.role === "admin" ? (
                    <button
                      type="button"
                      onClick={() => {
                        setOnboardingOpen(false);
                        openAccountModal();
                      }}
                      className={`${ghostBtn} w-full sm:w-auto`}
                    >
                      Input manual (admin)
                    </button>
                  ) : null}
                  <button disabled={busy || !obVm} onClick={() => void startOnboarding()} className={`${primaryBtn} w-full sm:w-auto`}>
                    {busy ? "Menyiapkan…" : "Mulai sesi login"}
                  </button>
                </div>
              </>
            ) : (
              <>
                <div className="mt-4 rounded-xl border border-white/[0.06] bg-white/[0.03] p-3 text-xs leading-5 text-zinc-400">
                  <p>
                    Sesi di VM <span className="text-zinc-100">{obSession.vm}</span> berakhir{" "}
                    <span className="font-mono text-zinc-200">{obSession.expiresAt}</span>.
                  </p>
                  <div className="mt-1.5 flex flex-wrap items-center gap-2">
                    <span>
                      Password desktop:{" "}
                      <span className="font-mono select-all text-amber-200">{obSession.vncPassword}</span>
                    </span>
                    <button type="button" onClick={() => void copyVncPassword()} className={ghostBtn}>
                      {obCopied ? "Tersalin ✓" : "Copy password"}
                    </button>
                  </div>
                </div>
                {obCopied ? (
                  <a
                    href={obSession.novncUrl}
                    target="_blank"
                    rel="noreferrer"
                    className={`${primaryBtn} mt-4 w-full`}
                  >
                    Buka desktop VM
                  </a>
                ) : (
                  <>
                    <button type="button" disabled className={`${primaryBtn} mt-4 w-full opacity-40`}>
                      Buka desktop VM
                    </button>
                    <p className="mt-1.5 text-center text-[11px] text-zinc-500">
                      Copy password dulu, lalu tombol ini aktif.
                    </p>
                  </>
                )}
                <ol className="mt-4 list-decimal space-y-1 pl-5 text-xs leading-5 text-zinc-400">
                  <li>Masukkan password desktop di atas saat diminta.</li>
                  <li>Login (atau buat akun baru) di Chrome yang terbuka, selesaikan captcha bila diminta.</li>
                  <li>Kembali ke tab ini, lalu tekan tombol di bawah.</li>
                </ol>
                <p className="mt-2 text-[11px] text-zinc-500">
                  Di HP, desktop tampil portrait selebar layar — cubit dua jari untuk memperbesar kolom isian bila perlu.
                </p>
                {obDetected ? (
                  <div className="mt-4 rounded-xl border border-emerald-400/25 bg-emerald-400/10 px-3 py-3 text-sm text-emerald-200">
                    Terdeteksi <span className="font-semibold">@{obDetected.username}</span>
                    <span className="ml-2 font-mono text-[10px] text-emerald-300/70">{obDetected.contextId}</span>
                    {obDetected.suspended ? (
                      <span className="mt-1 block text-xs text-rose-300">Akun ini terdeteksi suspended.</span>
                    ) : null}
                  </div>
                ) : null}
                <div className="mt-5 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
                  <button type="button" disabled={busy} onClick={() => void checkOnboarding()} className={`${ghostBtn} w-full sm:w-auto`}>
                    Saya sudah login — cek
                  </button>
                  <button
                    type="button"
                    disabled={busy || !obDetected?.username || obDetected.suspended}
                    onClick={() => void confirmOnboarding()}
                    className={`${primaryBtn} w-full sm:w-auto`}
                  >
                    Ya, ini akun saya
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      ) : null}

      {accountModalOpen ? (
        <div
          className="fixed inset-0 z-50 grid place-items-center bg-black/60 p-4 backdrop-blur-sm"
          onClick={closeAccountModal}
          role="presentation"
        >
          <form
            onSubmit={createAccount}
            onClick={(e) => e.stopPropagation()}
            role="dialog"
            aria-modal="true"
            aria-labelledby="account-modal-title"
            className="glass max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-2xl p-4 sm:p-5"
          >
            <div className="flex items-center justify-between gap-3">
              <div>
                <h2 id="account-modal-title" className="text-sm font-semibold text-zinc-100">
                  {editingAccountId ? "Edit akun" : "Tambah akun"}
                </h2>
                <p className="mt-0.5 text-[11px] text-zinc-500">
                  {editingAccountId
                    ? "Nama binding adalah kunci akun dan tidak bisa diubah di sini."
                    : "Binding profil Chrome dan token pr.social."}
                </p>
              </div>
              <button type="button" onClick={closeAccountModal} className={ghostBtn}>
                Tutup
              </button>
            </div>
            <div className="mt-4 grid gap-3 sm:grid-cols-2">
              <div>
                <label className={labelCls}>Nama akun</label>
                <input
                  className={`${inputCls} ${editingAccountId !== null ? "opacity-60" : ""}`}
                  value={accountForm.name}
                  readOnly={editingAccountId !== null}
                  onChange={(e) => setAccountForm({ ...accountForm, name: e.target.value })}
                  placeholder="setyabudisutrana"
                  required
                />
              </div>
              <div>
                <label className={labelCls}>VM</label>
                <select className={inputCls} value={accountForm.vm} onChange={(e) => setAccountForm({ ...accountForm, vm: e.target.value })} required>
                  <option value="">Pilih VM…</option>
                  {state.machines.map((m) => (
                    <option
                      key={m.slug}
                      value={m.slug}
                      disabled={
                        state.vm_stats[m.slug]?.diskFreeGiB != null &&
                        (state.vm_stats[m.slug]?.diskFreeGiB as number) < 1
                      }
                    >
                      {m.name} ({m.slug}) — disk{" "}
                      {state.vm_stats[m.slug]?.diskFreeGiB ?? "?"} GB
                      {state.vm_stats[m.slug]?.diskFreeGiB != null &&
                      (state.vm_stats[m.slug]?.diskFreeGiB as number) < 1
                        ? " (penuh)"
                        : ""}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className={labelCls}>
                  Username Instagram <span className="normal-case text-zinc-600">(opsional)</span>
                </label>
                <input className={inputCls} value={accountForm.ig_username} onChange={(e) => setAccountForm({ ...accountForm, ig_username: e.target.value })} placeholder="kosong = sama dengan nama akun" />
              </div>
              <div>
                <label className={labelCls}>Chrome profile name</label>
                <input className={inputCls} value={accountForm.chrome_profile} onChange={(e) => setAccountForm({ ...accountForm, chrome_profile: e.target.value })} placeholder="animatedparallax" required />
              </div>
              <div>
                <label className={labelCls}>OpenCLI profile ID</label>
                <input className={inputCls} value={accountForm.opencli_context_id} onChange={(e) => setAccountForm({ ...accountForm, opencli_context_id: e.target.value })} placeholder="5n99qkp4" />
              </div>
              <div>
                <label className={labelCls}>API token pr.social</label>
                <input className={inputCls} type="password" value={accountForm.api_token} onChange={(e) => setAccountForm({ ...accountForm, api_token: e.target.value })} placeholder="Kosongkan = pakai API key global" />
              </div>
              {editingAccountId !== null ? (
                <div>
                  <label className={labelCls}>Status akun</label>
                  <select className={inputCls} value={accountForm.status} onChange={(e) => setAccountForm({ ...accountForm, status: e.target.value })}>
                    <option value="active">active</option>
                    <option value="paused">paused</option>
                    <option value="suspended">suspended</option>
                  </select>
                </div>
              ) : null}
              <p className="rounded-xl border border-white/[0.06] bg-white/[0.03] px-3 py-2 font-mono text-[11px] text-zinc-500 sm:col-span-2">
                worker id: <span className="text-zinc-200">{accountForm.vm && accountForm.name ? `${accountForm.vm}-${accountForm.name}` : "—"}</span>
              </p>
            </div>
            <div className="mt-4 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <button type="button" onClick={closeAccountModal} className={`${ghostBtn} w-full sm:w-auto`}>
                Batal
              </button>
              <button disabled={busy} className={`${primaryBtn} w-full sm:w-auto`}>
                {editingAccountId ? "Simpan perubahan" : "Simpan akun"}
              </button>
            </div>
          </form>
        </div>
      ) : null}
    </main>
  );
}
