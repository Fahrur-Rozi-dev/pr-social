import { createHash, randomBytes, scryptSync, timingSafeEqual } from "node:crypto";
import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { db, type UserRow } from "@/lib/db";

export const ADMIN_COOKIE = "prsocial_admin";

export type SessionUser = { id: number; username: string; role: string };

const LEGACY_ADMIN: SessionUser = { id: 0, username: "admin", role: "admin" };

export function adminPassword(): string {
  return process.env.ADMIN_PASSWORD || "";
}

export function adminToken(): string {
  const secret = process.env.ADMIN_SESSION_SECRET || process.env.ADMIN_PASSWORD || "";
  // The token is only compared server-side; it is never sent to the worker.
  return secret ? `admin-${secret.length}-${secret}` : "";
}

export function hashPassword(password: string): string {
  const salt = randomBytes(16).toString("hex");
  const hash = scryptSync(password, salt, 64).toString("hex");
  return `${salt}:${hash}`;
}

export function verifyPassword(password: string, stored: string): boolean {
  const [salt, hash] = stored.split(":");
  if (!salt || !hash) return false;
  const candidate = scryptSync(password, salt, 64);
  const expected = Buffer.from(hash, "hex");
  return candidate.length === expected.length && timingSafeEqual(candidate, expected);
}

function tokenHash(token: string): string {
  return createHash("sha256").update(token).digest("hex");
}

/** Create a DB session for a dashboard user and return the raw token. */
export function createSession(userId: number): string {
  const token = randomBytes(32).toString("hex");
  const expires = new Date(Date.now() + 30 * 86400000).toISOString().slice(0, 19).replace("T", " ");
  db()
    .prepare("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)")
    .run(tokenHash(token), userId, expires);
  return token;
}

export function userByToken(token: string): SessionUser | null {
  if (!token) return null;
  const legacy = adminToken();
  if (legacy && token === legacy) return LEGACY_ADMIN;
  const row = db()
    .prepare(
      `SELECT u.id, u.username, u.role FROM sessions s
       JOIN users u ON u.id = s.user_id
       WHERE s.token_hash = ? AND s.expires_at > datetime('now') AND u.disabled = 0`
    )
    .get(tokenHash(token)) as SessionUser | undefined;
  return row ?? null;
}

function cookieFromHeader(header: string | null, name: string): string {
  if (!header) return "";
  for (const part of header.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === name) return rest.join("=");
  }
  return "";
}

export function userFromRequest(req: Request): SessionUser | null {
  return userByToken(cookieFromHeader(req.headers.get("cookie"), ADMIN_COOKIE));
}

/** For route handlers that receive the request; returns a 401 response or null. */
export function requireUser(req: Request): NextResponse | SessionUser {
  const user = userFromRequest(req);
  if (!user) return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  return user;
}

export async function currentUser(): Promise<SessionUser | null> {
  return userByToken((await cookies()).get(ADMIN_COOKIE)?.value || "");
}

export async function isAuthed(): Promise<boolean> {
  const user = await currentUser();
  return Boolean(user && user.role === "admin");
}

export async function requireAdmin() {
  if (!(await isAuthed())) {
    return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  }
  return null;
}

export function findUser(username: string): UserRow | undefined {
  return db().prepare("SELECT * FROM users WHERE username = ?").get(username) as UserRow | undefined;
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
