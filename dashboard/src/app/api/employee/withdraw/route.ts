import { NextRequest, NextResponse } from "next/server";
import { userFromRequest } from "@/lib/auth";
import { employeePayout, db, WITHDRAW_MIN, type UserRow } from "@/lib/db";

function round4(value: number) {
  return Math.round(value * 10000) / 10000;
}

function employeeOrDeny(req: NextRequest) {
  const user = userFromRequest(req);
  if (!user) return { deny: NextResponse.json({ error: "unauthorized" }, { status: 401 }) };
  if (user.role !== "employee") {
    return { deny: NextResponse.json({ error: "employee only" }, { status: 403 }) };
  }
  return { user };
}

export async function PATCH(req: NextRequest) {
  const { user, deny } = employeeOrDeny(req);
  if (deny) return deny;
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;
  const destination = String(body.destination || "").trim();
  db().prepare("UPDATE users SET payout_destination = ? WHERE id = ?").run(destination, user.id);
  return NextResponse.json({ ok: true });
}

export async function POST(req: NextRequest) {
  const { user, deny } = employeeOrDeny(req);
  if (deny) return deny;
  const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;

  const row = db().prepare("SELECT * FROM users WHERE id = ?").get(user.id) as UserRow | undefined;
  const destination = String(body.destination || row?.payout_destination || "").trim();
  if (!destination) {
    return NextResponse.json({ error: "destination is required" }, { status: 400 });
  }

  const payout = employeePayout(db(), user.id);
  const requested = body.amount == null ? payout.withdrawable : round4(Number(body.amount));
  if (!Number.isFinite(requested) || requested < WITHDRAW_MIN) {
    return NextResponse.json(
      { error: `minimum withdraw is $${WITHDRAW_MIN}` },
      { status: 400 }
    );
  }
  if (requested > payout.withdrawable + 1e-9) {
    return NextResponse.json(
      { error: `melebihi saldo bisa ditarik ($${payout.withdrawable})` },
      { status: 400 }
    );
  }

  if (destination !== (row?.payout_destination || "")) {
    db().prepare("UPDATE users SET payout_destination = ? WHERE id = ?").run(destination, user.id);
  }
  const request = db()
    .prepare(
      `INSERT INTO withdraw_requests (employee_id, amount, destination, status)
       VALUES (?, ?, ?, 'pending') RETURNING *`
    )
    .get(user.id, requested, destination);
  return NextResponse.json({ ok: true, request }, { status: 201 });
}
