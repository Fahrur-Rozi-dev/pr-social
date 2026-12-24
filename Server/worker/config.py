from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    account_name: str
    ig_username: str
    opencli_context_id: str
    api_token: str
    service_id: int
    count: int
    unlimited: bool
    chrome_bin: str
    chrome_user_data_dir: str
    chrome_profile_directory: str
    display: str
    xvfb_screen: str
    start_vnc: bool
    novnc_password: str
    opencli_bin: str
    opencli_timeout: int
    opencli_nav_timeout: int
    headless: bool
    browser_backend: str = "opencli"
    dispatch_mode: str = "standalone"
    dashboard_base_url: str = ""
    worker_shared_token: str = ""
    worker_id: str = ""
    setup_only: bool = False
    opencli_extension_dir: str = ""
    action_delay_min: float = 20.0
    action_delay_max: float = 45.0
    cooldown_switch: int = 420
    empty_retry: int = 7200

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            account_name=os.getenv("ACCOUNT_NAME", "whatifaioffic").strip(),
            ig_username=os.getenv("IG_USERNAME", "whatifaioffic").strip().lstrip("@"),
            opencli_context_id=os.getenv("OPENCLI_CONTEXT_ID", "").strip(),
            api_token=os.getenv("PRSOCIAL_API_TOKEN", "").strip(),
            service_id=int(os.getenv("SERVICE_ID", "1") or "1"),
            count=max(1, int(os.getenv("COUNT", "1") or "1")),
            unlimited=_bool("UNLIMITED", False),
            chrome_bin=os.getenv("CHROME_BIN", "google-chrome").strip() or "google-chrome",
            chrome_user_data_dir=os.getenv(
                "CHROME_USER_DATA_DIR", "/data/chrome-profiles/whatifaioffic"
            ).strip(),
            chrome_profile_directory=os.getenv("CHROME_PROFILE_DIRECTORY", "Default").strip(),
            display=os.getenv("DISPLAY", ":99").strip() or ":99",
            xvfb_screen=os.getenv("XVFB_SCREEN", "1280x900x24").strip(),
            start_vnc=_bool("START_VNC", False),
            novnc_password=os.getenv("NOVNC_PASSWORD", ""),
            opencli_bin=os.getenv("OPENCLI_BIN", "opencli").strip() or "opencli",
            opencli_timeout=max(5, int(os.getenv("OPENCLI_TIMEOUT", "30") or "30")),
            opencli_nav_timeout=max(
                10, int(os.getenv("OPENCLI_NAV_TIMEOUT", "90") or "90")
            ),
            headless=_bool("HEADLESS", False),
            browser_backend=os.getenv("BROWSER_BACKEND", "opencli").strip().lower() or "opencli",
            dispatch_mode=os.getenv("DISPATCH_MODE", "standalone").strip().lower() or "standalone",
            dashboard_base_url=os.getenv("DASHBOARD_BASE_URL", "").strip().rstrip("/"),
            worker_shared_token=os.getenv("WORKER_SHARED_TOKEN", "").strip(),
            worker_id=os.getenv("WORKER_ID", "").strip(),
            setup_only=_bool("SETUP_ONLY", False),
            opencli_extension_dir=os.getenv("OPENCLI_EXTENSION_DIR", "").strip(),
            action_delay_min=max(
                0.0, float(os.getenv("ACTION_DELAY_MIN", "20") or "20")
            ),
            action_delay_max=max(
                0.0, float(os.getenv("ACTION_DELAY_MAX", "45") or "45")
            ),
            cooldown_switch=max(
                0, int(os.getenv("COOLDOWN_SWITCH_SECONDS", "420") or "420")
            ),
            empty_retry=max(
                0, int(os.getenv("EMPTY_RETRY_SECONDS", "7200") or "7200")
            ),
        )

    def validate(self) -> None:
        if self.browser_backend != "opencli":
            raise ValueError("This Server folder is locked to BROWSER_BACKEND=opencli")
        if self.dispatch_mode == "remote":
            if not self.dashboard_base_url:
                raise ValueError("DASHBOARD_BASE_URL is required in remote dispatch mode")
            if not self.worker_shared_token:
                raise ValueError("WORKER_SHARED_TOKEN is required in remote dispatch mode")
            if not self.worker_id:
                raise ValueError("WORKER_ID is required in remote dispatch mode")
        elif self.dispatch_mode == "standalone":
            if not self.api_token:
                raise ValueError("PRSOCIAL_API_TOKEN is required")
        else:
            raise ValueError("DISPATCH_MODE must be 'standalone' or 'remote'")
        if not self.opencli_context_id and self.dispatch_mode != "remote":
            raise ValueError("OPENCLI_CONTEXT_ID is required for the opencli backend")
        if not self.ig_username:
            raise ValueError("IG_USERNAME is required")
