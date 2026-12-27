"""Paths, scheduling constants, and the global token fallback.

Kept in sync with the web dashboard / VM worker scheduling rules.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "accounts.json"
LOG_DIR = ROOT / "logs"
PENDING_PATH = LOG_DIR / "pending_assignments.json"
TASKS_URL = "https://pr.social/tasks"
EXTENSION_URL = ("https://chromewebstore.google.com/detail/opencli/"
                 "ildkmabpimmkaediidaifkhjpohdnifk")

# Scheduling rules — kept in sync with the web dashboard / worker.
ACTION_DELAY_MIN = 20.0        # random delay before each click, seconds
ACTION_DELAY_MAX = 45.0
COOLDOWN_SWITCH = 420          # waits longer than this park the task (7 min)
EMPTY_RETRY = 7200             # `empty` always backs off 2h
MAX_PARALLEL = 2               # local PC is weak: max 2 accounts at once
SESSION_END_GAP = 90           # stop pulling new orders this long before session end
SESSION_DEFAULT_HOURS = 5      # local PC is only on ~4-5h/day
NEW_GUARD_FOLLOW_LIMIT = 5     # new-account: follows before the long rest
NEW_GUARD_REST = 12 * 3600     # 12h follow rest after the guard limit
SUSPENDED_REASONS = {"ig_gone", "account_suspended", "account_not_found"}
# Empirically verified from extension storage: contextId -> Chrome profile dir.
KNOWN_PROFILE_DIRS = {"d986q28w": "Profile 12", "vpat2627": "Profile 18"}
# API keys shown in the API-key dropdown (labels masked; tokens stay local —
# paste your own key here or via the UI, never commit real tokens).
KNOWN_API_KEYS = [
    ("prsa_…546b (rafizay0 + whatifaioffic)", ""),
    ("prsa_…9f17 (akun baru — key awal)", ""),
    ("prsa_…cc97 (myyyu lama)", ""),
]


def _global_api_token() -> str:
    """Fallback token: the dashboard's global PRSOCIAL_API_TOKEN (local env)."""
    candidates = [
        ROOT / "dashboard" / ".env.local",
        ROOT / ".env",
        ROOT.parent / ".env.local",
    ]
    for path in candidates:
        try:
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("PRSOCIAL_API_TOKEN="):
                    value = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if value:
                        return value
        except Exception:
            continue
    return os.getenv("PRSOCIAL_API_TOKEN", "").strip()


GLOBAL_API_TOKEN = _global_api_token()
