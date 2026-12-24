import { NextRequest, NextResponse } from "next/server";
import { requireAdmin } from "@/lib/auth";
import { addEvent, db, type MachineRow } from "@/lib/db";

const API_BASE = "https://api.instabox.sh";
// Manual On/Off wins over the EC2 cooldown controller for this long, so a
// button press is not immediately undone by the next timer tick.
const MANUAL_OVERRIDE_SECONDS = 15 * 60;

function instabox(method: string, path: string, key: string) {
  return fetch(`${API_BASE}${path}`, {
    method,
    headers: { "X-API-Key": key, "Idempotency-Key": crypto.randomUUID() },
    cache: "no-store",
  });
}

function setMeta(values: Record<string, string>) {
  const statement = db().prepare(
    `INSERT INTO meta (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)
     ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP`
  );
  for (const [key, value] of Object.entries(values)) statement.run(key, value);
}

export async function POST(req: NextRequest) {
  const denied = await requireAdmin();
  if (denied) return denied;

  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;
  const action = String(body.action || "").toLowerCase();
  if (!["on", "off"].includes(action)) {
    return NextResponse.json({ error: "action must be on or off" }, { status: 400 });
  }

  const key = process.env.INSTABOX_API_KEY || "";
  const slug = String(body.machine || body.machine_id || body.slug || "").trim();
  const machineRow = slug
    ? (db().prepare("SELECT * FROM machines WHERE slug = ?").get(slug) as MachineRow | undefined)
    : undefined;
  if (!machineRow) {
    return NextResponse.json({ error: "machine (VM slug) is required" }, { status: 400 });
  }
  const machine = machineRow.machine_id;
  const machineKey = machineRow.api_key || key;
  if (!machineKey || !machine) {
    return NextResponse.json(
      { error: "VM belum punya machine_id / API key" },
      { status: 500 }
    );
  }

  const stateRes = await instabox("GET", `/v1/machines/${machine}`, machineKey);
  const stateBody = (await stateRes.json().catch(() => ({}))) as { state?: string; error?: unknown };
  const state = String(stateBody.state || "");
  if (!state) {
    return NextResponse.json(
      { error: `gagal membaca state VM: ${JSON.stringify(stateBody).slice(0, 200)}` },
      { status: 502 }
    );
  }

  let endpoint = "";
  if (action === "on") {
    if (state === "suspended") endpoint = "resume";
    else if (state === "stopped") endpoint = "start";
  } else if (state === "running") {
    endpoint = "suspend";
  }

  if (!endpoint) {
    return NextResponse.json({ ok: true, state, changed: false });
  }

  const res = await instabox("POST", `/v1/machines/${machine}/${endpoint}`, machineKey);
  const responseText = (await res.text().catch(() => "")).slice(0, 300);
  const ok = res.ok;
  const now = Date.now();
  setMeta({
    [`vm_state:${slug}`]: endpoint === "suspend" ? "suspending" : "resuming",
    [`vm_state_at:${slug}`]: new Date(now).toISOString(),
    [`vm_wake_at:${slug}`]: "",
    [`vm_manual_until:${slug}`]: new Date(now + MANUAL_OVERRIDE_SECONDS * 1000).toISOString(),
  });
  addEvent({
    workerId: "vm-controller",
    level: ok ? "info" : "error",
    message: `Manual VM ${machineRow.name} ${action} (${endpoint}) dari state ${state} -> HTTP ${res.status}`,
  });
  return NextResponse.json(
    { ok, state, endpoint, http: res.status, response: responseText },
    { status: ok ? 200 : 502 }
  );
}
