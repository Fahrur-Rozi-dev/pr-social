from __future__ import annotations

import json
import os
import random
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from dataclasses import replace

from .browser import BrowserClient, BrowserTimeout
from .config import Config
from .dispatch import DispatchClient
from .prsocial import PrSocialClient

DATA_DIR = Path(os.getenv("WORKER_DATA_DIR", "/data/work"))
PENDING_PATH = DATA_DIR / "pending_assignments.json"
LOG_PATH = DATA_DIR / "worker.log"

_stop = threading.Event()


def _handle_signal(_signum, _frame) -> None:
    _stop.set()


def log(message: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {message}"
    print(line, flush=True)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def start_display(config: Config) -> list[subprocess.Popen]:
    """Start Xvfb (and optional noVNC) for this one-worker container."""
    processes: list[subprocess.Popen] = []
    display_number = config.display.lstrip(":")
    xvfb = subprocess.Popen(
        ["Xvfb", config.display, "-screen", "0", config.xvfb_screen, "-ac"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    processes.append(xvfb)
    time.sleep(1)

    if config.start_vnc:
        # Password-authenticated VNC is proxied by noVNC on port 6080. In AWS,
        # keep both ports private (SSM tunnel / Tailscale), never public.
        vnc = subprocess.Popen(
            ["x11vnc", "-display", config.display, "-forever", "-shared", "-rfbport", "5900"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        processes.append(vnc)
        novnc = subprocess.Popen(
            ["websockify", "--web=/usr/share/novnc", "6080", "localhost:5900"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        processes.append(novnc)
        log("noVNC started on container port 6080 (keep it private in AWS)")
    return processes


class PendingStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()

    def load(self) -> dict:
        try:
            return json.loads(PENDING_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def save(self, data: dict) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            PENDING_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError as exc:
            log(f"WARN could not save pending assignments: {exc}")

    def add(self, config: Config, order: dict) -> None:
        oid = str(order.get("order_id") or order.get("id") or "")
        if not oid:
            return
        with self._lock:
            data = self.load()
            data[oid] = {
                "order_id": order.get("order_id") or order.get("id"),
                "account": order.get("account") or config.ig_username,
                "requested_account": order.get("requested_account") or config.ig_username,
                "url": order.get("url"),
                "action": order.get("action"),
                "service_id": order.get("service_id"),
                "pulled_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            self.save(data)

    def remove(self, order_id) -> None:
        with self._lock:
            data = self.load()
            if data.pop(str(order_id), None) is not None:
                self.save(data)

    def log_existing(self) -> None:
        for entry in self.load().values():
            log(
                f"[pending assignment] order {entry.get('order_id')} "
                f"@{entry.get('account')} {entry.get('url')} "
                f"since {entry.get('pulled_at')} — not checked yet"
            )


class Runner:
    def __init__(self, config: Config, browser=None) -> None:
        self.config = config
        self.api = PrSocialClient(config.api_token)
        self.browser = browser or BrowserClient(config, log)
        self.pending = PendingStore()
        self._last_result: dict | None = None
        self._last_order: dict | None = None
        # Optional callback (reason, seconds) so a remote worker can surface
        # getOrder retry_after waits to the dashboard; seconds=0 clears it.
        self.on_wait = None

    def _sleep(self, seconds: float, label: str | None = None) -> bool:
        end = time.time() + max(0.0, seconds)
        while time.time() < end and not _stop.is_set():
            remaining = end - time.time()
            if label:
                log(f"⏳ {label}: {int(remaining + 0.999)}s")
            time.sleep(min(0.5, max(0.05, remaining)))
        return not _stop.is_set()

    def _wait_service_delay(self) -> bool:
        delay = random.uniform(self.config.action_delay_min, self.config.action_delay_max)
        log(f"  .. random delay {delay:.1f}s before action")
        return self._sleep(delay, label=f"Menunggu delay antar-aksi @{self.config.ig_username}")

    def _pull_single(self, max_attempts: int, action: str) -> dict | None:
        attempt = 0
        while not _stop.is_set():
            attempt += 1
            response = self.api.call(
                "GET",
                "/getOrder",
                {
                    "service_id": self.config.service_id,
                    "account_identity": self.config.ig_username,
                },
            )
            order = None
            candidate = response.get("order") or response.get("response") or response
            if isinstance(candidate, dict) and (candidate.get("order_id") or candidate.get("id")):
                order = dict(candidate)
                order["order_id"] = order.get("order_id") or order.get("id")
                requested = self.config.ig_username
                order.setdefault("account", requested)
                order.setdefault("requested_account", requested)
            if order:
                return order

            err = str(response.get("error", "unknown"))
            if err in {"empty", "flood", "account_limit", "account_paused"}:
                wait = int(response.get("retry_after", 60) or 60)
                if err == "empty":
                    # No orders right now is not a hard limit: back off 2h so
                    # the VM can sleep instead of polling every minute.
                    wait = max(wait, self.config.empty_retry)
                suffix = (
                    f"attempt {attempt}, unlimited"
                    if self.config.unlimited
                    else f"attempt {attempt}/{max_attempts}"
                )
                log(f"  getOrder @{self.config.ig_username}: {err}, wait {wait}s ({suffix})")
                if self.on_wait is not None:
                    self.on_wait(action, err, wait)
                if wait > self.config.cooldown_switch:
                    # Park this task instead of sleeping away the whole slot:
                    # the other action (or another job) can run meanwhile.
                    log(f"  {err} {wait}s > {self.config.cooldown_switch}s; switching task")
                    return None
                if not self._sleep(wait, label=f"Menunggu getOrder @{self.config.ig_username} jalan lagi"):
                    return None
                if not self.config.unlimited and attempt >= max_attempts:
                    return None
                continue

            log(f"  getOrder @{self.config.ig_username}: {json.dumps(response)[:300]}")
            return None
        return None

    def _perform(self, order: dict, action: str) -> bool:
        url = str(order.get("url") or "")
        if not url or not self.browser.open_url(url):
            return False

        state = self.browser.wait_for_action_button(action, timeout=15)
        if state == "already":
            log("  action already present on page, settling")
            return True
        if state == "unavailable":
            log("  target page unavailable (account removed/unavailable)")
            return False
        if state == "suspended":
            log("  ACCOUNT SUSPENDED by Instagram (redirected to /accounts/suspended/)")
            self._last_result = {
                "result": "suspended",
                "detail": "Instagram redirected to /accounts/suspended/",
                "reward": None,
                "retryable": False,
            }
            return False
        if state != "ready":
            log("  action button not found on page")
            return False

        if not self._wait_service_delay():
            return False
        clicked = self.browser.click_like() if action == "like" else self.browser.click_follow()
        if not clicked:
            log("  action click failed")
            return False
        log(f"  action {action} clicked")

        if not self.browser.verify_action(action, timeout=10):
            log("  action not verified on page")
            return False
        return True

    def run_once(self, service: dict) -> str:
        ig = self.config.ig_username
        requested_action = str(
            service.get("action") or ("like" if self.config.service_id == 2 else "follow")
        ).lower()
        log(f"[{self.config.account_name}] pulling order for @{ig}...")
        order = self._pull_single(
            max_attempts=5 if self.config.unlimited else 3, action=requested_action
        )
        if order is None:
            log(f"[{self.config.account_name}] no order available now")
            return "retry"

        requested = order.get("requested_account") or ig
        assigned = order.get("account") or ig
        if assigned != requested or requested != ig:
            log(f"  order assigned to @{assigned} (requested @{requested}); ignoring safely")
            self.api.ignore(order.get("order_id"), assigned)
            return "retry"

        action = str(order.get("action") or service.get("action") or "follow").lower()
        log(
            f"  order {order.get('order_id')} ({action} {order.get('url')}) "
            f"reward ${order.get('reward')}"
        )
        self._last_order = order
        self._last_result = None
        self.pending.add(self.config, order)
        try:
            performed = self._perform(order, action)
        except BrowserTimeout as exc:
            log(f"  browser timeout: {exc}")
            performed = False

        if not performed:
            ignored = self.api.ignore(order.get("order_id"), assigned)
            log(f"  execution failed; ignore: {json.dumps(ignored)[:200]}")
            self.pending.remove(order.get("order_id"))
            if (self._last_result or {}).get("result") == "suspended":
                return "skip"
            self._last_result = {
                "result": "ignored",
                "detail": "browser execution failed; assignment released with /ignore",
                "reward": None,
                "retryable": True,
            }
            return "retry"

        checked = self.api.check(order.get("order_id"), assigned)
        log(f"  check: {json.dumps(checked)[:300]}")
        if checked.get("ok") or checked.get("status") == "on_check" or checked.get("reward") is not None:
            self.pending.remove(order.get("order_id"))
            self._last_result = {
                "result": "on_check" if checked.get("status") == "on_check" else "done",
                "detail": json.dumps(checked)[:300],
                "reward": checked.get("reward"),
            }
            return "done"

        err = str(checked.get("error", ""))
        retryable = err in {"flood", "empty", "account_limit", "account_paused", "order_not_taken"}
        self._last_result = {
            "result": "failed",
            "detail": json.dumps(checked)[:300],
            "reward": checked.get("reward"),
            "retryable": retryable,
            "retry_after": int(checked.get("retry_after", 0) or 0),
            "action": action,
        }
        return "retry" if retryable else "skip"

    def run(self) -> int:
        self.pending.log_existing()
        services = {str(s.get("service_id")): s for s in self.api.services()}
        service = services.get(str(self.config.service_id))
        if service is None:
            log(f"Service {self.config.service_id} not found; continuing with the bare ID")
            service = {"service_id": self.config.service_id, "action": "follow"}

        attempts = 0
        done = 0
        while not _stop.is_set():
            if not self.config.unlimited and attempts >= self.config.count:
                break
            try:
                result = self.run_once(service)
            except BrowserTimeout as exc:
                log(f"[{self.config.account_name}] browser timeout: {exc}")
                result = "retry"
            except Exception as exc:  # keep an unattended worker alive
                log(f"[{self.config.account_name}] runner error: {exc!r}")
                result = "retry"
            attempts += 1
            if result == "done":
                done += 1
                if not self.config.unlimited:
                    log(f"[{self.config.account_name}] done {done}/{self.config.count}")
            elif result == "skip":
                log(f"[{self.config.account_name}] skipped (token/account problem)")
                break
            if self.config.unlimited and not self._sleep(1):
                break
        log(f"Worker stopped. done={done}, attempts={attempts}")
        return 0


class RemoteDispatchRunner:
    """Claim jobs from the Next.js dashboard and execute them one at a time.

    The dashboard owns jobs and account tokens. This worker only claims one
    job, runs it with the already-started OpenCLI browser, and reports the
    result back. The OpenCLI daemon itself stays local to this machine.
    """

    def __init__(self, base_config: Config, browser=None) -> None:
        self.base = base_config
        self._browser = browser
        self.dispatch = DispatchClient(
            base_config.dashboard_base_url,
            base_config.worker_shared_token,
            base_config.worker_id,
        )
        self._job: dict | None = None

    def _heartbeat(self, status: str, message: str | None = None) -> None:
        job = self._job or {}
        self.dispatch.heartbeat(
            name=self.base.worker_id,
            status=status,
            account_name=job.get("account_name"),
            ig_username=job.get("ig_username"),
            profile_path=job.get("profile_path") or self.base.chrome_user_data_dir,
            current_job_id=job.get("job_id"),
            current_order_id=str(job.get("_current_order_id") or "") or None,
            message=message,
        )

    def _runner_for_job(self, job: dict) -> Runner:
        job_profile = str(job.get("profile_path") or "")
        if job_profile and job_profile != self.base.chrome_user_data_dir:
            raise ValueError(
                "job profile_path does not match this worker's CHROME_USER_DATA_DIR; "
                "refusing to execute with the wrong Chrome profile"
            )
        cfg = replace(
            self.base,
            account_name=str(job.get("account_name") or self.base.account_name),
            ig_username=str(job.get("ig_username") or self.base.ig_username).lstrip("@"),
            api_token=str(job.get("api_token") or self.base.api_token),
            service_id=int(job.get("service_id") or self.base.service_id),
            chrome_user_data_dir=str(job.get("profile_path") or self.base.chrome_user_data_dir),
            chrome_profile_directory=str(job.get("profile_dir") or self.base.chrome_profile_directory),
            count=int(job.get("target_count") or 1),
            unlimited=bool(job.get("unlimited")),
        )
        runner = Runner(cfg, browser=self._browser)
        runner.on_wait = self._report_wait
        return runner

    def _report_wait(self, action: str, reason: str, seconds: int) -> None:
        """Tell the dashboard which action is cooling and for how long."""
        if seconds <= 0:
            return
        job = self._job or {}
        until = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + seconds))
        self.dispatch.heartbeat(
            name=self.base.worker_id,
            status="waiting",
            account_name=job.get("account_name"),
            ig_username=job.get("ig_username"),
            profile_path=job.get("profile_path") or self.base.chrome_user_data_dir,
            current_job_id=job.get("job_id"),
            current_order_id=None,
            message=f"{action} {reason}: retry in {seconds}s",
            action=action,
            retry_after=seconds,
            cooldown_until=until,
        )

    @staticmethod
    def _sleep_poll(seconds: float) -> bool:
        end = time.time() + seconds
        while time.time() < end and not _stop.is_set():
            time.sleep(min(0.5, max(0.05, end - time.time())))
        return not _stop.is_set()

    def run(self) -> int:
        log(f"Remote dispatch (OpenCLI) starting worker={self.base.worker_id} dashboard={self.base.dashboard_base_url}")
        self._heartbeat("online", "worker online, waiting for a job")
        while not _stop.is_set():
            job = self.dispatch.next_job()
            if not job:
                self._heartbeat("online", "waiting for a job")
                if not self._sleep_poll(5):
                    break
                continue

            self._job = job
            self._heartbeat("running", f"claimed job #{job.get('job_id')}")
            runner = None
            service = {"service_id": job.get("service_id"), "action": job.get("action") or "follow"}
            try:
                runner = self._runner_for_job(job)
                result = runner.run_once(service)
            except Exception as exc:
                log(f"dispatch job #{job.get('job_id')} error: {exc!r}")
                result = "retry"
                if runner is not None:
                    runner._last_result = {"result": "failed", "detail": repr(exc)[:300], "reward": None}
                    runner._last_order = runner._last_order or {}

            last = (runner._last_result if runner else None) or {
                "result": "failed",
                "detail": "no result recorded",
                "reward": None,
            }
            order = (runner._last_order if runner else None) or {}
            dispatch_result = str(last.get("result") or "failed")
            if order.get("order_id"):
                self.dispatch.result(
                    int(job.get("job_id") or 0),
                    order.get("order_id"),
                    dispatch_result,
                    detail=str(last.get("detail") or "") or None,
                    url=str(order.get("url") or ""),
                    action=str(order.get("action") or job.get("action") or service.get("action") or ""),
                    reward=last.get("reward"),
                    retryable=last.get("retryable"),
                    retry_after=last.get("retry_after"),
                )
            else:
                self.dispatch.event(
                    f"job #{job.get('job_id')} finished without an order ({result})",
                    level="warn",
                    job_id=int(job.get("job_id") or 0) or None,
                    account_id=int(job.get("account_id") or 0) or None,
                )
            self._job = None
            self._heartbeat("online", "job finished, waiting for next job")
            if dispatch_result == "suspended":
                log(f"account @{job.get('ig_username')} suspended; stopping this worker")
                break
            if not self._sleep_poll(1):
                break
        self._heartbeat("offline", "worker stopped")
        return 0


def main() -> int:
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    config = Config.from_env()
    try:
        config.validate()
    except Exception as exc:
        log(f"Configuration error: {exc}")
        return 2

    display_processes = start_display(config)
    browser = BrowserClient(config, log)
    try:
        if not browser.ensure_chrome():
            log("Chrome profile is not ready; exiting so the orchestrator can restart it")
            return 1
        if config.setup_only:
            log("SETUP_ONLY=true: browser is open for Instagram login; order pulling is disabled")
            while not _stop.is_set():
                time.sleep(1)
            return 0
        if config.dispatch_mode == "remote":
            return RemoteDispatchRunner(config, browser=browser).run()
        return Runner(config, browser=browser).run()
    finally:
        browser.close()
        for proc in reversed(display_processes):
            if proc.poll() is None:
                proc.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
