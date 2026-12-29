"""Scheduler: cooldowns, pull/perform/check, guard, suspended — same rules
as the web worker, adapted for a session-bounded local PC."""
import json
import random
import re
import time
from datetime import datetime, timezone

from .browser import close_session, ensure_open, js_click_like, js_click_text, oc, snapshot
from .config import (
    ACTION_DELAY_MAX,
    ACTION_DELAY_MIN,
    COOLDOWN_SWITCH,
    EMPTY_RETRY,
    GLOBAL_API_TOKEN,
    MAX_PARALLEL,
    NEW_GUARD_FOLLOW_LIMIT,
    NEW_GUARD_REST,
    SESSION_END_GAP,
    SUSPENDED_REASONS,
)
from .prsocial import api_accounts, api_call, api_link_account
from .storage import PendingStore


class Scheduler:
    """One instance per UI run; `log`/`sleep_poll`/`is_cancelled` are injected."""

    def __init__(self, log, sleep_poll, is_cancelled, save_bindings):
        self._log = log
        self._sleep_poll = sleep_poll
        self._is_cancelled = is_cancelled
        self._save_bindings = save_bindings
        self._unlimited = False
        self._session_mode = False
        self._session_deadline_ts = 0.0
        self._services_by_action: dict[str, dict] = {}
        self.pending = PendingStore()

    def effective_token(self, binding: dict) -> str:
        return binding.get("api_token") or GLOBAL_API_TOKEN

    # -- delay & cooldowns ----------------------------------------------------
    def wait_service_delay(self, ig: str) -> bool:
        delay = random.uniform(ACTION_DELAY_MIN, ACTION_DELAY_MAX)
        self._log(f"  .. random delay {delay:.1f}s sebelum aksi @{ig}\n")
        return self._sleep_poll(delay, label=f"Menunggu delay antar-aksi @{ig}")

    def cooldown_until(self, binding: dict, action: str) -> float:
        key = "follow_cooldown_until" if str(action).lower() == "follow" else "like_cooldown_until"
        raw = str(binding.get(key) or "")
        if not raw:
            return 0.0
        try:
            # Stored as local naive time ("%Y-%m-%d %H:%M:%S"); also accept
            # ISO-with-zone values written by older builds.
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed.timestamp()
            return parsed.timestamp()
        except Exception:
            return 0.0

    def set_cooldown(self, binding: dict, action: str, seconds: int) -> None:
        key = "follow_cooldown_until" if str(action).lower() == "follow" else "like_cooldown_until"
        until = time.time() + max(0, int(seconds))
        binding[key] = datetime.fromtimestamp(until).strftime("%Y-%m-%d %H:%M:%S")
        self._save_bindings()

    def clear_cooldown(self, binding: dict, action: str) -> None:
        key = "follow_cooldown_until" if str(action).lower() == "follow" else "like_cooldown_until"
        binding[key] = ""
        self._save_bindings()

    def is_cooling(self, binding: dict, action: str) -> bool:
        return self.cooldown_until(binding, action) > time.time()

    def _cooldown_label(self, binding: dict) -> str:
        now = time.time()
        parts = []
        for action in ("follow", "like"):
            left = int(self.cooldown_until(binding, action) - now)
            if left > 0:
                parts.append(f"{action} {left // 3600}j {(left % 3600) // 60}m" if left >= 3600 else f"{action} {left}s")
        return ", ".join(parts) or "tidak ada"

    def prune_expired_cooldowns(self, binding: dict) -> None:
        """Drop persisted cooldowns that have already elapsed (incl. the old
        inflated 421s values from before the cap fix)."""
        now = time.time()
        changed = False
        for action in ("follow", "like"):
            key = "follow_cooldown_until" if action == "follow" else "like_cooldown_until"
            if binding.get(key) and self.cooldown_until(binding, action) <= now:
                binding[key] = ""
                changed = True
        if changed:
            self._save_bindings()

    def mark_suspended(self, binding: dict, reason: str) -> None:
        binding["suspended"] = 1
        self._save_bindings()
        ig = binding.get("ig_username") or binding.get("name", "?")
        self._log(f"[{binding.get('name')}] AKUN SUSPENDED @{ig} ({reason}) — thread berhenti\n")

    # -- session deadline ------------------------------------------------------
    def session_deadline(self) -> float:
        return self._session_deadline_ts if self._session_deadline_ts > 0 else float("inf")

    def session_ended(self) -> bool:
        return time.time() >= self.session_deadline() - SESSION_END_GAP

    def cap_cooldown_to_session(self, seconds: int) -> int:
        # Only shorten a cooldown to the session remainder; never inflate a
        # short API wait into a park. The session-ended gate stops new pulls.
        left = int(self.session_deadline() - time.time())
        return min(int(seconds), max(left, 0))

    def exceeds_local_limit(self, seconds: int) -> bool:
        """Local-only rule: a cooldown longer than 2h ends this account's
        process instead of parking it (the PC is only on for a few hours)."""
        return int(seconds) > 7200

    # -- pull ------------------------------------------------------------------
    def pull_single(self, token: str, service_id, ig: str, max_attempts: int = 3,
                    action: str = "follow", binding: dict | None = None) -> dict | None:
        attempt = 0
        while True:
            attempt += 1
            if self._is_cancelled():
                return None
            r = api_call(token, "GET", "/getOrder",
                         {"service_id": service_id, "account_identity": ig})
            order = None
            if isinstance(r, dict):
                cand = r.get("order") or r.get("response") or r
                if isinstance(cand, dict) and (cand.get("order_id") or cand.get("id")):
                    order = dict(cand)
                    order["order_id"] = order.get("order_id") or order.get("id")
            if order:
                order.setdefault("account", ig)
                order.setdefault("requested_account", ig)
                return order
            err = r.get("error", "unknown") if isinstance(r, dict) else "unknown"
            if err in ("empty", "flood", "account_limit", "account_paused"):
                wait = int(r.get("retry_after", 60) or 60)
                if err == "empty":
                    wait = max(wait, EMPTY_RETRY)
                suffix = f"dicoba {attempt}, unlimited" if self._unlimited else f"dicoba {attempt}/{max_attempts}"
                self._log(f"  getOrder @{ig}: {err}, tunggu {wait}s ({suffix})\n")
                if binding is not None:
                    if self._session_mode:
                        wait = self.cap_cooldown_to_session(wait)
                    self.set_cooldown(binding, action, wait)
                if self.exceeds_local_limit(wait):
                    self._log(f"  {err} {wait}s > 2 jam; matikan proses akun ini (hanya task {action} yang dipilih)\n")
                    return "stop"
                if wait > COOLDOWN_SWITCH:
                    self._log(f"  {err} {wait}s > {COOLDOWN_SWITCH}s; parkir task {action}\n")
                    return None
                if not self._sleep_poll(wait, label=f"Menunggu getOrder @{ig} jalan lagi"):
                    return None
                if not self._unlimited and attempt >= max_attempts:
                    return None
                continue
            self._log(f"  getOrder @{ig}: {json.dumps(r, separators=(',', ':'))[:300]}\n")
            return None

    # -- browser execution ------------------------------------------------------
    def perform_action(self, binding: dict, order: dict, service: dict) -> bool:
        if self._is_cancelled():
            return False
        ctx = binding["context"]
        session = "api-" + re.sub(r"[^A-Za-z0-9_-]", "-", ctx)
        url = order.get("url", "")
        action = str(service.get("action") or order.get("action") or "follow").lower()
        if not ensure_open([binding], self._log, self._sleep_poll, self._is_cancelled):
            return False
        opened = oc(ctx, "open", url, "--session", session, timeout=90)
        if not opened.get("ok"):
            snap0 = snapshot(ctx, session)
            first_line = snap0.splitlines()[0] if snap0 else ""
            if url.split("?")[0].rstrip("/") in first_line:
                self._log("  open timeout, tapi halaman target sudah termuat\n")
                opened = {"ok": True}
            else:
                self._log(f"  open target gagal ({opened}), coba foreground\n")
                opened = oc(ctx, "open", url, "--session", session, "--window", "foreground", timeout=90)
                if not opened.get("ok"):
                    self._log("  open target tetap gagal\n")
                    return False
        deadline = time.time() + 15
        snap = ""
        blank_retries = 0
        while time.time() < deadline and not self._is_cancelled():
            snap = snapshot(ctx, session)
            if "/accounts/suspended/" in snap or "We suspended your account" in snap:
                self._log("  ACCOUNT SUSPENDED by Instagram (redirected to /accounts/suspended/)\n")
                self.mark_suspended(binding, "browser redirect")
                return False
            if snap.startswith("url: about:blank"):
                blank_retries += 1
                if blank_retries > 3:
                    break
                self._log("  tab about:blank, membuka ulang target\n")
                oc(ctx, "open", url, "--session", session, "--window", "foreground", timeout=90)
                if not self._sleep_poll(0.5):
                    return False
                continue
            if "page isn't available" in snap:
                self._log("  halaman target sudah tidak tersedia (akun hilang)\n")
                return False
            if action == "like":
                if re.search(r"aria-label=(Liked|Unlike)\b", snap) or "<div>Liked</div>" in snap or "<div>Unlike</div>" in snap:
                    self._log("  sudah like, langsung report\n")
                    return True
                if re.search(r"aria-label=Like(\s|>|/)", snap):
                    break
            else:
                if "<div>Following</div>" in snap or "<div>Requested</div>" in snap:
                    self._log("  sudah following/requested, langsung check\n")
                    return True
                if "<div>Follow</div>" in snap:
                    break
            if not self._sleep_poll(0.5):
                return False
        else:
            self._log("  tombol aksi tidak ditemukan di halaman\n")
            return False

        if not self.wait_service_delay(order.get("account") or binding.get("ig_username", "")):
            return False
        clicked = js_click_like(ctx, session) if action == "like" else js_click_text(ctx, session, "Follow")
        if not clicked:
            self._log("  klik aksi gagal\n")
            return False
        self._log(f"  aksi {action} terklik\n")

        deadline = time.time() + 10
        while time.time() < deadline and not self._is_cancelled():
            snap = snapshot(ctx, session)
            if action == "like":
                if re.search(r"aria-label=(Liked|Unlike)\b", snap) or "Liked" in snap:
                    return True
            elif "<div>Following</div>" in snap or "<div>Requested</div>" in snap:
                return True
            if not self._sleep_poll(0.5):
                return False
        self._log("  aksi tidak terverifikasi di halaman\n")
        return False

    # -- one attempt -------------------------------------------------------------
    def run_account_once(self, binding: dict, service: dict, selected: list[dict]) -> str:
        name = binding["name"]
        action = str(service.get("action") or "follow").lower()
        self.prune_expired_cooldowns(binding)
        token = self.effective_token(binding)
        if not token:
            self._log(f"[{name}] API key kosong, lewati (isi di Edit)\n")
            return "skip"
        if int(binding.get("suspended") or 0):
            return "skip"
        accts = [a for a in api_accounts(token) if a.get("status") == "active"]
        ig = binding.get("ig_username") or ""
        mine = next((a for a in accts if a.get("username") == ig), None) if ig else None
        if ig and mine and mine.get("check_reason") in SUSPENDED_REASONS:
            self.mark_suspended(binding, f"pr.social {mine.get('check_reason')}")
            return "skip"
        if ig and mine is None:
            self._log(f"[{name}] @{ig} belum ter-link, mendaftarkan...\n")
            linked = api_link_account(token, ig)
            if linked.get("taken"):
                self._log(f"[{name}] @{ig} sudah aktif di operator lain, lewati\n")
                return "skip"
            if not linked.get("ok"):
                self._log(f"[{name}] daftar @{ig} gagal: {json.dumps(linked, separators=(',', ':'))[:200]}\n")
                return "skip"
            self._log(f"[{name}] @{ig} ter-link (added={linked.get('added')})\n")
            accts = [a for a in api_accounts(token) if a.get("status") == "active"]
            mine = next((a for a in accts if a.get("username") == ig), None)
        if not ig:
            ig = accts[0].get("username", "") if accts else ""
        if not ig:
            self._log(f"[{name}] username IG tidak diketahui, lewati\n")
            return "skip"
        if self.is_cooling(binding, action):
            self._log(f"[{name}] {action} masih cooldown ({self._cooldown_label(binding)})\n")
            return "park"
        if self._session_mode and self.session_ended():
            return "park"
        self._log(f"[{name}] tarik order {action} untuk @{ig}...\n")
        order = self.pull_single(token, service.get("service_id"), ig,
                                 max_attempts=5 if self._unlimited else 3,
                                 action=action, binding=binding)
        if order == "stop":
            return "stop"
        if order is None:
            self._log(f"[{name}] tidak dapat order {action} sekarang\n")
            return "park" if self.is_cooling(binding, action) else "retry"
        order_ig = order.get("account") or ig
        requested_ig = order.get("requested_account") or ig
        exec_binding = next((b for b in selected if b.get("ig_username") == requested_ig), None)
        if exec_binding is None or order_ig != requested_ig:
            self._log(f"  order ditugaskan ke @{order_ig} (diminta @{requested_ig}), dilewati agar tidak tertukar antar-thread\n")
            api_call(token, "GET", "/ignore",
                     {"order_id": order.get("order_id"), "account_identity": order_ig})
            return "retry"
        self._log(f"  order {order.get('order_id')} ({order.get('action') or service.get('action')} "
                  f"{order.get('url')}) reward ${order.get('reward')}\n")
        self.pending.add(exec_binding, order, order_ig)
        if (self._session_mode and self.session_ended()
                and not self._is_cancelled()):
            self._log(f"[{name}] sesi berakhir sebelum eksekusi, release order (belum dikerjakan)\n")
            api_call(token, "GET", "/ignore",
                     {"order_id": order.get("order_id"), "account_identity": order_ig})
            self.pending.remove(order.get("order_id"))
            return "park"
        if not self.perform_action(exec_binding, order, service):
            self._log(f"[{name}] eksekusi {action} gagal (lihat baris di atas), release assignment via /ignore...\n")
            ign = api_call(token, "GET", "/ignore",
                           {"order_id": order.get("order_id"), "account_identity": order_ig})
            self._log(f"  ignore: {json.dumps(ign, separators=(',', ':'))[:200]}\n")
            self.pending.remove(order.get("order_id"))
            if int(binding.get("suspended") or 0):
                return "skip"
            return "retry"
        r = api_call(token, "GET", "/check",
                     {"order_id": order.get("order_id"), "account_identity": order_ig})
        self._log(f"  check: {json.dumps(r, separators=(',', ':'))[:300]}\n")
        if r.get("ok") or r.get("status") == "on_check" or r.get("reward") is not None:
            self.pending.remove(order.get("order_id"))
            self.clear_cooldown(binding, action)
            if action == "follow":
                self.after_follow_done(binding)
            return "done"
        err = r.get("error", "") if isinstance(r, dict) else ""
        if err in ("flood", "empty", "account_limit", "account_paused"):
            wait = int(r.get("retry_after", 60) or 60)
            if self._session_mode:
                wait = self.cap_cooldown_to_session(wait)
            self.set_cooldown(binding, action, wait)
            if self.exceeds_local_limit(wait):
                self._log(f"[{name}] {err} {wait}s > 2 jam; matikan proses akun ini\n")
                return "stop"
        return "retry" if err in ("flood", "empty", "account_limit", "account_paused", "order_not_taken") else "skip"

    def after_follow_done(self, binding: dict) -> None:
        """New-account guard (once): after 5 follows on unlimited, rest 12h."""
        if int(binding.get("new_guard_done", 1) or 0):
            return
        binding["new_guard_follows"] = int(binding.get("new_guard_follows") or 0) + 1
        follows = binding["new_guard_follows"]
        if follows >= NEW_GUARD_FOLLOW_LIMIT:
            binding["new_guard_done"] = 1
            self.set_cooldown(binding, "follow", NEW_GUARD_REST)
            self._log(f"[{binding['name']}] guard akun baru: {follows} follow tercapai, jeda 12 jam\n")
        self._save_bindings()

    # -- per-account thread --------------------------------------------------------
    def _close_worker_tab(self, binding: dict) -> None:
        ctx = str(binding.get("context") or "")
        if ctx:
            close_session(ctx, "api-" + re.sub(r"[^A-Za-z0-9_-]", "-", ctx))

    def account_thread(self, binding: dict, count: int, service: dict, selected: list[dict]) -> None:
        # Local-only: the user picks exactly one service; no follow<->like switch.
        unlimited = self._unlimited
        chosen_action = str(service.get("action") or "follow").lower()
        current = service
        failures = 0
        done = 0
        try:
            self._log(f"[{binding['name']}] thread mulai "
                      f"({chosen_action}; {'unlimited' if unlimited else str(count) + ' task sukses'})\n")
            while not self._is_cancelled():
                if int(binding.get("suspended") or 0):
                    self._log(f"[{binding['name']}] berhenti: akun suspended\n")
                    break
                if not unlimited and done >= count:
                    break
                if self._session_mode and self.session_ended():
                    self._log(f"[{binding['name']}] sesi berakhir, berhenti menarik order baru\n")
                    break
                if self.is_cooling(binding, chosen_action):
                    left = int(self.cooldown_until(binding, chosen_action) - time.time())
                    if self.exceeds_local_limit(left):
                        self._log(
                            f"[{binding['name']}] {chosen_action} cooldown {left}s > 2 jam; "
                            f"matikan proses akun ini\n"
                        )
                        break
                    self._log(
                        f"[{binding['name']}] {chosen_action} cooldown ({self._cooldown_label(binding)}) — menunggu\n"
                    )
                    if not self._sleep_poll(5):
                        break
                    continue
                result = self.run_account_once(binding, current, selected)
                if result == "done":
                    done += 1
                    failures = 0
                    if not unlimited:
                        self._log(f"[{binding['name']}] selesai {done}/{count}\n")
                        if done >= count:
                            break
                elif result == "skip":
                    self._log(f"[{binding['name']}] dilewati (token/akun bermasalah)\n")
                    break
                elif result == "stop":
                    self._log(f"[{binding['name']}] proses dimatikan: limit {chosen_action} lebih dari 2 jam\n")
                    break
                elif result == "park":
                    if not self._sleep_poll(5):
                        break
                else:
                    failures += 1
                    if failures >= 20:
                        self._log(f"[{binding['name']}] berhenti setelah 20 kegagalan berturut-turut "
                                  f"(sukses {done}/{count} belum tercapai)\n")
                        break
                    if not self._sleep_poll(1):
                        break
                if unlimited and result != "park" and not self._sleep_poll(1):
                    break
        except Exception as exc:
            self._log(f"[{binding['name']}] thread error: {exc}\n")
        finally:
            # Slot is about to be handed to the next account: close this
            # worker's tab so only the active workers' tabs stay open.
            self._close_worker_tab(binding)

    def runner_thread(self, selected: list[dict], count: int, service: dict, on_finish) -> None:
        # MAX_PARALLEL is a running cap, not a startup cut: as each account
        # finishes (target met / suspended / 20 failures), the next pending
        # selected account takes the freed slot.
        import queue
        import threading

        try:
            order = [b for b in selected if not int(b.get("suspended") or 0)]
            if len(order) < len(selected):
                self._log(f"{len(selected) - len(order)} akun suspended dilewati\n")
            if not order:
                return
            self._log(f"Paralel maks {MAX_PARALLEL}: mengerjakan {len(order)} akun bergantian\n")
            work: queue.Queue = queue.Queue()
            for b in order:
                work.put(b)
            results: queue.Queue = queue.Queue()

            def slot_worker() -> None:
                while not self._is_cancelled():
                    try:
                        binding = work.get_nowait()
                    except queue.Empty:
                        return
                    try:
                        # exec_binding resolution must search the FULL selected
                        # list, not just whichever accounts currently hold slots.
                        self.account_thread(binding, count, service, selected)
                    finally:
                        results.put(binding.get("name"))
                        work.task_done()

            slots = [
                threading.Thread(target=slot_worker, daemon=True)
                for _ in range(min(MAX_PARALLEL, len(order)))
            ]
            for t in slots:
                t.start()
            for t in slots:
                t.join()
        finally:
            on_finish()
