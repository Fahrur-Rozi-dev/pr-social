#!/usr/bin/env python3
"""Suspend an Instabox VM while every account on it is cooling down >7 min,
then resume it shortly before the earliest cooldown ends.

Runs on the dashboard host (EC2): the VM itself cannot do this while suspended.
Env: INSTABOX_API_KEY, MACHINE_ID, WORKER_IDS (comma separated),
     DATABASE_PATH, COOLDOWN_THRESHOLD_SECONDS=420, WAKE_BEFORE_SECONDS=120.
"""
from __future__ import annotations

import json
import os
import shlex
import sqlite3
import sys
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

API_BASE = "https://api.instabox.sh"
THRESHOLD = float(os.getenv("COOLDOWN_THRESHOLD_SECONDS", "420"))
WAKE_BEFORE = float(os.getenv("WAKE_BEFORE_SECONDS", "120"))
DB_PATH = os.getenv("DATABASE_PATH", "/home/ec2-user/prsocial-dashboard/data/prsocial.db")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def decide(
    machine_state: str,
    active_job: bool,
    cooldowns: list[datetime | None],
    now: datetime,
) -> str:
    """Return 'suspend', 'resume' or 'idle'."""
    parsed = [c for c in cooldowns if c is not None]
    all_cooling = bool(cooldowns) and len(parsed) == len(cooldowns) and all(c > now for c in parsed)
    if machine_state == "running" and all_cooling:
        if (min(parsed) - now).total_seconds() > THRESHOLD:
            return "suspend"
        return "idle"
    if machine_state == "suspended" and active_job:
        if not all_cooling:
            # Cooldown expired or unknown: the worker needs the VM back.
            return "resume"
        if (min(parsed) - now).total_seconds() <= WAKE_BEFORE:
            return "resume"
    return "idle"


def api(method: str, path: str, key: str, body: dict | None = None, timeout: int = 60) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"X-API-Key": key, "Idempotency-Key": str(uuid.uuid4())}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API_BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {"error": exc.read().decode()[:500]}
    except OSError as exc:
        return 0, {"error": str(exc)[:500]}


def worker_ids_for_machine(machine: str) -> list[str]:
    """Worker ids bound to this VM, read from the dashboard's account registry."""
    if not os.path.exists(DB_PATH):
        return []
    try:
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            row = con.execute(
                "SELECT slug FROM machines WHERE machine_id = ?", (machine,)
            ).fetchone()
            if not row:
                return []
            rows = con.execute(
                "SELECT worker_id FROM accounts "
                "WHERE vm_slug = ? AND status = 'active' "
                "AND worker_id IS NOT NULL AND worker_id <> ''",
                (row[0],),
            ).fetchall()
        finally:
            con.close()
        return [str(row[0]) for row in rows]
    except sqlite3.Error:
        return []


def vm_accounts(machine: str) -> list[dict[str, str]]:
    if not os.path.exists(DB_PATH):
        return []
    try:
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            row = con.execute(
                "SELECT slug FROM machines WHERE machine_id = ?", (machine,)
            ).fetchone()
            if not row:
                return []
            rows = con.execute(
                "SELECT name, ig_username, worker_id, profile_path, profile_dir, opencli_context_id "
                "FROM accounts WHERE vm_slug = ? AND status = 'active' "
                "AND worker_id IS NOT NULL AND worker_id <> '' "
                "AND opencli_context_id <> '' ORDER BY id",
                (row[0],),
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    keys = ("name", "ig_username", "worker_id", "profile_path", "profile_dir", "opencli_context_id")
    return [dict(zip(keys, row)) for row in rows]


def suspended_worker_ids(machine: str) -> list[str]:
    if not os.path.exists(DB_PATH):
        return []
    try:
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            row = con.execute(
                "SELECT slug FROM machines WHERE machine_id = ?", (machine,)
            ).fetchone()
            if not row:
                return []
            rows = con.execute(
                "SELECT worker_id FROM accounts "
                "WHERE vm_slug = ? AND status = 'suspended' "
                "AND worker_id IS NOT NULL AND worker_id <> ''",
                (row[0],),
            ).fetchall()
        finally:
            con.close()
        return [str(row[0]) for row in rows]
    except sqlite3.Error:
        return []


def stop_suspended_workers(machine: str, key: str) -> None:
    """Kill worker processes whose account was marked suspended (detection #2)."""
    worker_ids = suspended_worker_ids(machine)
    if not worker_ids:
        return
    wanted = json.dumps(sorted(set(worker_ids)))
    cmd = (
        "python3 - <<'PY'\n"
        "import json, os, signal\n"
        f"WANTED = set(json.loads({wanted!r}))\n"
        "for pid in os.listdir('/proc'):\n"
        "    if not pid.isdigit():\n"
        "        continue\n"
        "    try:\n"
        "        cmdline = open(f'/proc/{pid}/cmdline', 'rb').read().split(b'\\0')\n"
        "        if not any(b'worker.main' in c for c in cmdline):\n"
        "            continue\n"
        "        env = dict(x.split(b'=', 1) for x in open(f'/proc/{pid}/environ', 'rb').read().split(b'\\0') if b'=' in x)\n"
        "        wid = env.get(b'WORKER_ID', b'').decode()\n"
        "        if wid in WANTED:\n"
        "            os.kill(int(pid), signal.SIGCONT)\n"
        "            os.kill(int(pid), signal.SIGTERM)\n"
        "            print('stopped suspended worker', pid, wid)\n"
        "    except OSError:\n"
        "        pass\n"
        "PY"
    )
    status, body = api(
        "POST",
        f"/v1/machines/{machine}/exec",
        key,
        {"cmd": cmd, "timeoutSeconds": 120},
        timeout=150,
    )
    if status not in (200, 201, 202):
        print(f"stop_suspended_workers failed: HTTP {status} {json.dumps(body)[:200]}")


def rotation_rows(slug: str) -> list[dict]:
    """Active accounts on a VM with their pending jobs and action cooldowns."""
    if not os.path.exists(DB_PATH):
        return []
    try:
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            accounts = con.execute(
                "SELECT id, name, ig_username, worker_id, profile_path, profile_dir, opencli_context_id "
                "FROM accounts WHERE vm_slug = ? AND status = 'active' "
                "AND worker_id IS NOT NULL AND worker_id <> '' AND opencli_context_id <> '' ORDER BY id",
                (slug,),
            ).fetchall()
            if not accounts:
                return []
            ids = [row[0] for row in accounts]
            marks = ",".join("?" for _ in ids)
            jobs: dict[int, list[dict]] = {}
            for account_id, status, action, created_at in con.execute(
                f"SELECT account_id, status, action, created_at FROM jobs "
                f"WHERE account_id IN ({marks}) AND status IN ('queued', 'running', 'waiting')",
                ids,
            ):
                jobs.setdefault(int(account_id), []).append(
                    {"status": status, "action": action, "created_at": created_at or ""}
                )
            cooldowns = {
                str(wid): (parse_ts(follow), parse_ts(like))
                for wid, follow, like in con.execute(
                    f"SELECT id, follow_cooldown_until, like_cooldown_until FROM workers WHERE id IN ({marks})",
                    [row[3] for row in accounts],
                )
            }
        finally:
            con.close()
    except sqlite3.Error:
        return []
    rows = []
    for account_id, name, ig, worker_id, profile_path, profile_dir, context_id in accounts:
        follow_until, like_until = cooldowns.get(str(worker_id), (None, None))
        rows.append(
            {
                "account_id": int(account_id),
                "name": name,
                "ig_username": ig,
                "worker_id": worker_id,
                "profile_path": profile_path,
                "profile_dir": profile_dir,
                "opencli_context_id": context_id,
                "follow_until": follow_until,
                "like_until": like_until,
                "jobs": jobs.get(int(account_id), []),
            }
        )
    return rows


def pick_desired_workers(rows: list[dict], now: datetime, limit: int = 20) -> list[str]:
    """Top-N workers with a runnable job: running first, then oldest queued."""
    scored = []
    for row in rows:
        ready = []
        for job in row["jobs"]:
            until = row["follow_until"] if job["action"] == "follow" else row["like_until"]
            if until is not None and until > now:
                continue
            ready.append(job)
        if not ready:
            continue
        tier = 0 if any(j["status"] in ("running", "waiting") for j in ready) else 1
        oldest = min(j["created_at"] or "" for j in ready)
        scored.append(((tier, oldest, int(row["account_id"])), row["worker_id"]))
    scored.sort(key=lambda item: item[0])
    return [worker_id for _, worker_id in scored[:limit]]


def stop_non_desired_workers(machine: str, key: str, rows: list[dict], desired: set[str]) -> None:
    """Free slots: stop workers with no runnable job (close tab / instance)."""
    stops = [
        {
            "worker_id": row["worker_id"],
            "context_id": row["opencli_context_id"],
            "user_data_dir": row["profile_path"],
            "dedicated": "onboard-" in str(row["profile_path"]),
        }
        for row in rows
        if row["worker_id"] not in desired
    ]
    if not stops:
        return
    script = (
        "import json, os, signal, subprocess, time\n"
        "data = json.loads(os.environ['STOPS'])\n"
        "stop_ids = {d['worker_id'] for d in data}\n"
        "dedicated = {d['user_data_dir'] for d in data if d['dedicated']}\n"
        "env = {**os.environ, 'DISPLAY': ':1'}\n"
        "for d in data:\n"
        "    if not d['dedicated'] and d['context_id']:\n"
        "        try:\n"
        "            subprocess.run(['opencli', '--profile', d['context_id'], 'browser', 'close', '--session', 'api-' + d['context_id']], capture_output=True, timeout=20, env=env)\n"
        "        except Exception:\n"
        "            pass\n"
        "pids = []\n"
        "for pid in os.listdir('/proc'):\n"
        "    if not pid.isdigit():\n"
        "        continue\n"
        "    try:\n"
        "        args = open(f'/proc/{pid}/cmdline', 'rb').read().split(b'\\0')\n"
        "        envmap = dict(x.split(b'=', 1) for x in open(f'/proc/{pid}/environ', 'rb').read().split(b'\\0') if b'=' in x)\n"
        "        wid = envmap.get(b'WORKER_ID', b'').decode()\n"
        "        if wid in stop_ids or any(f'--user-data-dir={d}'.encode() in args for d in dedicated):\n"
        "            pids.append(pid)\n"
        "    except OSError:\n"
        "        pass\n"
        "for pid in pids:\n"
        "    try: os.kill(int(pid), signal.SIGTERM)\n"
        "    except OSError: pass\n"
        "time.sleep(2)\n"
        "for pid in pids:\n"
        "    try: os.kill(int(pid), signal.SIGKILL)\n"
        "    except OSError: pass\n"
        "print('stopped', sorted(stop_ids))\n"
    )
    cmd = f"STOPS={shlex.quote(json.dumps(stops))} python3 - <<'PYEOF'\n{script}PYEOF"
    status, body = api(
        "POST",
        f"/v1/machines/{machine}/exec",
        key,
        {"cmd": cmd, "timeoutSeconds": 180},
        timeout=200,
    )
    if status not in (200, 201, 202):
        print(f"stop_non_desired failed: HTTP {status} {json.dumps(body)[:200]}")
    else:
        print(f"rotation: released {len(stops)} worker(s) on {machine}")


def idle_close_browsers(machine: str, key: str) -> None:
    """No desired workers: kill Chrome entirely so an idle VM costs no RAM.
    Workers relaunched later reopen their browser via ensure_chrome."""
    script = (
        "import os, signal, time\n"
        "pids = []\n"
        "for pid in os.listdir('/proc'):\n"
        "    if not pid.isdigit():\n"
        "        continue\n"
        "    try:\n"
        "        args = open(f'/proc/{pid}/cmdline', 'rb').read().split(b'\\0')\n"
        "        if not args or b'chrom' not in args[0].lower():\n"
        "            continue\n"
        "        if any(a.startswith(b'--type=') for a in args):\n"
        "            continue\n"
        "        pids.append(pid)\n"
        "    except OSError:\n"
        "        pass\n"
        "for pid in pids:\n"
        "    try: os.kill(int(pid), signal.SIGTERM)\n"
        "    except OSError: pass\n"
        "time.sleep(2)\n"
        "for pid in pids:\n"
        "    try: os.kill(int(pid), signal.SIGKILL)\n"
        "    except OSError: pass\n"
        "print('closed browsers', pids)\n"
    )
    cmd = f"python3 - <<'PYEOF'\n{script}PYEOF"
    status, body = api(
        "POST",
        f"/v1/machines/{machine}/exec",
        key,
        {"cmd": cmd, "timeoutSeconds": 120},
        timeout=150,
    )
    if status not in (200, 201, 202):
        print(f"idle_close_browsers failed: HTTP {status} {json.dumps(body)[:200]}")
    else:
        print(f"idle_close_browsers on {machine}")


def ensure_workers(machine: str, key: str, accounts: list[dict] | None = None) -> None:
    """Start one worker per bound account; start_worker.sh is idempotent and caps."""
    if accounts is None:
        accounts = vm_accounts(machine)
    if not accounts:
        return
    lines = []
    for account in accounts:
        args = [
            "/data/prsocial/start_worker.sh",
            account["name"],
            account["ig_username"],
            account["worker_id"],
            account["profile_path"],
            account["profile_dir"],
            account["opencli_context_id"],
        ]
        lines.append(" ".join(shlex.quote(arg) for arg in args))
    status, body = api(
        "POST",
        f"/v1/machines/{machine}/exec",
        key,
        {"cmd": "\n".join(lines), "timeoutSeconds": 180},
        timeout=200,
    )
    if status not in (200, 201, 202):
        print(f"ensure_workers failed: HTTP {status} {json.dumps(body)[:200]}")
    else:
        print(f"ensure_workers: {len(accounts)} account(s) checked")


def read_state(worker_ids: list[str]) -> tuple[list[datetime | None], bool]:
    if not worker_ids or not os.path.exists(DB_PATH):
        return [], False
    marks = ",".join("?" for _ in worker_ids)
    con = sqlite3.connect(DB_PATH, timeout=10)
    try:
        rows = con.execute(
            f"SELECT id, cooldown_until, follow_cooldown_until, like_cooldown_until "
            f"FROM workers WHERE id IN ({marks})",
            worker_ids,
        ).fetchall()
        pending_rows = con.execute(
            f"SELECT DISTINCT worker_id, action FROM jobs "
            f"WHERE status IN ('queued', 'running', 'waiting') AND worker_id IN ({marks})",
            worker_ids,
        ).fetchall()
        active = con.execute(
            f"SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'running', 'waiting') "
            f"AND worker_id IN ({marks})",
            worker_ids,
        ).fetchone()[0]
    finally:
        con.close()
    now = utcnow()
    pending: dict[str, set[str]] = {}
    for worker_id, action in pending_rows:
        pending.setdefault(str(worker_id), set()).add(str(action))
    by_id: dict[str, datetime | None] = {}
    for worker_id, legacy, follow, like in rows:
        worker_id = str(worker_id)
        columns = {"follow": parse_ts(follow), "like": parse_ts(like)}
        has_action_data = columns["follow"] is not None or columns["like"] is not None
        actions = pending.get(worker_id) or set()
        if not actions:
            # Nothing runnable (no jobs or all paused): the VM may sleep. New
            # or resumed jobs set active=True and wake it again.
            by_id[worker_id] = now + timedelta(days=365)
            continue
        waits: list[datetime] = []
        blocked = bool(actions)
        for action in actions:
            until = columns.get(action)
            if until is None and not has_action_data:
                until = parse_ts(legacy)
            if until is None or until <= now:
                blocked = False
                break
            waits.append(until)
        by_id[worker_id] = min(waits) if blocked and waits else None
    # A missing worker row counts as "not cooling": never suspend on partial info.
    return [by_id.get(worker_id) for worker_id in worker_ids], bool(active)


def read_meta() -> dict[str, str]:
    if not os.path.exists(DB_PATH):
        return {}
    try:
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            rows = con.execute("SELECT key, value FROM meta").fetchall()
        finally:
            con.close()
        return {str(key): str(value) for key, value in rows}
    except sqlite3.Error:
        return {}


def add_event(message: str, level: str = "info") -> None:
    try:
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            con.execute(
                "INSERT INTO events (worker_id, level, message) VALUES ('vm-controller', ?, ?)",
                (level, message),
            )
            con.commit()
        finally:
            con.close()
    except sqlite3.Error:
        pass


def set_meta(values: dict[str, str]) -> None:
    if not os.path.exists(DB_PATH):
        return
    try:
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS meta ("
                "key TEXT PRIMARY KEY, value TEXT, "
                "updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            for key, value in values.items():
                con.execute(
                    "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP",
                    (key, value),
                )
            con.commit()
        finally:
            con.close()
    except sqlite3.Error:
        pass


def selftest() -> int:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    cases = [
        (("running", True, [now + timedelta(minutes=10)]), "suspend"),
        (("running", True, [now + timedelta(minutes=10), now + timedelta(minutes=8)]), "suspend"),
        (("running", True, [now + timedelta(minutes=10), now + timedelta(minutes=5)]), "idle"),
        (("running", True, [now + timedelta(minutes=5)]), "idle"),
        (("running", True, [now + timedelta(minutes=10), None]), "idle"),
        (("suspended", True, [now + timedelta(minutes=3)]), "idle"),
        (("suspended", True, [now + timedelta(seconds=90)]), "resume"),
        (("suspended", True, [now + timedelta(minutes=10)]), "idle"),
        (("suspended", True, []), "resume"),
        (("suspended", False, []), "idle"),
        (("suspended", True, [now - timedelta(minutes=1)]), "resume"),
    ]
    for args, expected in cases:
        got = decide(*args, now)
        assert got == expected, (args, got, expected)

    def row(aid, wid, jobs, follow_until=None, like_until=None):
        return {
            "account_id": aid,
            "worker_id": wid,
            "follow_until": follow_until,
            "like_until": like_until,
            "jobs": jobs,
        }

    def job(status, action, created):
        return {"status": status, "action": action, "created_at": created}

    rows = [
        row(1, "w-cooling", [job("running", "follow", "2026-01-01 00:00:00")], follow_until=now + timedelta(hours=2)),
        row(2, "w-ready", [job("queued", "follow", "2026-01-01 01:00:00")]),
        row(3, "w-nojob", []),
        row(4, "w-running", [job("running", "like", "2026-01-01 02:00:00")]),
        row(5, "w-like-ready", [job("queued", "like", "2026-01-01 03:00:00")], follow_until=now + timedelta(hours=2)),
    ]
    assert pick_desired_workers(rows, now) == ["w-running", "w-ready", "w-like-ready"], pick_desired_workers(rows, now)
    many = [row(i, f"w{i}", [job("queued", "follow", f"2026-01-01 00:{i:02d}:00")]) for i in range(25)]
    assert len(pick_desired_workers(many, now)) == 20
    assert pick_desired_workers(many, now)[0] == "w0"
    print("selftest ok")
    return 0


def machine_rows() -> list[dict[str, str]]:
    if not os.path.exists(DB_PATH):
        return []
    try:
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            rows = con.execute(
                "SELECT slug, name, machine_id, api_key FROM machines "
                "WHERE machine_id <> '' ORDER BY name"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    keys = ("slug", "name", "machine_id", "api_key")
    return [dict(zip(keys, row)) for row in rows]


def manage_machine(row: dict[str, str], fallback_key: str) -> int:
    machine = row["machine_id"]
    slug = row["slug"]
    key = row.get("api_key") or fallback_key
    if not key:
        print(f"machine={slug} skipped: no API key")
        return 0
    worker_ids = worker_ids_for_machine(machine)

    status, body = api("GET", f"/v1/machines/{machine}", key)
    state = str(body.get("state") or "")
    cooldowns, active_job = read_state(worker_ids)
    now = utcnow()
    manual_until = parse_ts(read_meta().get(f"vm_manual_until:{slug}"))
    manual = bool(manual_until and manual_until > now)
    action = "idle" if manual else decide(state, active_job, cooldowns, now)
    if action == "suspend" and has_active_onboarding(slug):
        action = "idle"  # never freeze a VM mid-onboarding
    parsed = [c for c in cooldowns if c is not None]
    all_cooling = bool(cooldowns) and len(parsed) == len(cooldowns) and all(c > now for c in parsed)
    # Paused-only workers use a far-future sentinel: they allow suspend but
    # must not schedule an automatic wake.
    real = [c for c in parsed if c < now + timedelta(days=300)]
    wake_at = (
        (min(real) - timedelta(seconds=WAKE_BEFORE)).isoformat()
        if not manual and state in ("suspended", "suspending") and all_cooling and real
        else ""
    )
    set_meta(
        {
            f"vm_state:{slug}": state,
            f"vm_state_at:{slug}": now.isoformat(),
            f"vm_wake_at:{slug}": wake_at,
        }
    )
    print(
        f"machine={slug}({machine}) state={state} active_job={active_job} "
        f"cooldowns={cooldowns} manual={manual} action={action}"
    )
    desired_accounts: list[dict] | None = None
    if state == "running":
        stop_suspended_workers(machine, key)
        rows = rotation_rows(slug)
        desired_ids = pick_desired_workers(rows, now)
        desired_accounts = [r for r in rows if r["worker_id"] in set(desired_ids)]
        stop_non_desired_workers(machine, key, rows, set(desired_ids))
        print(f"rotation desired={len(desired_ids)}/{len(rows)} on {slug}")
        if not desired_ids and not manual and not has_active_onboarding(slug):
            idle_close_browsers(machine, key)
    if action == "idle":
        if state == "running":
            ensure_workers(machine, key, desired_accounts)
        return 0

    status, body = api("POST", f"/v1/machines/{machine}/{action}", key)
    level = "info" if status in (200, 201, 202) else "error"
    if level == "info":
        if action == "suspend":
            set_meta({f"vm_state:{slug}": "suspending", f"vm_wake_at:{slug}": wake_at})
        elif action == "resume":
            set_meta({f"vm_state:{slug}": "resuming", f"vm_wake_at:{slug}": ""})
    message = f"VM {row['name']}: {action} -> HTTP {status}"
    if action == "suspend" and real:
        message += f" (all accounts cooling, earliest ends {min(real)})"
    elif action == "suspend":
        message += " (all accounts paused/blocked)"
    if level == "error":
        message += f" {json.dumps(body)[:300]}"
    print(message)
    add_event(message, level)
    return 0 if level == "info" else 1


def has_active_onboarding(slug: str, exclude_id: int | None = None) -> bool:
    if not os.path.exists(DB_PATH):
        return False
    try:
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            row = con.execute(
                "SELECT COUNT(*) FROM onboarding_sessions "
                "WHERE vm_slug = ? AND status IN ('pending', 'active') AND expires_at > datetime('now') "
                "AND (? IS NULL OR id <> ?)",
                (slug, exclude_id, exclude_id),
            ).fetchone()
        finally:
            con.close()
        return bool(row and row[0])
    except sqlite3.Error:
        return False


def cleanup_expired_onboarding() -> None:
    """Delete profiles/ports/VNC for onboarding sessions past their expiry."""
    if not os.path.exists(DB_PATH):
        return
    machines = {row["slug"]: row for row in machine_rows()}
    try:
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            rows = con.execute(
                "SELECT id, vm_slug, user_data_dir, status FROM onboarding_sessions "
                "WHERE (status IN ('pending', 'active') AND expires_at <= datetime('now')) "
                "OR status = 'cancelled'"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return
    for session_id, slug, user_data_dir, session_status in rows:
        machine = machines.get(str(slug))
        if not machine:
            continue
        key = machine.get("api_key") or os.environ.get("INSTABOX_API_KEY", "")
        if not key:
            continue
        status, body = api("GET", f"/v1/machines/{machine['machine_id']}", key)
        if str(body.get("state") or "") != "running":
            continue  # retry on a later tick once the VM is running again
        # Never unpublish port 6100 / kill the VNC stack while another
        # session is using it (both are shared per VM).
        keep_vnc = has_active_onboarding(str(slug), exclude_id=int(session_id))
        if not keep_vnc:
            api("DELETE", f"/v1/machines/{machine['machine_id']}/ports/6100", key)
        if user_data_dir and "onboard-" in str(user_data_dir):
            kill_body = (
                "import os, signal, sys, time, shutil\n"
                "target = sys.argv[1]\n"
                "pids = []\n"
                "for pid in os.listdir('/proc'):\n"
                "    if not pid.isdigit():\n"
                "        continue\n"
                "    try:\n"
                "        args = open(f'/proc/{pid}/cmdline', 'rb').read().split(b'\\0')\n"
                "        if f'--user-data-dir={target}'.encode() in args:\n"
                "            pids.append(pid)\n"
                "    except OSError:\n"
                "        pass\n"
                "for pid in pids:\n"
                "    try: os.kill(int(pid), signal.SIGTERM)\n"
                "    except OSError: pass\n"
                "time.sleep(2)\n"
                "for pid in pids:\n"
                "    try: os.kill(int(pid), signal.SIGKILL)\n"
                "    except OSError: pass\n"
                "shutil.rmtree(target, ignore_errors=True)\n"
            )
            cmd = (
                f"python3 - {shlex.quote(str(user_data_dir))} <<'PYEOF'\n"
                f"{kill_body}"
                "PYEOF"
            )
            if not keep_vnc:
                cmd += "\npkill -x x11vnc 2>/dev/null || true\npkill -f '[w]ebsockify.*6100' 2>/dev/null || true"
            exec_status, _ = api(
                "POST",
                f"/v1/machines/{machine['machine_id']}/exec",
                key,
                {"cmd": cmd, "timeoutSeconds": 120},
                timeout=150,
            )
            if exec_status not in (200, 201, 202):
                print(f"onboarding cleanup session #{session_id}: exec HTTP {exec_status}, will retry")
                continue
        if session_status == "cancelled":
            continue  # dir removal above is idempotent; nothing to record
        try:
            con = sqlite3.connect(DB_PATH, timeout=10)
            try:
                con.execute("UPDATE onboarding_sessions SET status = 'expired' WHERE id = ?", (session_id,))
                con.commit()
            finally:
                con.close()
        except sqlite3.Error:
            pass
        add_event(f"Onboarding session #{session_id} expired; profile cleaned on {slug}")
        print(f"onboarding session #{session_id} expired and cleaned on {slug}")


def auto_follow_jobs() -> None:
    """Create the unlimited follow job once an onboarded account's 1-day
    post-confirm rest has passed (and none was ever started for it)."""
    if not os.path.exists(DB_PATH):
        return
    now = utcnow()
    try:
        con = sqlite3.connect(DB_PATH, timeout=10)
        try:
            rows = con.execute(
                "SELECT id, name, worker_id, follow_ready_at FROM accounts "
                "WHERE onboarded = 1 AND follow_auto_started = 0 AND status = 'active' "
                "AND follow_ready_at IS NOT NULL"
            ).fetchall()
            for account_id, name, worker_id, ready_at in rows:
                ready = parse_ts(ready_at)
                if ready is None or ready > now:
                    continue
                exists = con.execute(
                    "SELECT id FROM jobs WHERE account_id = ? AND action = 'follow' AND unlimited = 1 LIMIT 1",
                    (account_id,),
                ).fetchone()
                if not exists:
                    cursor = con.execute(
                        "INSERT INTO jobs (account_id, worker_id, service_id, action, target_count, unlimited, status) "
                        "VALUES (?, ?, 1, 'follow', 0, 1, 'queued')",
                        (account_id, worker_id),
                    )
                    con.execute(
                        "UPDATE accounts SET follow_auto_started = 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (account_id,),
                    )
                    con.commit()
                    add_event(f"Auto follow unlimited job #{cursor.lastrowid} created for @{name} after 1-day rest")
                    print(f"auto follow job #{cursor.lastrowid} for @{name}")
                else:
                    con.execute(
                        "UPDATE accounts SET follow_auto_started = 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (account_id,),
                    )
                    con.commit()
        finally:
            con.close()
    except sqlite3.Error as exc:
        print(f"auto_follow_jobs error: {exc!r}")


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    fallback_key = os.environ.get("INSTABOX_API_KEY", "")
    cleanup_expired_onboarding()
    auto_follow_jobs()
    rows = machine_rows()
    if not rows:
        machine = os.environ.get("MACHINE_ID", "")
        if not machine:
            print("no machines registered")
            return 1
        rows = [
            {
                "slug": os.environ.get("INSTABOX_VM_SLUG", "instabox-rozyy"),
                "name": os.environ.get("INSTABOX_VM_NAME", "rozyy"),
                "machine_id": machine,
                "api_key": fallback_key,
            }
        ]
    code = 0
    for row in rows:
        try:
            code |= manage_machine(row, fallback_key)
        except Exception as exc:  # one VM failing must not skip the others
            print(f"machine={row.get('slug')} error: {exc!r}")
            code = 1
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
