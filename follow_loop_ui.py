"""PR Social Task Runner (API-first) -- UI entry point.

Logic logic dipecah ke paket local_runs/: config, prsocial, browser, storage, scheduler.
Semua urusan order/status/report lewat Worker API (HTTP) dari dalam app ini.
Browser hanya dibuka on-demand per akun saat mengeksekusi aksi (follow/like)
di Chrome profile akun tersebut, memakai satu tab otomasi yang dipakai ulang.
Jalankan: python follow_loop_ui.py  (atau double-click run-ui.bat)
"""
import ctypes
import json
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import messagebox, scrolledtext, ttk

from local_runs.browser import connected_contexts, discover_profile_dirs, profile_list, run_opencli
from local_runs.config import (
    CONFIG_PATH, EXTENSION_URL, GLOBAL_API_TOKEN, KNOWN_API_KEYS, LOG_DIR,
    MAX_PARALLEL, SESSION_DEFAULT_HOURS, SESSION_END_GAP,
)
from local_runs.prsocial import api_accounts, api_services
from local_runs.scheduler import Scheduler
from local_runs.storage import PendingStore, load_bindings, save_bindings, standard_user_data

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000002
ES_DISPLAY_REQUIRED = 0x00000001


def set_keep_awake(on: bool) -> None:
    if not hasattr(ctypes, "windll"):
        return
    flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if on else ES_CONTINUOUS
    ctypes.windll.kernel32.SetThreadExecutionState(flags)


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
        ttk.Label(settings, text="Jumlah selesai per akun:").pack(side="left", padx=(16, 0))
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
        ttk.Label(settings, text="(PC lokal: maks 2 paralel)", foreground="gray").pack(side="left", padx=(8, 0))
        ttk.Label(settings, text="· durasi sesi dihitung dari Start; Berhenti manual mengakhiri sesi saat itu juga",
                  foreground="gray").pack(side="left", padx=(8, 0))
        self.shutdown_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(settings, text="Matikan PC setelah sesi selesai",
                        variable=self.shutdown_var).pack(side="left", padx=(16, 0))

        self._bindings_label = ttk.LabelFrame(main, text="Pilih akun yang mau dijalankan (centang)")
        acc_frame = self._bindings_label
        acc_frame.pack(fill="x", pady=(14, 0))
        self.rows_frame = ttk.Frame(acc_frame)
        self.rows_frame.pack(fill="x", padx=8, pady=8)
        acc_btns = ttk.Frame(acc_frame)
        acc_btns.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(acc_btns, text="+ Tambah Akun", command=self._show_add_form).pack(side="left")
        ttk.Button(acc_btns, text="Muat Ulang Status", command=self._refresh_statuses).pack(side="left", padx=(8, 0))
        self.selected_hint = ttk.Label(acc_btns, text="", foreground="gray")
        self.selected_hint.pack(side="left", padx=(10, 0))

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
        self.start_btn = ttk.Button(btn_row, text="▶ Start Task", command=self.start_run)
        self.start_btn.pack(side="left", fill="x", expand=True)
        self.stop_btn = ttk.Button(btn_row, text="■ Berhenti", command=self.stop_run, state="disabled")
        self.stop_btn.pack(side="left", padx=(8, 0))

        self.status_var = tk.StringVar(value="Idle — pilih akun, klik Start Task")
        tk.Label(main, textvariable=self.status_var,
                 font=("TkDefaultFont", 10, "bold")).pack(anchor="w", pady=(8, 0))
        self.countdown_var = tk.StringVar(value="")
        tk.Label(main, textvariable=self.countdown_var,
                 font=("TkDefaultFont", 11, "bold"), foreground="#B45309").pack(anchor="w", pady=(2, 0))

        log_frame = ttk.LabelFrame(main, text="Log")
        log_frame.pack(fill="both", expand=True, pady=(8, 0))
        self.log = scrolledtext.ScrolledText(log_frame, wrap="word", state="disabled",
                                             font=("Consolas", 10))
        self.log.tag_configure("warn", foreground="#B45309")
        self.log.tag_configure("error", foreground="#B91C1C")
        self.log.tag_configure("ok", foreground="#047857")
        self.log.pack(fill="both", expand=True, padx=6, pady=6)

        self.bindings: list[dict] = self._load_bindings()
        self._refresh_dirs()
        self._rebuild_rows()
        self._on_check_toggled()
        self._bindings_label.configure(
            text=f"Pilih akun yang mau dijalankan (centang) — {len(self.bindings)} binding tersimpan"
        )
        self._append(f"App mulai — binding: {', '.join(b['name'] + '(' + b['context'] + ')' for b in self.bindings)} "
                     f"| log: {self._logfile.name}\n")
        self._log_pending_on_startup()
        root.after(400, self._refresh_all)
        root.after(500, self._update_daemon_btn)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # -- bindings ---------------------------------------------------------------
    def _load_bindings(self) -> list[dict]:
        return load_bindings()

    def _save_bindings(self) -> None:
        save_bindings(self.bindings)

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
            ttk.Checkbutton(row, text=b["name"], variable=var, command=self._on_check_toggled).pack(side="left")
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
    # -- logging -------------------------------------------------------------
    def _append(self, text: str) -> None:
        if not text:
            return
        lowered = text.lower()
        tag = None
        if any(k in lowered for k in ("suspended", "akun suspended", "gagal", "error", "tidak dapat order", "ditolak")):
            tag = "error"
        elif any(k in lowered for k in ("cooldown", "parkir", "tunggu", "sesi berakhir", "menunggu")):
            tag = "warn"
        elif any(k in lowered for k in ("terhubung", "ter-link", "terdaftar", "selesai", "check:", "thread mulai")):
            tag = "ok"
        self.log.configure(state="normal")
        self.log.insert("end", text, tag)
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
    def _pending_store(self) -> PendingStore:
        store = getattr(self, "_pending_store_obj", None)
        if store is None:
            store = PendingStore()
            self._pending_store_obj = store
        return store

    def _pending_add(self, binding: dict, order: dict, ig: str) -> None:
        self._pending_store().add(binding, order, ig)

    def _pending_remove(self, order_id) -> None:
        self._pending_store().remove(order_id)

    def _log_pending_on_startup(self) -> None:
        store = self._pending_store()
        data = store.load()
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
            store.save(data)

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
            if not getattr(self, "_watchdog_scheduled", False):
                self._watchdog_scheduled = True
                self.root.after(1000, self._session_watchdog)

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
        r = run_opencli(["daemon", "status"])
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
        run_opencli(["daemon", "restart"] if target else ["daemon", "stop"])
        ok = self._daemon_is_running() == target
        self._update_daemon_btn()
        state = "ON" if target and ok else "OFF" if not target and ok else "gagal diubah"
        self._append(f"Daemon OpenCLI {state}\n")
        self.status_var.set(f"Daemon {state}")

    def start_run(self) -> None:
        try:
            self._start_run_inner()
        except Exception as exc:  # never fail silently on the UI thread
            self._append(f"[start gagal] {exc!r}\n")
            self.status_var.set(f"Gagal mulai: {exc}")
            self._running = False
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")

    def _start_run_inner(self) -> None:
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
            # Never block the UI thread on network/process calls here: fall
            # back to the well-known follow/like service ids (1/2).
            fallback = {"follow": 1, "like": 2}
            chosen = str(self.service_var.get() or "").lower()
            if "like" in chosen:
                service = {"action": "like", "service_id": 2, "name": "Like on Instagram"}
            else:
                service = {"action": "follow", "service_id": fallback["follow"],
                           "name": "Follow on Instagram"}
        contexts = [b["context"] for b in selected]
        if len(set(contexts)) != len(contexts):
            self.status_var.set("Chrome profile yang sama dipakai 2 akun")
            self._append("Profile Chrome yang sama tidak bisa dipakai 2 akun sekaligus "
                         "untuk paralel. Bind tiap akun ke Chrome profile yang berbeda.\n")
            return
        self.root.after(200, lambda: self._set_keepalive(True) if self.keepalive_var.get() else None)
        self._cancel.clear()
        self._running = True
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.daemon_toggle.configure(state="disabled")
        self._unlimited = bool(self.unlimited_var.get()) if hasattr(self, "unlimited_var") else False
        # Local session mode: bounded hours, clean shutdown at the deadline.
        self._session_mode = True
        self._session_deadline_ts = time.time() + session_hours * 3600
        sched = Scheduler(
            lambda text: self.log_queue.put(text),
            self._sleep_poll,
            self._cancel.is_set,
            lambda: self._save_bindings(),
        )
        sched._unlimited = self._unlimited
        sched._session_mode = True
        sched._session_deadline_ts = self._session_deadline_ts
        self._scheduler = sched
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
        sched._services_by_action = by_action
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
        threading.Thread(
            target=lambda: sched.runner_thread(
                selected, count, service, lambda: self.log_queue.put(None)
            ),
            daemon=True,
        ).start()
        self.root.after(100, self._poll_queue)
        self.root.after(1000, self._session_watchdog)

    def _session_watchdog(self) -> None:
        if not self._running:
            return
        if getattr(self, "_session_mode", False):
            left = int(self._session_deadline() - time.time())
            if left > 0:
                self.countdown_var.set(
                    f"⏳ sesi berakhir {time.strftime('%H:%M', time.localtime(self._session_deadline()))} — "
                    f"sisa {left // 3600}j {(left % 3600) // 60}m {left % 60}s"
                )
                self.root.after(1000, self._session_watchdog)
                return
            self._append("Sesi lokal berakhir — menyelesaikan yang sedang jalan, tidak menarik order baru.\n")
            self._session_deadline_ts = float("inf")
        self.root.after(1000, self._session_watchdog)

    def _on_check_toggled(self) -> None:
        n = len(self._selected_bindings())
        self.selected_hint.configure(
            text=f"{n} dipilih" + (f" — hanya {MAX_PARALLEL} pertama yang jalan paralel" if n > MAX_PARALLEL else "")
        )

    def stop_run(self) -> None:
        if not self._running:
            return
        self._cancel.set()
        self.status_var.set("Stopping...")

    def _schedule_shutdown(self) -> None:
        if not self.shutdown_var.get():
            return
        self._append("PC akan dimatikan dalam 30 detik (tutup app ini untuk membatalkan).\n")
        self.root.after(30000, self._do_shutdown)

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

    def _do_shutdown(self) -> None:
        if not self.shutdown_var.get():
            return
        self._append("Mematikan PC sekarang...\n")
        try:
            subprocess.run(["shutdown", "/s", "/t", "5"], timeout=15)
        except Exception as exc:
            self._append(f"Gagal shutdown: {exc}\n")

    def _finish(self) -> None:
        self._running = False
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self._update_daemon_btn()
        self._watchdog_scheduled = False
        self.status_var.set("Selesai" if not self._cancel.is_set() else "Berhenti")
        self.countdown_var.set("")
        self._append(f"[status: {self.status_var.get()}]\n")
        self._set_keepalive(False)
        self._refresh_statuses()
        self._schedule_shutdown()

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
