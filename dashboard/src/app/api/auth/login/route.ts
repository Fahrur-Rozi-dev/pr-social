import { NextRequest, NextResponse } from "next/server";
import {
  ADMIN_COOKIE,
  adminPassword,
  adminToken,
  createSession,
  findUser,
  verifyPassword,
} from "@/lib/auth";


function setSessionCookie(res: NextResponse, token: string) {
  res.cookies.set(ADMIN_COOKIE, token, {
    httpOnly: true,
    sameSite: "lax",
    path: "/",
    maxAge: 60 * 60 * 24 * 30,
    secure: process.env.NODE_ENV === "production",
  });
  return res;
}

export async function POST(req: NextRequest) {
  const body = (await req.json().catch(() => ({}))) as { username?: string; password?: string };
  const username = String(body.username || "").trim();
  const password = String(body.password || "");

  // Named dashboard user (admin-created employee, or a DB admin).
  if (username) {
    const user = findUser(username);
    if (!user || user.disabled || !verifyPassword(password, user.password_hash)) {
      return NextResponse.json({ error: "invalid credentials" }, { status: 401 });
    }
    return setSessionCookie(NextResponse.json({ ok: true, role: user.role }), createSession(user.id));
  }

  // Legacy master password (env admin) — no username needed.
  const expected = adminPassword();
  if (!expected) {
    return NextResponse.json(
      { error: "ADMIN_PASSWORD is not configured on the server" },
      { status: 500 }
    );
  }
  if (password !== expected) {
    return NextResponse.json({ error: "invalid password" }, { status: 401 });
  }
  return setSessionCookie(NextResponse.json({ ok: true, role: "admin" }), adminToken());
}
