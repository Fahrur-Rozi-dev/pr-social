import { NextRequest, NextResponse } from "next/server";
import { userFromRequest } from "@/lib/auth";
import { addEvent, db, publicAccount, type AccountRow, type MachineRow } from "@/lib/db";

const MAX_ACCOUNTS_PER_EMPLOYEE = 20;
const MAX_ACCOUNTS_PER_VM = 20;

export async function GET(req: NextRequest) {
  const user = userFromRequest(req);
  if (!user) return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  const rows =
    user.role === "employee"
      ? (db().prepare("SELECT * FROM accounts WHERE employee_id = ? ORDER BY id").all(user.id) as AccountRow[])
      : (db().prepare("SELECT * FROM accounts ORDER BY id").all() as AccountRow[]);
  return NextResponse.json({ accounts: rows.map(publicAccount) });
}

export async function POST(req: NextRequest) {
  const user = userFromRequest(req);
  if (!user) return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;

  const name = String(body.name || "").trim();
  const igUsername = String(body.ig_username || body.igUsername || name).trim().replace(/^@/, "");
  const apiToken = String(body.api_token || body.apiToken || "").trim();
  const vmSlug = String(body.vm || body.vm_slug || body.vmSlug || "").trim();
  const chromeProfile = String(body.chrome_profile || body.chromeProfile || "").trim();
  const contextId = String(body.opencli_context_id || body.opencliContextId || "").trim();
  const profileDir = String(body.profile_dir || body.profileDir || "Default").trim() || "Default";
  const status = String(body.status || "").trim();

  if (!name || !vmSlug || !chromeProfile) {
    return NextResponse.json({ error: "name, vm and chrome_profile are required" }, { status: 400 });
  }
  if (!/^[A-Za-z0-9._-]+$/.test(chromeProfile)) {
    return NextResponse.json(
      { error: "chrome_profile must be a simple folder name (letters, digits, . _ -)" },
      { status: 400 }
    );
  }

  const machine = db().prepare("SELECT * FROM machines WHERE slug = ?").get(vmSlug) as
    | MachineRow
    | undefined;
  if (!machine) {
    return NextResponse.json({ error: `vm not found: ${vmSlug}` }, { status: 404 });
  }

  const baseDir = (
    machine.profile_base ||
    process.env.PROFILE_BASE_DIR ||
    "/data/prsocial/profiles"
  ).replace(/\/+$/, "");
  const profilePath = `${baseDir}/${chromeProfile}`;
  const workerId =
    String(body.worker_id || body.workerId || "").trim() || `${machine.slug}-${name}`;

  const existing = db().prepare("SELECT * FROM accounts WHERE name = ?").get(name) as
    | AccountRow
    | undefined;

  // Employees always own what they create and can only touch their own rows.
  let employeeId: number | null =
    user.role === "employee" ? user.id : existing?.employee_id ?? null;
  if (user.role === "employee") {
    if (existing && existing.employee_id !== user.id) {
      return NextResponse.json({ error: "account milik karyawan lain" }, { status: 403 });
    }
  } else if (body.employee_id != null && body.employee_id !== "") {
    employeeId = Number(body.employee_id) || null;
  }

  if (!existing) {
    const vmCount = (
      db().prepare("SELECT COUNT(*) AS c FROM accounts WHERE vm_slug = ?").get(vmSlug) as { c: number }
    ).c;
    if (vmCount >= MAX_ACCOUNTS_PER_VM) {
      return NextResponse.json(
        { error: `VM ${vmSlug} penuh (${vmCount}/${MAX_ACCOUNTS_PER_VM})` },
        { status: 400 }
      );
    }
    if (employeeId) {
      const empCount = (
        db().prepare("SELECT COUNT(*) AS c FROM accounts WHERE employee_id = ?").get(employeeId) as { c: number }
      ).c;
      if (empCount >= MAX_ACCOUNTS_PER_EMPLOYEE) {
        return NextResponse.json(
          { error: `Batas ${MAX_ACCOUNTS_PER_EMPLOYEE} akun per karyawan tercapai` },
          { status: 400 }
        );
      }
    }
  }

  if (existing) {
    const updated = db()
      .prepare(
        `UPDATE accounts
         SET ig_username=@ig_username, api_token=CASE WHEN @api_token <> '' THEN @api_token ELSE api_token END,
             worker_id=@worker_id, vm_slug=@vm_slug, employee_id=@employee_id,
             opencli_context_id=@opencli_context_id,
             profile_path=@profile_path, profile_dir=@profile_dir,
             status=CASE WHEN @status <> '' THEN @status ELSE status END,
             updated_at=CURRENT_TIMESTAMP
         WHERE name=@name RETURNING *`
      )
      .get({
        name,
        ig_username: igUsername,
        api_token: apiToken,
        worker_id: workerId,
        vm_slug: vmSlug,
        employee_id: employeeId,
        opencli_context_id: contextId,
        profile_path: profilePath,
        profile_dir: profileDir,
        status,
      }) as AccountRow;
    addEvent({ accountId: updated.id, message: `Account ${name} updated` });
    return NextResponse.json({ account: publicAccount(updated) });
  }

  const created = db()
    .prepare(
      `INSERT INTO accounts (name, ig_username, api_token, worker_id, vm_slug, employee_id, opencli_context_id, profile_path, profile_dir, new_guard_done)
       VALUES (@name, @ig_username, @api_token, @worker_id, @vm_slug, @employee_id, @opencli_context_id, @profile_path, @profile_dir, 0)
       RETURNING *`
    )
    .get({
      name,
      ig_username: igUsername,
      api_token: apiToken,
      worker_id: workerId,
      vm_slug: vmSlug,
      employee_id: employeeId,
      opencli_context_id: contextId,
      profile_path: profilePath,
      profile_dir: profileDir,
    }) as AccountRow;
  addEvent({ accountId: created.id, message: `Account ${name} created` });
  return NextResponse.json({ account: publicAccount(created) }, { status: 201 });
}

export async function DELETE(req: NextRequest) {
  const user = userFromRequest(req);
  if (!user) return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  const id = Number(new URL(req.url).searchParams.get("id") || 0);
  if (!id) return NextResponse.json({ error: "id is required" }, { status: 400 });
  const row = db().prepare("SELECT * FROM accounts WHERE id = ?").get(id) as AccountRow | undefined;
  if (!row) return NextResponse.json({ error: "account not found" }, { status: 404 });
  if (user.role === "employee" && row.employee_id !== user.id) {
    return NextResponse.json({ error: "forbidden" }, { status: 403 });
  }
  db().prepare("DELETE FROM accounts WHERE id = ?").run(id);
  addEvent({ message: `Account ${row.name} deleted` });
  return NextResponse.json({ ok: true });
}
