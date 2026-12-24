import { NextRequest, NextResponse } from "next/server";
import { hashPassword, requireAdmin } from "@/lib/auth";
import { addEvent, db } from "@/lib/db";

export async function POST(req: NextRequest) {
  const denied = await requireAdmin();
  if (denied) return denied;
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;
  const username = String(body.username || "").trim();
  const password = String(body.password || "");
  if (!/^[A-Za-z0-9._-]{3,32}$/.test(username)) {
    return NextResponse.json({ error: "username must be 3-32 chars: letters, digits, . _ -" }, { status: 400 });
  }
  if (password.length < 8) {
    return NextResponse.json({ error: "password must be at least 8 characters" }, { status: 400 });
  }
  try {
    const user = db()
      .prepare(
        `INSERT INTO users (username, password_hash, role) VALUES (?, ?, 'employee')
         RETURNING id, username, role, payout_destination, disabled, created_at`
      )
      .get(username, hashPassword(password));
    addEvent({ message: `Employee ${username} created` });
    return NextResponse.json({ user }, { status: 201 });
  } catch {
    return NextResponse.json({ error: "username already exists" }, { status: 409 });
  }
}

export async function PATCH(req: NextRequest) {
  const denied = await requireAdmin();
  if (denied) return denied;
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;
  const id = Number(body.id || 0);
  const action = String(body.action || "");
  if (!id || !["disable", "enable"].includes(action)) {
    return NextResponse.json({ error: "id and action disable|enable are required" }, { status: 400 });
  }
  const disabled = action === "disable" ? 1 : 0;
  db().prepare("UPDATE users SET disabled = ? WHERE id = ?").run(disabled, id);
  if (disabled) db().prepare("DELETE FROM sessions WHERE user_id = ?").run(id);
  const user = db()
    .prepare("SELECT id, username, role, payout_destination, disabled, created_at FROM users WHERE id = ?")
    .get(id);
  return NextResponse.json({ user });
}
