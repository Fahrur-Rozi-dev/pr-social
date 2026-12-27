"""accounts.json bindings and pending assignments storage."""
import json
import threading
import time
from pathlib import Path

from .config import CONFIG_PATH, KNOWN_PROFILE_DIRS, PENDING_PATH


def standard_user_data() -> str:
    return str(Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "User Data")


def load_bindings() -> list[dict]:
    bindings: list[dict] = []
    file_existed = CONFIG_PATH.is_file()
    if file_existed:
        try:
            for b in json.loads(CONFIG_PATH.read_text(encoding="utf-8")):
                if isinstance(b, dict) and b.get("name") and b.get("context"):
                    bindings.append({
                        "name": str(b["name"]).strip(),
                        "context": str(b["context"]).strip(),
                        "api_token": str(b.get("api_token") or ""),
                        "ig_username": str(b.get("ig_username") or ""),
                        "user_data_dir": str(b.get("user_data_dir") or standard_user_data()),
                        "profile_dir": str(b.get("profile_dir") or ""),
                        "new_guard_follows": int(b.get("new_guard_follows") or 0),
                        "new_guard_done": int(b.get("new_guard_done", 1) or 1),
                        "follow_cooldown_until": str(b.get("follow_cooldown_until") or ""),
                        "like_cooldown_until": str(b.get("like_cooldown_until") or ""),
                        "suspended": int(b.get("suspended") or 0),
                    })
        except Exception:
            bindings = []
    if not bindings and not file_existed:
        bindings = [{"name": "myyyu", "context": "d986q28w", "api_token": "",
                     "ig_username": "fluxxy_234",
                     "user_data_dir": standard_user_data(), "profile_dir": "Profile 12",
                     "new_guard_follows": 0, "new_guard_done": 1,
                     "follow_cooldown_until": "", "like_cooldown_until": "", "suspended": 0}]
    changed = False
    for b in bindings:
        known = KNOWN_PROFILE_DIRS.get(b["context"])
        if known and b["profile_dir"] != known:
            b["profile_dir"] = known
            changed = True
    changed2 = False
    for b in bindings:
        if isinstance(b, dict) and (
            "new_guard_done" not in b or "suspended" not in b
            or "follow_cooldown_until" not in b or "like_cooldown_until" not in b
            or "new_guard_follows" not in b
        ):
            b.setdefault("new_guard_follows", 0)
            b.setdefault("new_guard_done", 1)
            b.setdefault("follow_cooldown_until", "")
            b.setdefault("like_cooldown_until", "")
            b.setdefault("suspended", 0)
            changed2 = True
    if changed or changed2 or not CONFIG_PATH.is_file():
        CONFIG_PATH.write_text(json.dumps(bindings, indent=2), encoding="utf-8")
    return bindings


def save_bindings(bindings: list[dict]) -> None:
    CONFIG_PATH.write_text(json.dumps(bindings, indent=2), encoding="utf-8")


class PendingStore:
    """Order assignments that were pulled but not yet checked."""

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def load(self) -> dict:
        try:
            return json.loads(PENDING_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def save(self, data: dict) -> None:
        try:
            PENDING_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def add(self, binding: dict, order: dict, ig: str) -> None:
        oid = str(order.get("order_id") or order.get("id") or "")
        if not oid:
            return
        with self._lock:
            data = self.load()
            data[oid] = {
                "order_id": order.get("order_id") or order.get("id"),
                "binding": binding.get("name"),
                "context": binding.get("context"),
                "account": order.get("account") or ig,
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
