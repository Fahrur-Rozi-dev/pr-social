import { NextRequest, NextResponse } from "next/server";
import { userFromRequest, type SessionUser } from "@/lib/auth";
import { addEvent, db, type MachineRow } from "@/lib/db";
import { getVmStats } from "@/lib/instabox";

const IB_BASE = "https://api.instabox.sh";
const PS_BASE = "https://api.pr.social/api/v1";
const PS_UA =
  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/159.0 Safari/537.36";
const PORT = 6100;
const SESSION_MINUTES = 30;
// Accounts are bounded by VM disk (keep >= 1 GiB free), not by a count.
const MIN_FREE_GB = 1;

type SessionRow = {
  id: number;
  employee_id: number | null;
  vm_slug: string;
  user_data_dir: string;
  status: string;
  context_id: string;
  known_contexts: string;
  detected_username: string;
  port: number;
  token_url: string;
  vnc_password: string;
  account_id: number | null;
  expires_at: string;
};

function sqliteTime(date: Date): string {
  return date.toISOString().slice(0, 19).replace("T", " ");
}

function machineKey(machine: MachineRow): string {
  return machine.api_key || process.env.INSTABOX_API_KEY || "";
}

async function ibFetch(
  key: string,
  method: string,
  path: string,
  body?: Record<string, unknown>
): Promise<{ status: number; json: Record<string, unknown> }> {
  const res = await fetch(`${IB_BASE}${path}`, {
    method,
    headers: {
      "X-API-Key": key,
      "Idempotency-Key": crypto.randomUUID(),
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout( policyTimeout(body) ),
    cache: "no-store",
  });
  const json = (await res.json().catch(() => ({}))) as Record<string, unknown>;
  return { status: res.status, json };
}

function policyTimeout(body?: Record<string, unknown>): number {
  const seconds = Number(body?.timeoutSeconds || 60);
  return Math.min(600, Math.max(30, seconds + 30)) * 1000;
}

async function ensureRunning(machine: MachineRow): Promise<void> {
  const key = machineKey(machine);
  const first = await ibFetch(key, "GET", `/v1/machines/${machine.machine_id}`);
  let state = String(first.json.state || "");
  if (state === "running") return;
  const endpoint = state === "suspended" ? "resume" : "start";
  await ibFetch(key, "POST", `/v1/machines/${machine.machine_id}/${endpoint}`);
  for (let i = 0; i < 30; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 2000));
    const now = await ibFetch(key, "GET", `/v1/machines/${machine.machine_id}`);
    state = String(now.json.state || "");
    if (state === "running") return;
  }
  throw new Error(`VM ${machine.slug} tidak berhasil running (terakhir: ${state})`);
}

async function execVm(
  key: string,
  machineId: string,
  cmd: string,
  timeoutSeconds = 180
): Promise<string> {
  const { status, json } = await ibFetch(key, "POST", `/v1/machines/${machineId}/exec`, {
    cmd,
    timeoutSeconds,
  });
  if (status !== 200) {
    throw new Error(`exec HTTP ${status}: ${JSON.stringify(json).slice(0, 300)}`);
  }
  return String(json.stdout || "");
}

function shQuote(value: string): string {
  return `'${value.replace(/'/g, `'\\''`)}'`;
}

const PREPARE_SCRIPT = `set -u
UDD=$1
export DISPLAY=:1
mkdir -p "$(dirname "$UDD")" "$UDD" /data/work /data/prsocial/work
if ! command -v x11vnc >/dev/null 2>&1 || ! command -v websockify >/dev/null 2>&1 || [ ! -d /usr/share/novnc ]; then
  sudo apt-get update -qq >/dev/null 2>&1
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq x11vnc novnc websockify >/dev/null 2>&1
fi
if [ ! -f /data/prsocial/opencli-extension/manifest.json ]; then
  SRC=$(find /data/home/.config/chromium /data/prsocial/profiles -path '*ildkmabpimmkaediidaifkhjpohdnifk*' -name manifest.json 2>/dev/null | head -1)
  if [ -n "$SRC" ]; then
    mkdir -p /data/prsocial/opencli-extension
    cp -r "$(dirname "$SRC")"/. /data/prsocial/opencli-extension/ 2>/dev/null || true
    chmod -R a+rX /data/prsocial/opencli-extension 2>/dev/null || true
  fi
fi
if [ -f /data/prsocial/.env ]; then
  python3 - <<'PYEOF'
from pathlib import Path
p = Path('/data/prsocial/.env')
lines = p.read_text().splitlines()
lines = [l for l in lines if not l.startswith('OPENCLI_EXTENSION_DIR=')]
lines.append('OPENCLI_EXTENSION_DIR=/data/prsocial/opencli-extension')
p.write_text('\\n'.join(lines) + '\\n')
PYEOF
fi
opencli daemon status 2>/dev/null | grep -q '"running":true' || opencli daemon restart >/dev/null 2>&1 || true
# Portrait framebuffer for phone login; restored on cleanup.
if command -v xrandr >/dev/null 2>&1; then
  OUT=$(xrandr --query 2>/dev/null | awk '/ connected/{print $1; exit}')
  if [ -n "$OUT" ]; then
    CUR=$(xrandr --query 2>/dev/null | head -1 | awk '{for(i=1;i<=NF;i++) if($i=="current"){v=$(i+3); sub(/,/,"",v); print $(i+1)"x"v}}')
    [ -n "$CUR" ] && echo "$OUT $CUR" > /data/prsocial/work/pre-onboard-display.txt
    xrandr --newmode "720x1280_60_00" 72.50 720 760 832 944 1280 1376 1400 1426 -hsync -vsync >/dev/null 2>&1 || true
    xrandr --addmode "$OUT" 720x1280_60_00 >/dev/null 2>&1 || true
    xrandr --output "$OUT" --mode 720x1280_60_00 >/dev/null 2>&1 || xrandr --output "$OUT" --mode 720x1280 >/dev/null 2>&1 || true
  fi
fi
if ! pgrep -f "user-data-dir=$UDD" >/dev/null 2>&1; then
  EXT=/data/prsocial/opencli-extension
  if [ -f "$EXT/manifest.json" ]; then
    nohup chromium --user-data-dir="$UDD" --profile-directory=Default --no-sandbox --disable-dev-shm-usage --no-first-run --start-maximized --force-device-scale-factor=1.25 --load-extension=$EXT --new-window 'https://www.instagram.com/accounts/login/?hl=en' > /data/prsocial/work/chrome-onboard.log 2>&1 &
  else
    nohup chromium --user-data-dir="$UDD" --profile-directory=Default --no-sandbox --disable-dev-shm-usage --no-first-run --start-maximized --force-device-scale-factor=1.25 --new-window 'https://www.instagram.com/accounts/login/?hl=en' > /data/prsocial/work/chrome-onboard.log 2>&1 &
  fi
  echo chrome-started
else
  echo chrome-existing
fi
PASS=$(openssl rand -hex 8)
mkdir -p ~/.vnc
x11vnc -storepasswd "$PASS" ~/.vnc/passwd >/dev/null 2>&1
pkill -x x11vnc 2>/dev/null || true
pkill -f 'websockify.*6100' 2>/dev/null || true
sleep 1
nohup x11vnc -display :1 -rfbauth ~/.vnc/passwd -forever -shared -rfbport 5900 -quiet > /data/prsocial/work/x11vnc.log 2>&1 &
sleep 2
nohup websockify --web=/usr/share/novnc 6100 localhost:5900 > /data/prsocial/work/websockify.log 2>&1 &
sleep 2
echo "VNCPASS=$PASS"
echo READY`;

const DETECT_SCRIPT = `python3 - <<'PYEOF'
import json, os, re, subprocess, time
def run(args, timeout=45):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env={**os.environ, 'DISPLAY': ':1'}).stdout or ''
    except Exception:
        return ''
def parse_json(text):
    for line in reversed((text or '').strip().splitlines()):
        try:
            value = json.loads(line)
            if isinstance(value, dict):
                return value
        except Exception:
            continue
    return {}
claimed = set(json.loads(os.environ.get('CLAIMED', '[]')))
profiles = []
for _attempt in range(6):
    profiles = (parse_json(run(['opencli', 'profile', 'list'])).get('data') or {}).get('profiles', [])
    if any(p.get('connected') and str(p.get('contextId') or '') not in claimed and p.get('contextId') for p in profiles):
        break
    time.sleep(4)
reserved = {'explore','reels','direct','notifications','accounts','tv','p','login','signup','help','legal','about','stories','popular','topics','web'}
results = []
for prof in profiles:
    ctx = str(prof.get('contextId') or '')
    if not ctx or ctx in claimed or not prof.get('connected'):
        continue
    sess = 'probe-' + ctx
    run(['opencli', '--profile', ctx, 'browser', 'open', 'https://www.instagram.com/', '--session', sess])
    time.sleep(4)
    state_out = run(['opencli', '--profile', ctx, 'browser', 'state', '--session', sess])
    state_data = parse_json(state_out)
    snap = ((state_data.get('data') or {}).get('snapshot') or '') if isinstance(state_data.get('data'), dict) else ''
    haystack = snap or state_out
    username = ''
    lines = haystack.splitlines()
    for i, line in enumerate(lines):
        if '/direct/inbox/' in line:
            end = i + 40
            for j in range(i + 1, min(end, len(lines))):
                if '/notifications/' in lines[j]:
                    end = j
                    break
            for follow in lines[i:end]:
                m = re.search(r'href=/([A-Za-z0-9._]+)/ role=link', follow)
                if m and m.group(1) not in reserved:
                    username = m.group(1)
                    break
            break
    results.append({'contextId': ctx, 'username': username, 'suspended': '/accounts/suspended/' in haystack})
print(json.dumps({'candidates': results}))
PYEOF`;

async function publishPort(key: string, machine: MachineRow, sessionId: number) {
  await ibFetch(key, "DELETE", `/v1/machines/${machine.machine_id}/ports/${PORT}`).catch(() => null);
  const { status, json } = await ibFetch(key, "POST", `/v1/machines/${machine.machine_id}/ports`, {
    port: PORT,
    access: "private",
    protocol: "http",
    name: `onboarding-${sessionId}`,
  });
  if (status !== 200 && status !== 201) {
    throw new Error(`publish port HTTP ${status}: ${JSON.stringify(json).slice(0, 300)}`);
  }
  const url = String(json.url || "").replace(/\/$/, "");
  const token = String(json.token || "");
  if (!url || !token) throw new Error(`publish port response missing url/token: ${JSON.stringify(json).slice(0, 300)}`);
  return `${url}/vnc.html?resize=scale&autoconnect=true&_token=${token}`;
}

async function unpublishPort(key: string, machineId: string) {
  await ibFetch(key, "DELETE", `/v1/machines/${machineId}/ports/${PORT}`).catch(() => null);
}

async function cleanupVnc(
  key: string,
  machineId: string,
  userDataDir?: string,
  removeProfile = false,
  keepPortAndVnc = false
) {
  if (!keepPortAndVnc) await unpublishPort(key, machineId);
  const killBody = [
    "import os, signal, sys, time",
    "target = sys.argv[1] if len(sys.argv) > 1 else ''",
    "def matches(pid):",
    "    try:",
    "        args = open(f'/proc/{pid}/cmdline', 'rb').read().split(b'\\0')",
    "        return bool(target) and f'--user-data-dir={target}'.encode() in args",
    "    except OSError:",
    "        return False",
    "pids = [p for p in os.listdir('/proc') if p.isdigit() and matches(p)]",
    "for pid in pids:",
    "    try: os.kill(int(pid), signal.SIGTERM)",
    "    except OSError: pass",
    "time.sleep(2)",
    "for pid in pids:",
    "    try: os.kill(int(pid), signal.SIGKILL)",
    "    except OSError: pass",
  ].join("\n");
  const parts = [
    "export DISPLAY=:1",
    "if [ -f /data/prsocial/work/pre-onboard-display.txt ]; then set -- $(cat /data/prsocial/work/pre-onboard-display.txt); xrandr --output \"$1\" --mode \"$2\" >/dev/null 2>&1 || true; rm -f /data/prsocial/work/pre-onboard-display.txt; fi",
  ];
  if (!keepPortAndVnc) {
    parts.push("pkill -x x11vnc 2>/dev/null || true");
    parts.push("pkill -f '[w]ebsockify.*6100' 2>/dev/null || true");
  }
  if (removeProfile && userDataDir) {
    parts.push(`python3 - ${shQuote(userDataDir)} <<'PYEOF'\n${killBody}\nPYEOF`);
    parts.push("sleep 2");
    parts.push(`rm -rf -- ${shQuote(userDataDir)}`);
  }
  await execVm(key, machineId, parts.join("\n"), 60).catch(() => "");
}

function loadSession(id: number): SessionRow | undefined {
  return db().prepare("SELECT * FROM onboarding_sessions WHERE id = ?").get(id) as SessionRow | undefined;
}

function owns(session: SessionRow, user: SessionUser): boolean {
  return user.role === "admin" || session.employee_id === user.id;
}

async function expireIfNeeded(session: SessionRow): Promise<boolean> {
  if (!["pending", "active"].includes(session.status)) return false;
  if (session.expires_at > new Date().toISOString().slice(0, 19).replace("T", " ")) return false;
  db().prepare("UPDATE onboarding_sessions SET status = 'expired' WHERE id = ?").run(session.id);
  const machine = db().prepare("SELECT * FROM machines WHERE slug = ?").get(session.vm_slug) as MachineRow | undefined;
  if (machine) {
    const otherActive = db()
      .prepare(
        "SELECT COUNT(*) AS c FROM onboarding_sessions WHERE vm_slug = ? AND id <> ? AND status IN ('pending','active') AND expires_at > datetime('now')"
      )
      .get(session.vm_slug, session.id) as { c: number };
    await cleanupVnc(machineKey(machine), machine.machine_id, session.user_data_dir, true, otherActive.c > 0).catch(
      () => ""
    );
  }
  return true;
}

async function runDetection(session: SessionRow) {
  const machine = db().prepare("SELECT * FROM machines WHERE slug = ?").get(session.vm_slug) as MachineRow;
  const key = machineKey(machine);
  const claimed = (
    db()
      .prepare("SELECT opencli_context_id FROM accounts WHERE vm_slug = ? AND opencli_context_id <> ''")
      .all(session.vm_slug) as Array<{ opencli_context_id: string }>
  ).map((row) => row.opencli_context_id);
  try {
    const known = JSON.parse(session.known_contexts || "[]") as string[];
    for (const ctx of known) if (!claimed.includes(ctx)) claimed.push(ctx);
  } catch {
    /* ignore malformed snapshot */
  }
  const cmd = `CLAIMED=${shQuote(JSON.stringify(claimed))} ${DETECT_SCRIPT}`;
  const stdout = await execVm(key, machine.machine_id, cmd, 240);
  let parsed: { candidates?: Array<{ contextId: string; username: string; suspended: boolean }> } = {};
  for (const line of [...stdout.trim().split("\n")].reverse()) {
    try {
      const value = JSON.parse(line);
      if (value && Array.isArray(value.candidates)) {
        parsed = value;
        break;
      }
    } catch {
      /* keep scanning */
    }
  }
  const candidates = parsed.candidates || [];
  const chosen =
    candidates.find((c) => c.username && !c.suspended) || candidates[0] || null;
  db()
    .prepare("UPDATE onboarding_sessions SET context_id = ?, detected_username = ? WHERE id = ?")
    .run(chosen?.contextId || "", chosen?.username || "", session.id);
  return { candidates, chosen };
}

async function psLink(username: string): Promise<string> {
  const token = process.env.PRSOCIAL_API_TOKEN || "";
  if (!token) return "PRSOCIAL_API_TOKEN global belum diset; link manual diperlukan";
  const headers = { "User-Agent": PS_UA, Accept: "application/json" };
  const listRes = await fetch(
    `${PS_BASE}/accounts?${new URLSearchParams({ api_token: token, page: "1", limit: "100" })}`,
    { headers, signal: AbortSignal.timeout(15000), cache: "no-store" }
  );
  const list = (await listRes.json().catch(() => ({}))) as { accounts?: Array<{ username?: string }> };
  if ((list.accounts || []).some((a) => a.username === username)) return "";
  const addRes = await fetch(`${PS_BASE}/accounts/add?${new URLSearchParams({ api_token: token })}`, {
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json" },
    body: JSON.stringify({ platform: "instagram", usernames: [username] }),
    signal: AbortSignal.timeout(15000),
    cache: "no-store",
  });
  const added = (await addRes.json().catch(() => ({}))) as Record<string, unknown>;
  if ((added.taken as unknown[] | undefined)?.length) return "username sudah aktif di operator lain di pr.social";
  if (!added.ok) return `link pr.social gagal: ${JSON.stringify(added).slice(0, 200)}`;
  return "";
}

export async function POST(req: NextRequest) {
  const user = userFromRequest(req);
  if (!user) return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;
  const action = String(body.action || "start");

  if (action === "start") {
    const slug = String(body.vm || "").trim();
    const machine = db().prepare("SELECT * FROM machines WHERE slug = ?").get(slug) as MachineRow | undefined;
    if (!machine) return NextResponse.json({ error: "vm not found" }, { status: 404 });
    const freeDisk = (await getVmStats(db()))[slug]?.diskFreeGiB;
    if (freeDisk != null && freeDisk < MIN_FREE_GB) {
      return NextResponse.json(
        { error: `Disk VM ${slug} tersisa ${freeDisk} GB (minimum ${MIN_FREE_GB} GB)` },
        { status: 400 }
      );
    }
    // Expired sessions are cleaned up (profile dir + port + VNC) by the VM
    // controller tick; here we only ignore them via the expiry checks below.
    const mine = db()
      .prepare(
        "SELECT * FROM onboarding_sessions WHERE status IN ('pending','active') AND expires_at > datetime('now') AND employee_id IS ? ORDER BY id DESC LIMIT 1"
      )
      .get(user.role === "employee" ? user.id : null) as SessionRow | undefined;
    if (mine) {
      // Resume instead of dead-ending: the wizard closed but the session lives.
      return NextResponse.json({
        sessionId: mine.id,
        vm: mine.vm_slug,
        novncUrl: mine.token_url,
        vncPassword: mine.vnc_password,
        expiresAt: mine.expires_at,
        resumed: true,
      });
    }
    const vmBusy = db()
      .prepare(
        "SELECT id FROM onboarding_sessions WHERE status IN ('pending','active') AND expires_at > datetime('now') AND vm_slug = ? LIMIT 1"
      )
      .get(slug) as { id: number } | undefined;
    if (vmBusy) {
      return NextResponse.json({ error: `VM ${slug} sedang dipakai sesi onboarding lain` }, { status: 409 });
    }

    const employeeId = user.role === "employee" ? user.id : null;
    const base = (machine.profile_base || process.env.PROFILE_BASE_DIR || "/data/prsocial/profiles").replace(/\/+$/, "");
    const expiresAt = new Date(Date.now() + SESSION_MINUTES * 60000).toISOString().slice(0, 19).replace("T", " ");
    const session = db()
      .prepare(
        `INSERT INTO onboarding_sessions (employee_id, vm_slug, user_data_dir, status, expires_at)
         VALUES (?, ?, '', 'pending', ?) RETURNING *`
      )
      .get(employeeId, slug, expiresAt) as SessionRow;
    const userDataDir = `${base}/onboard-${session.id}`;
    db().prepare("UPDATE onboarding_sessions SET user_data_dir = ? WHERE id = ?").run(userDataDir, session.id);

    const key = machineKey(machine);
    try {
      await ensureRunning(machine);
      // Snapshot BEFORE launching the new profile: detection must only ever
      // consider contexts that appear after this moment.
      const listOut = await execVm(
        key,
        machine.machine_id,
        "export DISPLAY=:1; opencli daemon status 2>/dev/null | grep -q '\"running\":true' || opencli daemon restart >/dev/null 2>&1; sleep 3; opencli profile list 2>/dev/null | head -1",
        180
      ).catch(() => "");
      let knownContexts: string[] = [];
      try {
        const parsed = JSON.parse(listOut.trim().split("\n").pop() || "{}") as {
          data?: { profiles?: Array<{ contextId?: string }> };
        };
        knownContexts = (parsed.data?.profiles || []).map((p) => String(p.contextId || "")).filter(Boolean);
      } catch {
        /* detection will fall back to DB-claimed contexts only */
      }
      db()
        .prepare("UPDATE onboarding_sessions SET known_contexts = ? WHERE id = ?")
        .run(JSON.stringify(knownContexts), session.id);
      const prepareCmd = `cat > /data/prsocial/onboarding_prepare.sh <<'PREP_EOF'\n${PREPARE_SCRIPT}\nPREP_EOF\nchmod +x /data/prsocial/onboarding_prepare.sh\n/data/prsocial/onboarding_prepare.sh ${shQuote(userDataDir)}`;
      const stdout = await execVm(key, machine.machine_id, prepareCmd, 600);
      const pass = (stdout.match(/VNCPASS=(\S+)/) || [])[1] || "";
      if (!stdout.includes("READY")) {
        throw new Error(`prepare tidak READY: ${stdout.slice(-500)}`);
      }
      const novncUrl = await publishPort(key, machine, session.id);
      db()
        .prepare("UPDATE onboarding_sessions SET status = 'active', token_url = ?, vnc_password = ? WHERE id = ?")
        .run(novncUrl, pass, session.id);
      return NextResponse.json({
        sessionId: session.id,
        vm: slug,
        novncUrl,
        vncPassword: pass,
        expiresAt,
      });
    } catch (err) {
      db().prepare("UPDATE onboarding_sessions SET status = 'failed' WHERE id = ?").run(session.id);
      await cleanupVnc(key, machine.machine_id, userDataDir, true).catch(() => "");
      return NextResponse.json(
        { error: err instanceof Error ? err.message : "gagal menyiapkan sesi", sessionId: session.id },
        { status: 500 }
      );
    }
  }

  if (action === "current") {
    const row = db()
      .prepare(
        "SELECT * FROM onboarding_sessions WHERE status IN ('pending','active') AND expires_at > datetime('now') AND employee_id IS ? ORDER BY id DESC LIMIT 1"
      )
      .get(user.role === "employee" ? user.id : null) as SessionRow | undefined;
    return NextResponse.json({
      session: row
        ? {
            id: row.id,
            vm: row.vm_slug,
            novncUrl: row.token_url,
            vncPassword: row.vnc_password,
            expiresAt: row.expires_at,
          }
        : null,
    });
  }

  const sessionId = Number(body.sessionId || 0);
  const session = sessionId ? loadSession(sessionId) : undefined;
  if (!session) return NextResponse.json({ error: "session not found" }, { status: 404 });
  if (!owns(session, user)) return NextResponse.json({ error: "forbidden" }, { status: 403 });
  const machine = db().prepare("SELECT * FROM machines WHERE slug = ?").get(session.vm_slug) as MachineRow;
  const key = machineKey(machine);

  if (action === "cancel") {
    if (session.status === "pending" || session.status === "active") {
      db().prepare("UPDATE onboarding_sessions SET status = 'cancelled' WHERE id = ?").run(session.id);
      await cleanupVnc(key, machine.machine_id, session.user_data_dir, true).catch(() => "");
    }
    return NextResponse.json({ ok: true });
  }

  if (await expireIfNeeded(session)) {
    return NextResponse.json({ error: "sesi onboarding sudah kedaluwarsa, mulai lagi" }, { status: 410 });
  }
  if (!["pending", "active"].includes(session.status)) {
    return NextResponse.json({ error: `sesi sudah ${session.status}` }, { status: 400 });
  }

  if (action === "check") {
    try {
      const { candidates, chosen } = await runDetection(session);
      return NextResponse.json({
        sessionId: session.id,
        detectedUsername: chosen?.username || "",
        contextId: chosen?.contextId || "",
        suspended: Boolean(chosen?.suspended),
        candidates,
      });
    } catch (err) {
      return NextResponse.json(
        { error: err instanceof Error ? err.message : "deteksi gagal" },
        { status: 500 }
      );
    }
  }

  if (action === "confirm") {
    let { context_id: contextId, detected_username: username } = session;
    if (!username || !contextId) {
      const detected = await runDetection(session).catch(() => null);
      contextId = detected?.chosen?.contextId || "";
      username = detected?.chosen?.username || "";
      if (detected?.chosen?.suspended) {
        return NextResponse.json({ error: "akun terdeteksi suspended" }, { status: 400 });
      }
    }
    if (!username || !contextId) {
      return NextResponse.json({ error: "belum terdeteksi login, selesaikan login dulu" }, { status: 400 });
    }
    const employeeId = session.employee_id;
    const existing = db().prepare("SELECT id FROM accounts WHERE ig_username = ?").get(username) as
      | { id: number }
      | undefined;
    if (existing) {
      return NextResponse.json({ error: `@${username} sudah terdaftar` }, { status: 409 });
    }

    const account = db()
      .prepare(
        `INSERT INTO accounts (name, ig_username, api_token, worker_id, vm_slug, employee_id,
                               opencli_context_id, profile_path, profile_dir, onboarded, new_guard_done)
         VALUES (?, ?, '', ?, ?, ?, ?, ?, 'Default', 1, 0) RETURNING *`
      )
      .get(
        username,
        username,
        `${session.vm_slug}-${username}`,
        session.vm_slug,
        employeeId,
        contextId,
        session.user_data_dir
      ) as Record<string, unknown>;

    const warning = await psLink(username).catch((e) => String(e).slice(0, 300));
    const job = db()
      .prepare(
        `INSERT INTO jobs (account_id, worker_id, service_id, action, target_count, unlimited, status)
         VALUES (?, ?, 2, 'like', 1, 0, 'queued') RETURNING *`
      )
      .get(account.id, `${session.vm_slug}-${username}`) as Record<string, unknown>;
    db()
      .prepare("UPDATE onboarding_sessions SET status = 'completed', account_id = ? WHERE id = ?")
      .run(account.id, session.id);
    addEvent({
      accountId: Number(account.id),
      workerId: `${session.vm_slug}-${username}`,
      jobId: Number(job.id),
      message: `Onboarding selesai: @${username} ter-bind ke ${session.vm_slug} (${contextId}); like konfirmasi #${job.id} dibuat`,
    });

    await cleanupVnc(key, machine.machine_id, session.user_data_dir, false).catch(() => "");
    await execVm(
      key,
      machine.machine_id,
      `/data/prsocial/start_worker.sh ${shQuote(username)} ${shQuote(username)} ${shQuote(`${session.vm_slug}-${username}`)} ${shQuote(session.user_data_dir)} 'Default' ${shQuote(contextId)}`,
      120
    ).catch(() => "");

    return NextResponse.json({ account, job, warning: warning || null });
  }

  return NextResponse.json({ error: "action must be start|check|confirm|cancel" }, { status: 400 });
}
