from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable

from .config import Config

# .cmd shims only exist on Windows; on Linux this is normally 0 and harmless.
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class BrowserTimeout(Exception):
    pass


class BrowserClient:
    """One headed Chrome profile driven through OpenCLI.

    A single worker process owns one account/profile. That is intentional for
    the first AWS pilot: do not multiplex many Chrome profiles in one worker.
    """

    def __init__(self, config: Config, log: Callable[[str], None]) -> None:
        self._config = config
        self._log = log
        self._resolved_context_id = config.opencli_context_id or ""
        self._session = "api-" + re.sub(r"[^A-Za-z0-9_-]", "-", self._resolved_context_id or "default")
        self._chrome_process: subprocess.Popen | None = None

    def _run_opencli(self, args: list[str], timeout: int | None = None) -> dict:
        timeout = timeout or self._config.opencli_timeout
        env = dict(os.environ)
        env["DISPLAY"] = self._config.display
        try:
            completed = subprocess.run(
                [self._config.opencli_bin, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired as exc:
            raise BrowserTimeout(
                f"OpenCLI timed out after {timeout}s: {' '.join(args)}"
            ) from exc
        stdout = completed.stdout.strip()
        if not stdout:
            return {"ok": False, "raw": completed.stderr.strip()}
        try:
            result = json.loads(stdout.splitlines()[-1])
            return result if isinstance(result, dict) else {"ok": False, "raw": stdout}
        except json.JSONDecodeError:
            return {"ok": False, "raw": stdout + completed.stderr}

    @property
    def _context_id(self) -> str:
        return self._resolved_context_id or self._config.opencli_context_id

    def _oc(self, *args: str, timeout: int | None = None) -> dict:
        # Resolve first so a remote worker without a fixed context id adopts
        # the single connected profile instead of failing every command.
        if not self._context_id:
            self._profile_state()
        return self._run_opencli(
            ["--profile", self._context_id, "browser", *args],
            timeout=timeout,
        )

    def ensure_chrome(self) -> bool:
        """Start Chrome for this account if the OpenCLI profile is not online."""
        profile = self._profile_state()
        if profile == "connected":
            return True

        chrome = Path(self._config.chrome_bin)
        if not chrome.is_file() and not _which(self._config.chrome_bin):
            self._log(f"Chrome executable not found: {self._config.chrome_bin}")
            return False

        user_data_dir = Path(self._config.chrome_user_data_dir)
        user_data_dir.mkdir(parents=True, exist_ok=True)
        args = [
            self._config.chrome_bin,
            f"--user-data-dir={user_data_dir}",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if self._config.chrome_profile_directory:
            args.append(f"--profile-directory={self._config.chrome_profile_directory}")
        ext_dir = (self._config.opencli_extension_dir or "").strip()
        if ext_dir:
            if Path(ext_dir, "manifest.json").is_file():
                args.append(f"--load-extension={ext_dir}")
            else:
                self._log(
                    f"OPENCLI_EXTENSION_DIR={ext_dir} has no manifest.json; "
                    "extension will not be loaded"
                )
        if self._config.headless:
            args.append("--headless=new")
        args.append("about:blank")

        env = dict(os.environ)
        env["DISPLAY"] = self._config.display
        self._log(f"Starting Chrome for @{self._config.ig_username} in profile {profile} state")
        self._chrome_process = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        deadline = time.time() + 90
        while time.time() < deadline:
            if self._profile_state() == "connected":
                return True
            time.sleep(2)
        self._log("Chrome/OpenCLI extension did not connect within 90s")
        return False

    def _profile_state(self) -> str:
        env = dict(os.environ)
        env["DISPLAY"] = self._config.display
        try:
            completed = subprocess.run(
                [self._config.opencli_bin, "profile", "list"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )
            profiles = json.loads(completed.stdout).get("data", {}).get("profiles", [])
        except Exception:
            return "unknown"
        for item in profiles:
            ident = str(item.get("alias") or item.get("contextId") or "")
            if ident == self._config.opencli_context_id:
                return "connected" if item.get("connected") else "disconnected"
        if not self._config.opencli_context_id:
            connected = [item for item in profiles if item.get("connected")]
            if len(connected) == 1:
                ident = str(connected[0].get("alias") or connected[0].get("contextId") or "")
                if ident:
                    self._resolved_context_id = ident
                    return "connected"
        return "missing"

    def open_url(self, url: str) -> bool:
        if not self.ensure_chrome():
            return False
        try:
            result = self._oc(
                "open", url, "--session", self._session, timeout=self._config.opencli_nav_timeout
            )
        except BrowserTimeout:
            result = {"ok": False, "error": "cli_timeout"}
        if result.get("ok"):
            return True

        snapshot = self._snapshot()
        first_line = snapshot.splitlines()[0] if snapshot else ""
        expected = url.split("?", 1)[0].rstrip("/")
        if expected and expected in first_line:
            self._log("OpenCLI navigation timed out, but the target page is loaded")
            return True

        self._log(f"Open target failed ({result}); retrying foreground")
        try:
            result = self._oc(
                "open",
                url,
                "--session",
                self._session,
                "--window",
                "foreground",
                timeout=self._config.opencli_nav_timeout,
            )
        except BrowserTimeout:
            return False
        return bool(result.get("ok"))

    def _snapshot(self) -> str:
        try:
            result = self._oc("state", "--session", self._session)
        except BrowserTimeout:
            return ""
        data = result.get("data") if isinstance(result, dict) else None
        return data.get("snapshot", "") if isinstance(data, dict) else ""

    def wait_for_action_button(self, action: str, timeout: int = 15) -> str:
        """Return 'ready', 'already', 'unavailable', 'suspended', or 'timeout'."""
        deadline = time.time() + timeout
        blank_retries = 0
        while time.time() < deadline:
            snapshot = self._snapshot()
            if "/accounts/suspended/" in snapshot or "We suspended your account" in snapshot:
                return "suspended"
            if snapshot.startswith("url: about:blank"):
                blank_retries += 1
                if blank_retries > 3:
                    return "timeout"
                self._log("Tab became about:blank; navigating again")
                # The caller owns the URL in higher-level flow, so this method
                # intentionally does not guess one. The open_url retry path in
                # perform_* handles re-navigation before this wait.
                time.sleep(0.5)
                continue
            if "page isn't available" in snapshot:
                return "unavailable"
            if action == "like":
                if re.search(r"aria-label=(Liked|Unlike)\b", snapshot):
                    return "already"
                if re.search(r"aria-label=Like(\s|>|/)", snapshot):
                    return "ready"
            else:
                if "<div>Following</div>" in snapshot or "<div>Requested</div>" in snapshot:
                    return "already"
                if "<div>Follow</div>" in snapshot:
                    return "ready"
            time.sleep(0.5)
        return "timeout"

    def _eval(self, js: str) -> dict:
        return self._run_opencli(
            [
                "--profile",
                self._config.opencli_context_id,
                "browser",
                "eval",
                "--session",
                self._session,
                js,
            ]
        )

    @staticmethod
    def _codes(text: str) -> str:
        return ",".join(str(ord(ch)) for ch in text)

    def click_follow(self) -> bool:
        # The Follow control is not inside <header>: it lives in the profile
        # section and may start below the viewport, so search the whole document
        # (button or role=button), then scroll it into view before clicking.
        follow = self._codes("Follow")
        selector = self._codes("button,[role=button]")
        not_found = self._codes("not-found")
        js = (
            "(()=>{"
            f"e=[...document.querySelectorAll(String.fromCharCode({selector}))];"
            f"t=String.fromCharCode({follow});"
            "c=e.filter(x=>x.textContent.trim()===t);"
            "b=c.find(x=>x.offsetParent)||c[0];"
            f"if(!b)return String.fromCharCode({not_found});"
            "b.scrollIntoView({block:'center'});b.click();return b.textContent.trim()})()"
        )
        result = self._eval(js)
        return bool(result.get("ok")) and "not-found" not in json.dumps(result)

    def click_like(self) -> bool:
        # Search every element: Instagram's like control is normally an SVG
        # with aria-label=Like inside a div[role=button], especially on reels.
        aria = self._codes("aria-label")
        like = self._codes("Like")
        unlike = self._codes("Unlike")
        role_button = self._codes("[role=button]")
        not_found = self._codes("not-found")
        js = (
            "(()=>{"
            f"e=[...document.querySelectorAll(String.fromCharCode(42))];"
            f"a=String.fromCharCode({aria});t=String.fromCharCode({like});u=String.fromCharCode({unlike});"
            "c=e.filter(x=>x.getAttribute(a)===t);"
            f"s=String.fromCharCode({role_button});"
            "b=c.length?(c[0].closest(s)||c[0]):null;"
            f"if(!b)return String.fromCharCode({not_found});"
            "b.scrollIntoView();b.click();return t})()"
        )
        result = self._eval(js)
        return bool(result.get("ok")) and "not-found" not in json.dumps(result)

    def verify_action(self, action: str, timeout: int = 10) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            snapshot = self._snapshot()
            if action == "like":
                if re.search(r"aria-label=(Liked|Unlike)\b", snapshot):
                    return True
            elif "<div>Following</div>" in snapshot or "<div>Requested</div>" in snapshot:
                return True
            time.sleep(0.5)
        return False

    def close(self) -> None:
        if self._chrome_process is not None and self._chrome_process.poll() is None:
            self._chrome_process.terminate()


def _which(name: str) -> str | None:
    for candidate in os.environ.get("PATH", "").split(os.pathsep):
        path = Path(candidate) / name
        if path.is_file():
            return str(path)
    return None
