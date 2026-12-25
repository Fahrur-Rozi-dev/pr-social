import type Database from "better-sqlite3";

// Instabox machine metrics: /metrics gives the latest sample (CPU %, memory,
// network) and the machine detail gives the spec and lifecycle state.
const API_BASE = "https://api.instabox.sh";
const METRICS_INTERVAL_MS = 30_000;

export type VmStats = {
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

type MetricsSample = {
  timestamp?: string;
  cpuUsedPct?: number;
  cpuCount?: number;
  memUsed?: number;
  memTotal?: number;
  diskTotal?: number;
  netInBytesPerSec?: number;
  netOutBytesPerSec?: number;
};

async function ibGet(path: string, key: string): Promise<Record<string, unknown>> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { "X-API-Key": key },
    signal: AbortSignal.timeout(8000),
    cache: "no-store",
  });
  if (!res.ok) throw new Error(`instabox ${path} HTTP ${res.status}`);
  return (await res.json()) as Record<string, unknown>;
}

/** Latest VM usage per machine slug, cached in meta for 30 seconds. */
export async function getVmStats(database: Database.Database): Promise<Record<string, VmStats>> {
  const cached = database.prepare("SELECT value FROM meta WHERE key = 'vm_metrics'").get() as
    | { value: string }
    | undefined;
  const cachedAt = database.prepare("SELECT value FROM meta WHERE key = 'vm_metrics_at'").get() as
    | { value: string }
    | undefined;
  if (cached && cachedAt && Date.now() - Date.parse(cachedAt.value) < METRICS_INTERVAL_MS) {
    try {
      return JSON.parse(cached.value) as Record<string, VmStats>;
    } catch {
      /* refetch below */
    }
  }

  const machines = database
    .prepare("SELECT slug, machine_id, api_key FROM machines WHERE machine_id <> ''")
    .all() as Array<{ slug: string; machine_id: string; api_key: string }>;

  const stats: Record<string, VmStats> = {};
  for (const machine of machines) {
    const key = machine.api_key || process.env.INSTABOX_API_KEY || "";
    if (!key) continue;
    try {
      const [detail, metrics] = await Promise.all([
        ibGet(`/v1/machines/${machine.machine_id}`, key),
        ibGet(`/v1/machines/${machine.machine_id}/metrics`, key),
      ]);
      // Free disk gates account creation (accounts are disk-bound, not count-bound).
      let diskFreeGiB: number | null = null;
      try {
        const execRes = await fetch(`${API_BASE}/v1/machines/${machine.machine_id}/exec`, {
          method: "POST",
          headers: {
            "X-API-Key": key,
            "Content-Type": "application/json",
            "Idempotency-Key": crypto.randomUUID(),
          },
          body: JSON.stringify({ cmd: "df -BG /data | tail -1", timeoutSeconds: 30 }),
          signal: AbortSignal.timeout(45000),
          cache: "no-store",
        });
        const execJson = (await execRes.json().catch(() => ({}))) as { stdout?: string };
        const fields = String(execJson.stdout || "").trim().split(/\s+/);
        const avail = fields[3] ? parseInt(fields[3], 10) : NaN;
        if (Number.isFinite(avail)) diskFreeGiB = avail;
      } catch {
        /* keep null: creation gates only on a known low disk */
      }
      const samples = (metrics.metrics as MetricsSample[]) || [];
      const last = samples[samples.length - 1] || {};
      const lastNet =
        [...samples].reverse().find((sample) => sample.netInBytesPerSec != null || sample.netOutBytesPerSec != null) ||
        last;
      const spec = (detail.spec as { vcpus?: number; memMiB?: number } | undefined) || {};
      const storage = (detail.storage as { sizeGiB?: number } | undefined) || {};
      stats[machine.slug] = {
        state: String(detail.state || "unknown"),
        cpuPct: last.cpuUsedPct ?? null,
        cpuCount: last.cpuCount ?? spec.vcpus ?? null,
        memUsed: last.memUsed ?? null,
        memTotal: last.memTotal ?? (spec.memMiB ? spec.memMiB * 1024 * 1024 : null),
        diskTotal: last.diskTotal ?? null,
        diskGiB: storage.sizeGiB ?? null,
        diskFreeGiB,
        netIn: lastNet.netInBytesPerSec ?? null,
        netOut: lastNet.netOutBytesPerSec ?? null,
        runStartedAt: detail.runStartedAt ? String(detail.runStartedAt) : null,
        sampledAt: last.timestamp ?? null,
      };
    } catch {
      /* keep the last known value for this machine */
      const previous = cached ? (JSON.parse(cached.value) as Record<string, VmStats>)[machine.slug] : undefined;
      if (previous) stats[machine.slug] = previous;
    }
  }

  const statement = database.prepare(
    `INSERT INTO meta (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)
     ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP`
  );
  statement.run("vm_metrics", JSON.stringify(stats));
  statement.run("vm_metrics_at", new Date().toISOString());
  return stats;
}
