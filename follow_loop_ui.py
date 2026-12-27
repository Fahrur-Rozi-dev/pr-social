"""PR Social Task Runner (API-first).

Semua urusan order/status/report lewat Worker API (HTTP) dari dalam app ini.
Browser hanya dibuka on-demand per akun saat mengeksekusi aksi (follow/like)
di Chrome profile akun tersebut, memakai satu tab otomasi yang dipakai ulang.
Info akun, tasks_completed, order aktif, dan hasil tampil di UI — tidak perlu
membuka tab pr.social sama sekali.

Binding akun <-> Chrome profile tersimpan di accounts.json:
{name, context (profile OpenCLI), api_token, ig_username, user_data_dir, profile_dir}
1 Chrome profile = 1 akun pr.social = 1 akun Instagram ter-link lewat API key-nya.
Jalankan: python follow_loop_ui.py  (atau double-click run-ui.bat)
"""
import ctypes
import json
import os
import queue
import random
import re
import shutil
import subprocess
import threading
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

try:
    import requests
except Exception:  # pragma: no cover - requests is present in the supported env
    requests = None  # type: ignore
from tkinter import messagebox, scrolledtext, ttk

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000002
ES_DISPLAY_REQUIRED = 0x00000001


def set_keep_awake(on: bool) -> None:
    if not hasattr(ctypes, "windll"):
        return
    flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if on else ES_CONTINUOUS
    ctypes.windll.kernel32.SetThreadExecutionState(flags)


CONFIG_PATH = Path(__file__).resolve().parent / "accounts.json"
LOG_DIR = Path(__file__).resolve().parent / "logs"
PENDING_PATH = LOG_DIR / "pending_assignments.json"
TASKS_URL = "https://pr.social/tasks"
API_BASE = "https://api.pr.social/api/v1"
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
        Path(__file__).resolve().parent / "dashboard" / ".env.local",
        Path(__file__).resolve().parent / ".env",
        Path(__file__).resolve().parent.parent / ".env.local",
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


# Suppress console windows from .cmd shims (opencli.cmd otherwise flashes a
# cmd window on every subprocess call, e.g. each snapshot poll).
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def standard_user_data() -> str:
    return str(Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "User Data")


def chrome_exe() -> str | None:
    candidates = [
        Path(os.environ.get("ProgramFiles", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return shutil.which("chrome")


def opencli_exe() -> str:
    found = shutil.which("opencli")
    if found:
        return found
    try:
        prefix = subprocess.run(["npm", "prefix", "-g"], capture_output=True,
                                text=True, timeout=15, creationflags=CREATE_NO_WINDOW).stdout.strip()
        candidate = Path(prefix) / "opencli.cmd"
        if candidate.is_file():
            return str(candidate)
    except Exception:
        pass
    return r"E:\npm-global\opencli.cmd"


def profile_list() -> list[dict]:
    try:
        env = dict(os.environ)
        env["PATH"] = r"E:\npm-global;" + env.get("PATH", "")
        out = subprocess.run([opencli_exe(), "profile", "list"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=15, env=env,
                             creationflags=CREATE_NO_WINDOW)
        return json.loads(out.stdout).get("data", {}).get("profiles", [])
    except Exception:
        return []


def connected_contexts() -> set[str]:
    ids: set[str] = set()
    for p in profile_list():
        if p.get("connected"):
            for key in ("contextId", "alias", "name"):
                if isinstance(p.get(key), str) and p[key].strip():
                    ids.add(p[key].strip())
    return ids


def discover_profile_dirs(user_data: str) -> list[tuple[str, str]]:
    try:
        data = json.loads((Path(user_data) / "Local State").read_text(encoding="utf-8"))
        cache = data.get("profile", {}).get("info_cache", {})
    except Exception:
        return [("Default", "Default")]

    def sort_key(item: tuple[str, str]) -> tuple[int, int, str]:
        d = item[0]
        if d == "Default":
            return (0, 0, d)
        m = re.search(r"(\d+)$", d)
        return (1, int(m.group(1)) if m else 9999, d)

    pairs = [(d, str(info.get("name") or d)) for d, info in cache.items()]
    return sorted(pairs, key=sort_key) or [("Default", "Default")]


# -- Worker API client (stdlib only) -------------------------------------------

def api_call(token: str, method: str, path: str, params: dict | None = None,
             body: dict | None = None, timeout: int = 30) -> dict:
    q = {"api_token": token}
    if params:
        q.update(params)
    url = f"{API_BASE}{path}"
    if requests is not None:
        try:
            resp = requests.request(method, url, params=q, json=body,
                                    headers={"Content-Type": "application/json"},
                                    timeout=timeout)
            try:
                return resp.json()
            except Exception:
                return {"error": f"http_{resp.status_code}"}
        except Exception as e:
            return {"error": f"request_failed: {e}"}
    # Fallback: urllib defaults to a Python-urllib User-Agent, which the API
    # gateway rejects (Cloudflare 1010) — send a browser UA instead.
    full_url = url + "?" + urllib.parse.urlencode(q)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url=full_url, data=data, method=method, headers={
        "Content-Type": "application/json",
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return {"error": f"http_{e.code}"}
    except Exception as e:
        return {"error": f"request_failed: {e}"}


def api_accounts(token: str) -> list[dict]:
    r = api_call(token, "GET", "/accounts", {"page": 1, "limit": 100})
    return r.get("accounts", []) if isinstance(r, dict) else []


def api_link_account(token: str, ig_username: str) -> dict:
    """Link a not-yet-linked IG account to this key (POST /accounts/add)."""
    return api_call(token, "POST", "/accounts/add",
                    body={"platform": "instagram", "usernames": [ig_username]})


def api_services(token: str) -> list[dict]:
    r = api_call(token, "GET", "/services")
    return r.get("services", []) if isinstance(r, dict) else []


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.log_queue: queue.Queue = queue.Queue()
        self._cancel = threading.Event()
        self._running = False
        self._keepalive_on = False
        self._dir_map: dict[str, str] = {}
        self._profile_map: dict[str, str] = {}
        self._service_map: dict[str, dict] = {}
        self._editing_name: str | None = None
        self._row_vars: list[dict] = []
        self._last_action: dict[str, float] = {}
        self._pending_lock = threading.Lock()
        # Persistent log file (line-buffered + flushed per line): everything the
        # UI shows is also on disk, so killing the UI never loses order IDs.
        LOG_DIR.mkdir(exist_ok=True)
        self._logfile = open(LOG_DIR / f"app-{time.strftime('%Y%m%d-%H%M%S')}.log",
                             "a", encoding="utf-8", buffering=1)

        root.title("PR.Social Follow Runner")
        root.geometry("760x720")
        root.minsize(560, 480)

        main = ttk.Frame(root, padding=14)
        main.pack(fill="both", expand=True)

        header = ttk.Frame(main)
        header.pack(fill="x")
        tk.Label(header, text="PR Social Task Runner",
                 font=("TkDefaultFont", 14, "bold")).pack(side="left")
        self.keepalive_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(header, text="Jangan sampai sleep",
                        variable=self.keepalive_var).pack(side="right")
        self.daemon_var = tk.BooleanVar(value=False)
        self.daemon_toggle = ttk.Checkbutton(header, text="Daemon OpenCLI",
                                             variable=self.daemon_var, command=self.toggle_daemon)
        self.daemon_toggle.pack(side="right", padx=(0, 8))

        settings = ttk.Frame(main)
        settings.pack(fill="x", pady=(12, 0))
        ttk.Label(settings, text="Layanan:").pack(side="left")
        self.service_var = tk.StringVar()
        self.service_combo = ttk.Combobox(settings, textvariable=self.service_var, width=34)
        self.service_combo.pack(side="left", padx=(8, 0))
        ttk.Label(settings, text="Jumlah task per akun:").pack(side="left", padx=(16, 0))
        self.count_var = tk.StringVar(value="1")
        ttk.Spinbox(settings, from_=1, to=1000, width=6,
                    textvariable=self.count_var).pack(side="left", padx=(8, 0))
        self.unlimited_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(settings, text="Jalan terus (unlimited)",
                        variable=self.unlimited_var).pack(side="left", padx=(16, 0))
        ttk.Label(settings, text="Durasi sesi (jam):").pack(side="left", padx=(16, 0))
        self.session_hours_var = tk.StringVar(value=str(SESSION_DEFAULT_HOURS))
        ttk.Spinbox(settings, from_=1, to=12, width=4,
                    textvariable=self.session_hours_var).pack(side="left", padx=(8, 0))

        acc_frame = ttk.LabelFrame(main, text="Pilih akun yang mau dijalankan (centang)")
        acc_frame.pack(fill="x", pady=(14, 0))
        self.rows_frame = ttk.Frame(acc_frame)
        self.rows_frame.pack(fill="x", padx=8, pady=8)
        acc_btns = ttk.Frame(acc_frame)
        acc_btns.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(acc_btns, text="+ Tambah Akun", command=self._show_add_form).pack(side="left")
        ttk.Button(acc_btns, text="Muat Ulang Status", command=self._refresh_statuses).pack(side="left", padx=(8, 0))

        self.form_frame = ttk.LabelFrame(main, text="Tambah / Edit Akun")
        self.form = ttk.Frame(self.form_frame)
        self.form.pack(fill="x")   # inner frame must be packed or the form collapses to 1px

        row_a = ttk.Frame(self.form)
        row_a.pack(fill="x", padx=8, pady=(8, 0))
        ttk.Label(row_a, text="Nama akun:").pack(side="left")
        self.name_var = tk.StringVar()
        ttk.Entry(row_a, textvariable=self.name_var, width=16).pack(side="left", padx=(6, 14))
        ttk.Label(row_a, text="Profile Chrome:").pack(side="left")
        self.profile_var = tk.StringVar()
        self.profile_combo = ttk.Combobox(row_a, textvariable=self.profile_var, width=28)
        self.profile_combo.pack(side="left", padx=(6, 8))
        ttk.Button(row_a, text="Muat Profile", command=self._refresh_detected_profiles).pack(side="left")

        row_b = ttk.Frame(self.form)
        row_b.pack(fill="x", padx=8, pady=(8, 0))
        ttk.Label(row_b, text="API Key:").pack(side="left")
        self.token_var = tk.StringVar()
        self._api_key_map: dict[str, str] = {}
        self.token_combo = ttk.Combobox(row_b, textvariable=self.token_var, width=52)
        self.token_combo.pack(side="left", fill="x", expand=True, padx=(6, 0))

        row_c = ttk.Frame(self.form)
        row_c.pack(fill="x", padx=8, pady=(8, 0))
        ttk.Label(row_c, text="Username IG:").pack(side="left")
        self.ig_var = tk.StringVar()
        ttk.Entry(row_c, textvariable=self.ig_var, width=18).pack(side="left", padx=(6, 14))
        ttk.Label(row_c, text="Direktori Chrome:").pack(side="left")
        self.dir_var = tk.StringVar()
        self.dir_combo = ttk.Combobox(row_c, textvariable=self.dir_var, width=22)
        self.dir_combo.pack(side="left", padx=(6, 14))
        self.advanced_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(row_c, text="Pengaturan lanjutan", variable=self.advanced_var,
                        command=self._toggle_advanced).pack(side="left")

        self.advanced_frame = ttk.Frame(self.form)
        adv_row = ttk.Frame(self.advanced_frame)
        adv_row.pack(fill="x", padx=8, pady=(8, 0))
        ttk.Label(adv_row, text="Folder Chrome:").pack(side="left")
        self.userdata_var = tk.StringVar(value=standard_user_data())
        ttk.Entry(adv_row, textvariable=self.userdata_var).pack(side="left", fill="x", expand=True, padx=(6, 0))
        adv_row.bind("<FocusOut>", lambda _e: self._refresh_dirs())

        row_d = ttk.Frame(self.form)
        row_d.pack(fill="x", padx=8, pady=(10, 8))
        ttk.Button(row_d, text="Simpan Akun", command=self._save_binding).pack(side="left")
        ttk.Button(row_d, text="Batal", command=self._hide_form).pack(side="left", padx=(8, 0))

        self.ext_link = ttk.Label(
            main, text="Baru membuat profile? Pasang ekstensi OpenCLI di sini",
            foreground="blue", cursor="hand2", font=("TkDefaultFont", 9, "underline"))
        self.ext_link.pack(anchor="w", pady=(8, 0))
        self.ext_link.bind("<Button-1>", lambda _e: webbrowser.open(EXTENSION_URL))

        btn_row = ttk.Frame(main)
        btn_row.pack(fill="x", pady=(12, 0))
        self.start_btn = ttk.Button(btn_row, text="Start Task", command=self.start_run)
        self.start_btn.pack(side="left", fill="x", expand=True)
        self.stop_btn = ttk.Button(btn_row, text="Berhenti", command=self.stop_run, state="disabled")
        self.stop_btn.pack(side="left", padx=(8, 0))

        self.status_var = tk.StringVar(value="Idle")
        ttk.Label(main, textvariable=self.status_var).pack(anchor="w", pady=(8, 0))
        self.countdown_var = tk.StringVar(value="")
        tk.Label(main, textvariable=self.countdown_var,
                 font=("TkDefaultFont", 11, "bold"), foreground="#B45309").pack(anchor="w", pady=(2, 0))

        log_frame = ttk.LabelFrame(main, text="Log")
        log_frame.pack(fill="both", expand=True, pady=(8, 0))
        self.log = scrolledtext.ScrolledText(log_frame, wrap="word", state="disabled",
                                             font=("Consolas", 10))
        self.log.pack(fill="both", expand=True, padx=6, pady=6)

        self.bindings: list[dict] = self._load_bindings()
        self._refresh_dirs()
        self._rebuild_rows()
        self._append(f"App mulai — binding: {', '.join(b['name'] + '(' + b['context'] + ')' for b in self.bindings)} "
                     f"| log: {self._logfile.name}\n")
        self._log_pending_on_startup()
        root.after(400, self._refresh_all)
        root.after(500, self._update_daemon_btn)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # -- bindings ---------------------------------------------------------------
    def _load_bindings(self) -> list[dict]:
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

    def _save_bindings(self) -> None:
        CONFIG_PATH.write_text(json.dumps(self.bindings, indent=2), encoding="utf-8")

    def _rebuild_rows(self, checked_names: set[str] | None = None) -> None:
        for w in self.rows_frame.winfo_children():
            w.destroy()
        self._row_vars = []
        if not self.bindings:
            ttk.Label(self.rows_frame, text="(belum ada akun — klik Tambah Akun)").pack(anchor="w")
            return
        for b in self.bindings:
            checked = (len(self.bindings) == 1) if checked_names is None else (b["name"] in checked_names)
            var = tk.BooleanVar(value=checked)
            row = ttk.Frame(self.rows_frame)
            row.pack(fill="x", pady=2)
            ttk.Checkbutton(row, text=b["name"], variable=var).pack(side="left")
            sub = b["ig_username"] or b["context"]
            ttk.Label(row, text=f"@{sub}" if sub and not sub.startswith("@") else sub,
                      foreground="gray").pack(side="left", padx=(6, 0))
            status = tk.StringVar(value="Memeriksa...")
            status_lbl = ttk.Label(row, textvariable=status)
            status_lbl.pack(side="left", padx=(12, 0))
            ttk.Button(row, text="Edit", width=7,
                       command=lambda bb=b: self._edit_binding(bb)).pack(side="right")
            ttk.Button(row, text="Hapus", width=7,
                       command=lambda bb=b: self._delete_binding(bb)).pack(side="right", padx=(0, 6))
            self._row_vars.append({"binding": b, "check": var,
                                   "status": status, "status_label": status_lbl})

    def _selected_bindings(self) -> list[dict]:
        return [r["binding"] for r in self._row_vars if r["check"].get()]

    def _checked_names(self) -> set[str]:
        return {r["binding"]["name"] for r in self._row_vars if r["check"].get()}

    # -- status / services refresh ---------------------------------------------
    def _refresh_all(self) -> None:
        self._refresh_services()
        self._refresh_statuses()

    def _refresh_services(self) -> None:
        token = next((b["api_token"] for b in self.bindings if b.get("api_token")), "") or GLOBAL_API_TOKEN
        if not token:
            return
        services = api_services(token)
        self._service_map = {}
        labels = []
        for s in services:
            sid = s.get("service_id")
            label = f"{s.get('name', sid)} (${s.get('reward', '?')})"
            self._service_map[label] = s
            labels.append(label)
        self.service_combo.configure(values=labels)
        if labels and self.service_var.get() not in self._service_map:
            follow = next((l for l in labels if "Follow" in l), labels[0])
            self.service_var.set(follow)

    def _refresh_statuses(self) -> None:
        connected = connected_contexts()
        changed = False
        for r in self._row_vars:
            b = r["binding"]
            parts: list[str] = []
            ok = True
            eff_token = b.get("api_token") or GLOBAL_API_TOKEN
            if eff_token:
                accts = api_accounts(eff_token)
                match = next((a for a in accts if a.get("username") == b.get("ig_username")), None)
                if match is None and accts:
                    match = accts[0]
                if match:
                    if not b.get("ig_username") and match.get("username"):
                        b["ig_username"] = match["username"]
                        changed = True
                    parts.append(f"API ok • @{match.get('username')} • selesai {match.get('tasks_completed', 0)}")
                else:
                    parts.append("API: tidak ada akun ter-link")
                    ok = False
            else:
                parts.append("API key kosong")
                ok = False
            chrome_ok = b["context"] in connected
            parts.append("Chrome terhubung" if chrome_ok else "Chrome tidak terbuka")
            r["status"].set(" • ".join(parts))
            r["status_label"].configure(foreground="green" if (ok and chrome_ok) else "gray")
        if changed:
            self._save_bindings()

    # -- profile dirs / form ------------------------------------------------------
    def _refresh_dirs(self, keep_dir: str = "") -> None:
        pairs = discover_profile_dirs(self.userdata_var.get())
        self._dir_map = {}
        labels = []
        for d, name in pairs:
            label = d if name == d else f"{d} ({name})"
            self._dir_map[label] = d
            labels.append(label)
        self.dir_combo.configure(values=labels)
        if keep_dir:
            self.dir_var.set(self._label_for_dir(keep_dir))
        elif labels and self.dir_var.get() not in self._dir_map:
            self.dir_var.set(labels[0])

    def _label_for_dir(self, directory: str) -> str:
        for label, d in self._dir_map.items():
            if d == directory:
                return label
        return directory

    def _resolve_dir(self) -> str:
        text = self.dir_var.get().strip()
        return self._dir_map.get(text, text)

    def _refresh_detected_profiles(self) -> None:
        profs = profile_list()
        self._profile_map = {}
        labels = []
        for p in profs:
            ident = str(p.get("alias") or p.get("contextId") or "")
            if not ident:
                continue
            suffix = "Terhubung" if p.get("connected") else "Tidak terhubung"
            label = f"{ident} — {suffix}"
            self._profile_map[label] = ident
            labels.append(label)
        self.profile_combo.configure(values=labels)
        if labels and self.profile_var.get() not in self._profile_map:
            bound = {b["context"] for b in self.bindings}
            pick = next((l for l in labels if self._profile_map[l] not in bound), labels[0])
            self.profile_var.set(pick)
        self._append(f"Profile terdeteksi: {len(labels)}\n")

    def _toggle_advanced(self) -> None:
        if self.advanced_var.get():
            self.advanced_frame.pack(fill="x", padx=8, pady=(0, 4))
        else:
            self.advanced_frame.pack_forget()

    def _api_key_options(self) -> dict[str, str]:
        opts: dict[str, str] = {}
        for label, tok in KNOWN_API_KEYS:
            opts[label] = tok
        for b in getattr(self, "bindings", []):
            tok = (b.get("api_token") or "").strip()
            if tok and tok not in opts.values():
                label = f"prsa_…{tok[-4:]} ({b.get('name', '')})" if tok.startswith("prsa_") and len(tok) > 9 else tok
                opts[label] = tok
        return opts

    def _label_for_token(self, tok: str) -> str:
        tok = (tok or "").strip()
        for label, val in self._api_key_options().items():
            if val == tok:
                return label
        return tok

    def _refresh_api_key_options(self) -> None:
        self._api_key_map = self._api_key_options()
        self.token_combo.configure(values=list(self._api_key_map.keys()))
        cur = self.token_var.get().strip()
        if cur:
            lab = self._label_for_token(cur)
            if lab != cur:
                self.token_var.set(lab)

    def _show_form(self) -> None:
        # Pack BEFORE the extension link (right below the account list), not at
        # the very bottom after the log where it would be clipped off-screen.
        self.form_frame.pack(fill="x", pady=(10, 0), before=self.ext_link)
        self._refresh_detected_profiles()
        self._refresh_dirs()
        self._refresh_api_key_options()

    def _hide_form(self) -> None:
        self.form_frame.pack_forget()
        self._editing_name = None

    def _show_add_form(self) -> None:
        self._editing_name = None
        self.name_var.set("")
        self.profile_var.set("")
        self.token_var.set("")
        self.ig_var.set("")
        self.userdata_var.set(standard_user_data())
        self.advanced_var.set(False)
        self.advanced_frame.pack_forget()
        self._show_form()
        self.dir_var.set(self._label_for_dir("Default"))

    def _edit_binding(self, binding: dict) -> None:
        self._editing_name = binding["name"]
        self.name_var.set(binding["name"])
        self.token_var.set(binding.get("api_token", ""))
        self.ig_var.set(binding.get("ig_username", ""))
        self.userdata_var.set(binding["user_data_dir"])
        custom = binding["user_data_dir"].strip().lower() != standard_user_data().strip().lower()
        self.advanced_var.set(custom)
        if custom:
            self.advanced_frame.pack(fill="x", padx=8, pady=(0, 4))
        self._show_form()
        self.dir_var.set(self._label_for_dir(binding["profile_dir"]))
        self.profile_var.set(binding["context"])
        for label, ident in self._profile_map.items():
            if ident == binding["context"]:
                self.profile_var.set(label)
                break

    def _save_binding(self) -> None:
        name = self.name_var.get().strip()
        ctx_text = self.profile_var.get().strip()
        ctx = self._profile_map.get(ctx_text, ctx_text)
        if not name or not ctx:
            self.status_var.set("Isi Nama akun dan pilih Profile-nya dulu")
            return
        tok_text = self.token_var.get().strip()
        api_token = getattr(self, "_api_key_map", {}).get(tok_text, tok_text)
        binding = {
            "name": name,
            "context": ctx,
            "api_token": api_token,
            "ig_username": self.ig_var.get().strip().lstrip("@"),
            "user_data_dir": self.userdata_var.get().strip() or standard_user_data(),
            "profile_dir": self._resolve_dir(),
        }
        replaced = False
        for i, b in enumerate(self.bindings):
            if b["name"] == (self._editing_name or name):
                self.bindings[i] = binding
                replaced = True
                break
        if not replaced:
            self.bindings.append(binding)
        self._save_bindings()
        checked = self._checked_names() | {name}
        self._rebuild_rows(checked_names=checked)
        self._hide_form()
        self._refresh_all()
        self.status_var.set(f"Akun tersimpan: {name}")
        self._append(f"Akun disimpan: {name} -> {ctx}\n")

    def _delete_binding(self, binding: dict) -> None:
        if not messagebox.askyesno("Hapus akun", f"Hapus binding {binding['name']}?"):
            return
        checked = self._checked_names()
        self.bindings = [b for b in self.bindings if b["name"] != binding["name"]]
        self._save_bindings()
        self._rebuild_rows(checked_names=checked - {binding["name"]})
        self._refresh_statuses()
        self._append(f"Akun dihapus: {binding['name']}\n")

    # -- OpenCLI helpers -----------------------------------------------------------
    def _run_opencli(self, args: list[str], timeout: int = 30) -> dict:
        env = dict(os.environ)
        env["PATH"] = r"E:\npm-global;" + env.get("PATH", "")
        try:
            out = subprocess.run([opencli_exe(), *args], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=timeout, env=env,
                                 creationflags=CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            # Navigation may have completed in the browser even though the CLI
            # response was slow (observed with several parallel profiles).
            return {"ok": False, "error": "cli_timeout", "timeout": timeout}
        try:
            return json.loads(out.stdout.strip().splitlines()[-1]) if out.stdout.strip() else {}
        except Exception:
            return {"ok": False, "raw": out.stdout + out.stderr}

    def _oc(self, profile: str, *args: str, timeout: int = 30) -> dict:
        return self._run_opencli(["--profile", profile, "browser", *args], timeout=timeout)

    def _snapshot(self, profile: str, session: str) -> str:
        r = self._oc(profile, "state", "--session", session)
        return r.get("data", {}).get("snapshot", "") if isinstance(r, dict) else ""

    def _sleep_poll(self, seconds: float, label: str | None = None) -> bool:
        """Interruptible sleep; returns False if cancelled. With a label, posts
        countdown updates (remaining seconds) to the UI every 0.5s."""
        end = time.time() + seconds
        while time.time() < end:
            if self._cancel.is_set():
                if label:
                    self.log_queue.put(("countdown", 0, label))
                return False
            if label:
                self.log_queue.put(("countdown", max(0.0, end - time.time()), label))
            time.sleep(min(0.5, max(0.05, end - time.time())))
        if label:
            self.log_queue.put(("countdown", 0, label))
        return not self._cancel.is_set()

    def _js_click_text(self, profile: str, session: str, text: str) -> bool:
        codes = ",".join(str(ord(c)) for c in text)
        btn = "98,117,116,116,111,110"
        js = (f"(()=>{{e=[...document.querySelectorAll(String.fromCharCode({btn}))];"
              f"t=String.fromCharCode({codes});"
              "b=e.find(x=>x.textContent.trim()===t)||e.find(x=>x.textContent.trim().startsWith(t))"
              "||e.find(x=>x.textContent.includes(t));"
              "if(!b)return String.fromCharCode(110,111,116,45,102,111,117,110,100);"
              "b.scrollIntoView();b.click();return b.textContent.trim().slice(0,60)})()")
        r = self._run_opencli(["--profile", profile, "browser", "eval", "--session", session, js])
        return bool(r.get("ok")) and "not-found" not in json.dumps(r)

    def _js_click_like(self, profile: str, session: str) -> bool:
        # "*" (all elements): the like icon is an <svg aria-label=Like> inside a
        # div[role=button], not a <button> - searching buttons only finds nothing.
        btn = "42"
        aria = "97,114,105,97,45,108,97,98,101,108"
        like = "76,105,107,101"
        liked = "76,105,107,101,100"
        nf = "110,111,116,45,102,111,117,110,100"
        js = (f"(()=>{{e=[...document.querySelectorAll(String.fromCharCode({btn}))];"
              f"a=String.fromCharCode({aria});t=String.fromCharCode({like});d=String.fromCharCode({liked});"
              "c=e.filter(x=>x.getAttribute(a)===t);"
              "s=String.fromCharCode(91,114,111,108,101,61,98,117,116,116,111,110,93);"
              "b=c.length?(c[0].closest(s)||c[0]):null;"
              f"if(!b)return String.fromCharCode({nf});b.scrollIntoView();b.click();return t}})()")
        r = self._run_opencli(["--profile", profile, "browser", "eval", "--session", session, js])
        return bool(r.get("ok")) and "not-found" not in json.dumps(r)

    # -- auto-open Chrome ------------------------------------------------------------
    def ensure_open(self, binds: list[dict], timeout_sec: int = 60) -> bool:
        connected = connected_contexts()
        missing = [b for b in binds if b["context"] not in connected]
        if not missing:
            self._log("Semua Chrome akun terpilih sudah terhubung.\n")
            return True
        exe = chrome_exe()
        if not exe:
            self._log("chrome.exe tidak ditemukan, tidak bisa membuka Chrome otomatis.\n")
            return False
        for b in missing:
            args = [exe, f"--user-data-dir={b['user_data_dir']}"]
            if b["profile_dir"]:
                args.append(f"--profile-directory={b['profile_dir']}")
            else:
                self._log(f"WARNING: direktori profile untuk {b['name']} kosong, "
                          "membuka profile default folder tersebut.\n")
            args += ["--new-window", TASKS_URL]
            self._log(f"Membuka Chrome untuk {b['name']} ({b['context']})...\n")
            try:
                subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception as exc:
                self._log(f"Gagal membuka Chrome: {exc}\n")
                return False
            time.sleep(1)
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            if self._cancel.is_set():
                return False
            connected = connected_contexts()
            missing = [b for b in binds if b["context"] not in connected]
            if not missing:
                self._log("Semua Chrome akun terpilih sudah terhubung.\n")
                return True
            if not self._sleep_poll(2):
                return False
        names = ", ".join(f"{b['name']} ({b['context']})" for b in missing)
        self._log(f"Timeout menunggu Chrome terhubung: {names}. Pastikan ekstensi OpenCLI "
                  "terinstall + sudah login di profile tsb, dan direktori profile-nya benar.\n")
        return False

    # -- API runner ------------------------------------------------------------------
    def _log(self, text: str) -> None:
        self.log_queue.put(text)

    def _wait_service_delay(self, ig: str) -> bool:
        # Human-like random delay before EVERY click (same rule as the web worker).
        delay = random.uniform(ACTION_DELAY_MIN, ACTION_DELAY_MAX)
        self._log(f"  .. random delay {delay:.1f}s sebelum aksi @{ig}\n")
        return self._sleep_poll(delay, label=f"Menunggu delay antar-aksi @{ig}")

    def _cooldown_until(self, binding: dict, action: str) -> float:
        key = "follow_cooldown_until" if str(action).lower() == "follow" else "like_cooldown_until"
        raw = str(binding.get(key) or "")
        if not raw:
            return 0.0
        try:
            from datetime import datetime, timezone
            text = raw.replace("Z", "+00:00")
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except Exception:
            return 0.0

    def _set_cooldown(self, binding: dict, action: str, seconds: int) -> None:
        key = "follow_cooldown_until" if str(action).lower() == "follow" else "like_cooldown_until"
        from datetime import datetime, timezone
        until = datetime.now(timezone.utc).timestamp() + max(0, int(seconds))
        binding[key] = datetime.fromtimestamp(until, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self._save_bindings()

    def _clear_cooldown(self, binding: dict, action: str) -> None:
        key = "follow_cooldown_until" if str(action).lower() == "follow" else "like_cooldown_until"
        binding[key] = ""
        self._save_bindings()

    def _is_cooling(self, binding: dict, action: str) -> bool:
        return self._cooldown_until(binding, action) > time.time()

    def _session_deadline(self) -> float:
        deadline = float(getattr(self, "_session_deadline_ts", 0) or 0)
        return deadline if deadline > 0 else float("inf")

    def _session_ended(self) -> bool:
        # Soft stop: in-flight work keeps going; only NEW pulls are gated.
        return time.time() >= self._session_deadline() - SESSION_END_GAP

    def _cap_cooldown_to_session(self, seconds: int) -> int:
        # Local (non-24h) semantics: a cooldown never needs to outlive this
        # session, so cap it at the session remainder (min. the switch gap).
        left = int(self._session_deadline() - time.time())
        return max(COOLDOWN_SWITCH + 1, min(int(seconds), max(left, 0)))

    def _mark_suspended(self, binding: dict, reason: str) -> None:
        binding["suspended"] = 1
        self._save_bindings()
        ig = binding.get("ig_username") or binding.get("name", "?")
        self._log(f"[{binding.get('name')}] AKUN SUSPENDED @{ig} ({reason}) — thread berhenti\n")

    def _pull_single(self, token: str, service_id, ig: str, max_attempts: int = 3,
                     action: str = "follow", binding: dict | None = None) -> dict | None:
        # Single mode (/getOrder) targets ONE account explicitly, so an order
        # can never be assigned to a different IG account under the same key.
        unlimited = getattr(self, "_unlimited", False)
        attempt = 0
        while True:
            attempt += 1
            if self._cancel.is_set():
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
                # /getOrder normally pins the order to the requested account,
                # but some single-mode responses omit `account`. Never let that
                # ambiguity leak an order to another parallel thread.
                order.setdefault("account", ig)
                order.setdefault("requested_account", ig)
                return order
            err = r.get("error", "unknown") if isinstance(r, dict) else "unknown"
            if err in ("empty", "flood", "account_limit", "account_paused"):
                wait = int(r.get("retry_after", 60) or 60)
                if err == "empty":
                    # Same rule as the web worker: empty always backs off 2h so
                    # this action can park (and the laptop can idle) instead of
                    # polling every minute.
                    wait = max(wait, EMPTY_RETRY)
                suffix = f"dicoba {attempt}, unlimited" if unlimited else f"dicoba {attempt}/{max_attempts}"
                self._log(f"  getOrder @{ig}: {err}, tunggu {wait}s ({suffix})\n")
                if binding is not None:
                    if getattr(self, "_session_mode", False):
                        wait = self._cap_cooldown_to_session(wait)
                    self._set_cooldown(binding, action, wait)
                if wait > COOLDOWN_SWITCH:
                    self._log(f"  {err} {wait}s > {COOLDOWN_SWITCH}s; parkir task {action}, pindah tugas lain\n")
                    return None
                if not self._sleep_poll(wait, label=f"Menunggu getOrder @{ig} jalan lagi"):
                    return None
                if not unlimited and attempt >= max_attempts:
                    return None
                continue
            self._log(f"  getOrder @{ig}: {json.dumps(r, separators=(',', ':'))[:300]}\n")
            return None
        return None

    def _perform_action(self, binding: dict, order: dict, service: dict) -> bool:
        if self._cancel.is_set():
            return False
        ctx = binding["context"]
        session = "api-" + re.sub(r"[^A-Za-z0-9_-]", "-", ctx)
        url = order.get("url", "")
        action = str(service.get("action") or order.get("action") or "follow").lower()
        if not self.ensure_open([binding]):
            return False
        opened = self._oc(ctx, "open", url, "--session", session, timeout=90)
        if not opened.get("ok"):
            # A CLI timeout often means the navigation still landed; verify by
            # URL before retrying so we do not navigate twice unnecessarily.
            snap0 = self._snapshot(ctx, session)
            first_line = snap0.splitlines()[0] if snap0 else ""
            if url.split("?")[0].rstrip("/") in first_line:
                self._log("  open timeout, tapi halaman target sudah termuat\n")
                opened = {"ok": True}
            else:
                self._log(f"  open target gagal ({opened}), coba foreground\n")
                opened = self._oc(ctx, "open", url, "--session", session, "--window", "foreground", timeout=90)
                if not opened.get("ok"):
                    self._log("  open target tetap gagal\n")
                    return False
        deadline = time.time() + 15
        snap = ""
        blank_retries = 0
        while time.time() < deadline and not self._cancel.is_set():
            snap = self._snapshot(ctx, session)
            if "/accounts/suspended/" in snap or "We suspended your account" in snap:
                self._log("  ACCOUNT SUSPENDED by Instagram (redirected to /accounts/suspended/)\n")
                self._mark_suspended(binding, "browser redirect")
                return False
            if snap.startswith("url: about:blank"):
                # Automation container reset blanked the tab: navigate it again.
                blank_retries += 1
                if blank_retries > 3:
                    break
                self._log("  tab about:blank, membuka ulang target\n")
                self._oc(ctx, "open", url, "--session", session, "--window", "foreground", timeout=90)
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

        if not self._wait_service_delay(order.get("account") or binding.get("ig_username", "")):
            return False
        clicked = self._js_click_like(ctx, session) if action == "like" else \
            self._js_click_text(ctx, session, "Follow")
        if not clicked:
            self._log("  klik aksi gagal\n")
            return False
        self._last_action[order.get("account") or binding.get("ig_username", "")] = time.time()
        self._log(f"  aksi {action} terklik\n")

        deadline = time.time() + 10
        while time.time() < deadline and not self._cancel.is_set():
            snap = self._snapshot(ctx, session)
            if action == "like":
                if re.search(r"aria-label=(Liked|Unlike)\b", snap) or "Liked" in snap:
                    return True
            elif "<div>Following</div>" in snap or "<div>Requested</div>" in snap:
                # Private target: the follow became a request - the action was
                # performed, so settle it for checking like a normal follow.
                return True
            if not self._sleep_poll(0.5):
                return False
        self._log("  aksi tidak terverifikasi di halaman\n")
        return False

    def _run_account_once(self, binding: dict, service: dict, selected: list[dict]) -> str:
        """One pull -> act -> check attempt for one action. Returns
        'done' | 'retry' | 'park' | 'skip' ('park' = long cooldown, switch task)."""
        name = binding["name"]
        action = str(service.get("action") or "follow").lower()
        token = binding.get("api_token") or GLOBAL_API_TOKEN
        if not token:
            self._log(f"[{name}] API key kosong, lewati (isi di Edit)\n")
            return "skip"
        if int(binding.get("suspended") or 0):
            return "skip"
        accts = [
            a for a in api_accounts(token) if a.get("status") == "active"
        ]
        ig = binding.get("ig_username") or ""
        mine = next((a for a in accts if a.get("username") == ig), None) if ig else None
        if ig and mine and mine.get("check_reason") in SUSPENDED_REASONS:
            self._mark_suspended(binding, f"pr.social {mine.get('check_reason')}")
            return "skip"
        if ig and mine is None:
            # Not linked yet: register it now instead of failing every pull.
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
        if self._is_cooling(binding, action):
            return "park"
        if getattr(self, "_session_mode", False) and self._session_ended():
            return "park"
        self._log(f"[{name}] tarik order {action} untuk @{ig}...\n")
        order = self._pull_single(token, service.get("service_id"), ig,
                                  max_attempts=5 if getattr(self, "_unlimited", False) else 3,
                                  action=action, binding=binding)
        if order is None:
            self._log(f"[{name}] tidak dapat order {action} sekarang\n")
            return "park" if self._is_cooling(binding, action) else "retry"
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
        self._pending_add(exec_binding, order, order_ig)
        if (getattr(self, "_session_mode", False) and self._session_ended()
                and not self._cancel.is_set()):
            # Session is ending before this order was acted on: release it.
            self._log(f"[{name}] sesi berakhir sebelum eksekusi, release order (belum dikerjakan)\n")
            api_call(token, "GET", "/ignore",
                     {"order_id": order.get("order_id"), "account_identity": order_ig})
            self._pending_remove(order.get("order_id"))
            return "park"
        if not self._perform_action(exec_binding, order, service):
            self._log(f"[{name}] eksekusi gagal, release assignment via /ignore...\n")
            ign = api_call(token, "GET", "/ignore",
                           {"order_id": order.get("order_id"), "account_identity": order_ig})
            self._log(f"  ignore: {json.dumps(ign, separators=(',', ':'))[:200]}\n")
            self._pending_remove(order.get("order_id"))
            if int(binding.get("suspended") or 0):
                return "skip"
            return "retry"
        r = api_call(token, "GET", "/check",
                     {"order_id": order.get("order_id"), "account_identity": order_ig})
        self._log(f"  check: {json.dumps(r, separators=(',', ':'))[:300]}\n")
        if r.get("ok") or r.get("status") == "on_check" or r.get("reward") is not None:
            self._pending_remove(order.get("order_id"))
            self._clear_cooldown(binding, action)
            if action == "follow":
                self._after_follow_done(binding)
            return "done"
        err = r.get("error", "") if isinstance(r, dict) else ""
        if err in ("flood", "empty", "account_limit", "account_paused"):
            wait = int(r.get("retry_after", 60) or 60)
            if getattr(self, "_session_mode", False):
                wait = self._cap_cooldown_to_session(wait)
            self._set_cooldown(binding, action, wait)
        return "retry" if err in ("flood", "empty", "account_limit", "account_paused", "order_not_taken") else "skip"

    def _after_follow_done(self, binding: dict) -> None:
        """New-account guard (once): after 5 follows on unlimited, rest 12h."""
        if int(binding.get("new_guard_done", 1) or 0):
            return
        binding["new_guard_follows"] = int(binding.get("new_guard_follows") or 0) + 1
        follows = binding["new_guard_follows"]
        if follows >= NEW_GUARD_FOLLOW_LIMIT:
            binding["new_guard_done"] = 1
            self._set_cooldown(binding, "follow", NEW_GUARD_REST)
            self._log(f"[{binding['name']}] guard akun baru: {follows} follow tercapai, jeda 12 jam\n")
        self._save_bindings()

    def _account_thread(self, binding: dict, count: int, service: dict, selected: list[dict]) -> None:
        # One thread per account, but follow and like run through the same
        # scheduler as the web worker: follow first, park on long cooldowns,
        # switch to like while follow is cooling (and vice versa).
        unlimited = getattr(self, "_unlimited", False)
        services = getattr(self, "_services_by_action", None) or {str(service.get("action") or "follow").lower(): service}
        failures = 0
        done = 0
        try:
            self._log(f"[{binding['name']}] thread mulai "
                      f"({'unlimited' if unlimited else str(count) + ' task sukses'})\n")
            while not self._cancel.is_set():
                if int(binding.get("suspended") or 0):
                    self._log(f"[{binding['name']}] berhenti: akun suspended\n")
                    break
                if not unlimited and done >= count:
                    break
                # Follow wins when ready; a cooling action is skipped.
                current = None
                current_action = ""
                for wanted in ("follow", "like"):
                    svc = services.get(wanted)
                    if svc is None:
                        continue
                    if self._is_cooling(binding, wanted):
                        continue
                    current, current_action = svc, wanted
                    break
                if getattr(self, "_session_mode", False) and self._session_ended():
                    self._log(f"[{binding['name']}] sesi berakhir, berhenti menarik order baru\n")
                    break
                if current is None:
                    if unlimited:
                        if not self._sleep_poll(5):
                            break
                        continue
                    break
                if not unlimited:
                    # Limited mode still targets only the chosen service.
                    chosen = str(service.get("action") or "").lower()
                    if current_action != chosen:
                        break
                result = self._run_account_once(binding, current, selected)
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
                elif result == "park":
                    if not self._sleep_poll(5):
                        break
                else:
                    # Limited mode counts SUCCESSES, not attempts: an ignored
                    # execution does not consume the task quota.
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

    def _runner_thread(self, selected: list[dict], count: int, service: dict) -> None:
        try:
            runnable = ([b for b in selected if not int(b.get("suspended") or 0)])[:MAX_PARALLEL]
            if len(runnable) < len(selected):
                self._log(f"Paralel dibatasi {MAX_PARALLEL}: {len(selected) - len(runnable)} akun tertunda\n")
            threads = [threading.Thread(target=self._account_thread,
                                        args=(b, count, service, runnable), daemon=True)
                       for b in runnable]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            self.log_queue.put(None)

    # -- logging -------------------------------------------------------------
    def _append(self, text: str) -> None:
        if not text:
            return
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")
        try:
            lf = getattr(self, "_logfile", None)
            if lf is not None:
                line = text if text.endswith("\n") else text + "\n"
                lf.write(f"[{time.strftime('%H:%M:%S')}] {line}")
                lf.flush()
        except Exception:
            pass

    # -- pending assignments (survives UI restarts) --------------------------
    def _pending_load(self) -> dict:
        try:
            return json.loads(PENDING_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _pending_save(self, data: dict) -> None:
        try:
            PENDING_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _pending_add(self, binding: dict, order: dict, ig: str) -> None:
        oid = str(order.get("order_id") or order.get("id") or "")
        if not oid:
            return
        with self._pending_lock:
            data = self._pending_load()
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
            self._pending_save(data)

    def _pending_remove(self, order_id) -> None:
        with self._pending_lock:
            data = self._pending_load()
            if data.pop(str(order_id), None) is not None:
                self._pending_save(data)

    def _log_pending_on_startup(self) -> None:
        data = self._pending_load()
        now = time.time()
        changed = False
        for oid, e in list(data.items()):
            age = None
            try:
                from datetime import datetime

                age = now - datetime.strptime(e.get("pulled_at", ""), "%Y-%m-%dT%H:%M:%S").timestamp()
            except Exception:
                age = None
            if age is not None and age > 600:
                # Assignment TTL is 600s: past that it has expired server-side.
                data.pop(oid, None)
                changed = True
                self._append(f"[pending expired dibersihkan] order {e.get('order_id')} "
                             f"@{e.get('account')} (sejak {e.get('pulled_at')})\n")
                continue
            self._append(f"[pending assignment] order {e.get('order_id')} "
                         f"@{e.get('account')} {e.get('url')} sejak {e.get('pulled_at')} "
                         f"(binding {e.get('binding')}) — belum di-check, bisa disubmit manual\n")
        if changed:
            self._pending_save(data)

    def _poll_queue(self) -> None:
        try:
            while True:
                item = self.log_queue.get_nowait()
                if item is None:
                    self._finish()
                    return
                if isinstance(item, tuple) and item and item[0] == "countdown":
                    rem = item[1]
                    self.countdown_var.set(f"⏳ {item[2]}: {int(rem + 0.999)}s" if rem > 0 else "")
                    continue
                self._append(item)
        except queue.Empty:
            pass
        if self._running:
            self.root.after(100, self._poll_queue)

    # -- run control ---------------------------------------------------------
    def _set_keepalive(self, on: bool) -> None:
        if on and not self._keepalive_on:
            set_keep_awake(True)
            self._keepalive_on = True
            self._append("Keep Alive aktif: sleep dicegah selama task jalan.\n")
        elif not on and self._keepalive_on:
            set_keep_awake(False)
            self._keepalive_on = False
            self._append("[keep alive off]\n")

    def _daemon_is_running(self) -> bool:
        r = self._run_opencli(["daemon", "status"])
        return bool(r.get("data", {}).get("running")) if isinstance(r, dict) else False

    def _update_daemon_btn(self) -> None:
        running = self._daemon_is_running()
        self.daemon_var.set(running)
        self.daemon_toggle.configure(state="disabled" if self._running else "normal")

    def toggle_daemon(self) -> None:
        if self._running:
            return
        target = bool(self.daemon_var.get())
        self.status_var.set("Daemon starting..." if target else "Daemon stopping...")
        self.root.update()
        self._run_opencli(["daemon", "restart"] if target else ["daemon", "stop"])
        ok = self._daemon_is_running() == target
        self._update_daemon_btn()
        state = "ON" if target and ok else "OFF" if not target and ok else "gagal diubah"
        self._append(f"Daemon OpenCLI {state}\n")
        self.status_var.set(f"Daemon {state}")

    def start_run(self) -> None:
        if self._running:
            return
        try:
            count = max(1, int(self.count_var.get()))
        except ValueError:
            self.status_var.set("Jumlah task harus angka")
            return
        try:
            session_hours = max(1, int(self.session_hours_var.get()))
        except (ValueError, AttributeError):
            session_hours = SESSION_DEFAULT_HOURS
        selected = self._selected_bindings()
        if self.bindings and not selected:
            self.status_var.set("Centang minimal satu akun dulu")
            return
        service = self._service_map.get(self.service_var.get())
        if selected and service is None:
            self._refresh_services()
            service = self._service_map.get(self.service_var.get())
        if selected and service is None:
            self.status_var.set("Layanan belum termuat — klik Muat Ulang Status dulu")
            return
        contexts = [b["context"] for b in selected]
        if len(set(contexts)) != len(contexts):
            self.status_var.set("Chrome profile yang sama dipakai 2 akun")
            self._append("Profile Chrome yang sama tidak bisa dipakai 2 akun sekaligus "
                         "untuk paralel. Bind tiap akun ke Chrome profile yang berbeda.\n")
            return
        if self.keepalive_var.get():
            self._set_keepalive(True)
        self._cancel.clear()
        self._running = True
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.daemon_toggle.configure(state="disabled")
        self._unlimited = bool(self.unlimited_var.get()) if hasattr(self, "unlimited_var") else False
        # Unlimited mode alternates follow/like via cooldowns; limited mode
        # stays on the single chosen service.
        by_action: dict[str, dict] = {}
        if self._unlimited:
            for svc in self._service_map.values():
                act = str(svc.get("action") or "").lower()
                if act in ("follow", "like") and act not in by_action:
                    by_action[act] = svc
        if service is not None:
            by_action.setdefault(str(service.get("action") or "follow").lower(), service)
        self._services_by_action = by_action
        # Local session mode: this PC is only on a few hours, so the run is
        # bounded by a session deadline instead of the web's park-forever rules.
        self._session_mode = True
        self._session_deadline_ts = time.time() + session_hours * 3600
        self.status_var.set("Running (unlimited)..." if self._unlimited
                            else f"Running ({count} task/akun)...")
        self._append(f"$ API runner: {len(selected)} akun, "
                     f"{'unlimited' if self._unlimited else str(count) + ' task/akun'}, "
                     f"layanan {service.get('name') if service else '-'}, "
                     f"sesi {session_hours} jam (berakhir {time.strftime('%H:%M:%S', time.localtime(self._session_deadline_ts))})\n")
        threading.Thread(target=self._runner_thread, args=(selected, count, service),
                         daemon=True).start()
        self.root.after(100, self._poll_queue)
        self.root.after(1000, self._session_watchdog)

    def _session_watchdog(self) -> None:
        if not self._running:
            return
        if getattr(self, "_session_mode", False):
            left = int(self._session_deadline() - time.time())
            if left > 0:
                self.countdown_var.set(f"⏳ sesi berakhir dalam {left // 3600}j {(left % 3600) // 60}m {left % 60}s")
                self.root.after(1000, self._session_watchdog)
                return
            self._append("Sesi lokal berakhir — menyelesaikan yang sedang jalan, tidak menarik order baru.\n")
            self._session_deadline_ts = float("inf")
        self.root.after(1000, self._session_watchdog)

    def stop_run(self) -> None:
        if not self._running:
            return
        self._cancel.set()
        self.status_var.set("Stopping...")

    def _finish(self) -> None:
        self._running = False
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self._update_daemon_btn()
        self.status_var.set("Selesai" if not self._cancel.is_set() else "Berhenti")
        self.countdown_var.set("")
        self._append(f"[status: {self.status_var.get()}]\n")
        self._set_keepalive(False)
        self._refresh_statuses()

    def on_close(self) -> None:
        self._cancel.set()
        if self._keepalive_on:
            set_keep_awake(False)
            self._keepalive_on = False
        try:
            self._logfile.close()
        except Exception:
            pass
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
