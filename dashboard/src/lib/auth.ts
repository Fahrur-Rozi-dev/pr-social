import { cookies } from "next/headers";
import { NextResponse } from "next/server";

export const ADMIN_COOKIE = "prsocial_admin";

export function adminPassword(): string {
  return process.env.ADMIN_PASSWORD || "";
}

export function adminToken(): string {
  const secret = process.env.ADMIN_SESSION_SECRET || process.env.ADMIN_PASSWORD || "";
  // The token is only compared server-side; it is never sent to the worker.
  return secret ? `admin-${secret.length}-${secret}` : "";
}

export async function isAuthed(): Promise<boolean> {
  const token = adminToken();
  if (!adminPassword() || !token) return false;
  // Next.js 16: cookies() is async.
  return (await cookies()).get(ADMIN_COOKIE)?.value === token;
}

export async function requireAdmin() {
  if (!(await isAuthed())) {
    return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  }
  return null;
}

export function workerToken(): string {
  return process.env.WORKER_SHARED_TOKEN || "";
}

export function requireWorker(req: Request) {
  const expected = workerToken();
  if (!expected) {
    return NextResponse.json(
      { error: "WORKER_SHARED_TOKEN is not configured on the server" },
      { status: 500 }
    );
  }
  const got =
    req.headers.get("x-worker-token") ||
    req.headers.get("authorization")?.replace(/^Bearer\s+/i, "") ||
    "";
  if (got !== expected) {
    return NextResponse.json({ error: "invalid worker token" }, { status: 401 });
  }
  return null;
}
