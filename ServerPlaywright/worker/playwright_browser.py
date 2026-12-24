from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Callable

from .config import Config


class PlaywrightBrowserClient:
    """Persistent Chromium profile driven directly by Playwright.

    This intentionally has the same small interface as BrowserClient:
    ensure_chrome/open_url/wait_for_action_button/click_follow/click_like/
    verify_action/close. It does not need OpenCLI, its daemon, or the Browser
    Bridge extension. Chrome itself still needs enough RAM; this removes the
    OpenCLI layer, not Chromium.
    """

    def __init__(self, config: Config, log: Callable[[str], None]) -> None:
        self._config = config
        self._log = log
        self._playwright = None
        self._context = None
        self._page = None

    def _page_text(self) -> str:
        if self._page is None:
            return ""
        try:
            return self._page.locator("body").inner_text(timeout=3000)
        except Exception:
            return ""

    def _snapshot_text(self) -> str:
        """A small text snapshot used by the shared state checks below."""
        if self._page is None:
            return ""
        try:
            # aria-label attributes are important for Like/Unlike detection.
            labels = self._page.evaluate(
                """() => Array.from(document.querySelectorAll('[aria-label]'))
                    .map(el => el.getAttribute('aria-label') || '').join(' ')"""
            )
        except Exception:
            labels = ""
        return f"url: {self._page.url}\n{labels}\n{self._page_text()}"

    def ensure_chrome(self) -> bool:
        if self._context is not None and self._page is not None:
            try:
                _ = self._page.url
                return True
            except Exception:
                self.close()
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            self._log(
                "Playwright is not installed in this image. Install the Server "
                f"requirements / rebuild the image first. Detail: {exc!r}"
            )
            return False

        profile_dir = Path(self._config.chrome_user_data_dir)
        profile_dir.mkdir(parents=True, exist_ok=True)
        self._log(
            f"Starting persistent Chromium profile for "
            f"@{self._config.ig_username} at {profile_dir}"
        )
        try:
            self._playwright = sync_playwright().start()
            # Use the image's Google Chrome stable. Playwright's bundled
            # Chromium is not downloaded in this deployment.
            chrome_name = self._config.chrome_bin or "google-chrome"
            executable = chrome_name if Path(chrome_name).is_absolute() else shutil.which(chrome_name)
            executable = executable or chrome_name
            launch_kwargs = {
                "user_data_dir": str(profile_dir),
                "headless": bool(self._config.headless),
                "args": ["--no-sandbox", "--disable-dev-shm-usage"],
            }
            launch_kwargs["executable_path"] = executable
            self._context = self._playwright.chromium.launch_persistent_context(**launch_kwargs)
            self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
            return True
        except Exception as exc:
            self._log(f"Could not start Chromium: {exc!r}")
            self.close()
            return False

    def open_url(self, url: str) -> bool:
        if not self.ensure_chrome() or self._page is None:
            return False
        try:
            self._page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            return True
        except Exception as exc:
            self._log(f"Playwright navigation failed: {exc!r}")
            # The page may still have loaded far enough to inspect.
            return bool(self._page.url and url.split("?")[0].rstrip("/") in self._page.url)

    def wait_for_action_button(self, action: str, timeout: int = 15) -> str:
        if not self.ensure_chrome() or self._page is None:
            return "timeout"
        deadline = time.time() + timeout
        while time.time() < deadline:
            snapshot = self._snapshot_text()
            low = snapshot.lower()
            if "page isn't available" in low or "page isnt available" in low:
                return "unavailable"
            if "log in" in low[:2000] and action not in low:
                # Header text alone is unreliable; the button checks below are
                # decisive. This comment is intentionally not a hard login gate.
                pass
            if action == "like":
                if re.search(r"aria-label=(Liked|Unlike)\b", snapshot):
                    return "already"
                if self._page.locator('[aria-label="Like"]').count() or re.search(
                    r"aria-label=Like(\s|>|/)", snapshot
                ):
                    return "ready"
            else:
                body = self._page_text()
                if "Following" in body or "Requested" in body:
                    # Scope to the profile header when possible to avoid picking
                    # up suggested-user labels elsewhere on the page.
                    header = self._header_text()
                    if "Following" in header or "Requested" in header:
                        return "already"
                if "Follow" in body and self._header_follow_button() is not None:
                    return "ready"
            self._page.wait_for_timeout(500)
        return "timeout"

    def _header_text(self) -> str:
        if self._page is None:
            return ""
        try:
            return self._page.locator("header").first.inner_text(timeout=2000)
        except Exception:
            return ""

    def _header_follow_button(self):
        if self._page is None:
            return None
        try:
            buttons = self._page.locator("header button")
            for idx in range(buttons.count()):
                button = buttons.nth(idx)
                try:
                    text = (button.inner_text(timeout=1000) or "").strip()
                except Exception:
                    continue
                if text == "Follow" or text.startswith("Follow"):
                    return button
        except Exception:
            return None
        return None

    def click_follow(self) -> bool:
        if not self.ensure_chrome() or self._page is None:
            return False
        button = self._header_follow_button()
        if button is None:
            self._log("Playwright: header Follow button not found")
            return False
        try:
            button.scroll_into_view_if_needed(timeout=5000)
            button.click(timeout=5000)
            return True
        except Exception as exc:
            self._log(f"Playwright Follow click failed: {exc!r}")
            return False

    def click_like(self) -> bool:
        if not self.ensure_chrome() or self._page is None:
            return False
        try:
            # The first visible Like is normally for the opened post/reel. The
            # surrounding element is the clickable role=button ancestor.
            locator = self._page.locator('[aria-label="Like"]').first
            if locator.count() == 0:
                self._log("Playwright: Like control not found")
                return False
            locator.scroll_into_view_if_needed(timeout=5000)
            try:
                locator.click(timeout=5000)
                return True
            except Exception:
                # Reels often have overlapping overlay/SVG layers that intercept
                # pointer events. Fall back to clicking the role=button ancestor
                # via JS, then dispatch a real centered mouse click as a second
                # fallback. The verify step afterwards is the source of truth.
                parent = locator.locator("xpath=ancestor::*[@role='button'][1]")
                if parent.count():
                    try:
                        parent.first.click(timeout=5000, force=True)
                        return True
                    except Exception:
                        pass
                try:
                    clicked = locator.evaluate(
                        """el => {
                          const target = el.closest('[role="button"]') || el;
                          target.scrollIntoView({block: 'center'});
                          target.click();
                          return true;
                        }"""
                    )
                    if clicked:
                        return True
                except Exception:
                    pass
                box = locator.bounding_box(timeout=5000)
                if box:
                    self._page.mouse.click(
                        box["x"] + box["width"] / 2,
                        box["y"] + box["height"] / 2,
                        timeout=5000,
                    )
                    return True
                raise
        except Exception as exc:
            self._log(f"Playwright Like click failed: {exc!r}")
            return False

    def verify_action(self, action: str, timeout: int = 10) -> bool:
        if self._page is None:
            return False
        deadline = time.time() + timeout
        while time.time() < deadline:
            if action == "like":
                if self._page.locator('[aria-label="Unlike"]').count() or self._page.locator(
                    '[aria-label="Liked"]'
                ).count():
                    return True
            else:
                header = self._header_text()
                if "Following" in header or "Requested" in header:
                    return True
            self._page.wait_for_timeout(500)
        return False

    def close(self) -> None:
        try:
            if self._context is not None:
                self._context.close()
        except Exception:
            pass
        try:
            if self._playwright is not None:
                self._playwright.stop()
        except Exception:
            pass
        self._context = None
        self._page = None
        self._playwright = None
