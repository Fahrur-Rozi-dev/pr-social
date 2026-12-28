"""OpenCLI/Chrome helpers for the local app (no UI dependencies)."""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from .config import TASKS_URL

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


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


def run_opencli(args: list[str], timeout: int = 30) -> dict:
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


def oc(profile: str, *args: str, timeout: int = 30) -> dict:
    return run_opencli(["--profile", profile, "browser", *args], timeout=timeout)


def close_session(profile: str, session: str) -> None:
    """Release this worker's tab so the shared browser keeps no leftover tabs."""
    try:
        oc(profile, "close", "--session", session, timeout=20)
    except Exception:
        pass


def snapshot(profile: str, session: str) -> str:
    r = oc(profile, "state", "--session", session)
    return r.get("data", {}).get("snapshot", "") if isinstance(r, dict) else ""


def js_click_text(profile: str, session: str, text: str) -> bool:
    codes = ",".join(str(ord(c)) for c in text)
    btn = "98,117,116,116,111,110"
    js = (f"(()=>{{e=[...document.querySelectorAll(String.fromCharCode({btn}))];"
          f"t=String.fromCharCode({codes});"
          "b=e.find(x=>x.textContent.trim()===t)||e.find(x=>x.textContent.trim().startsWith(t))"
          "||e.find(x=>x.textContent.includes(t));"
          "if(!b)return String.fromCharCode(110,111,116,45,102,111,117,110,100);"
          "b.scrollIntoView();b.click();return b.textContent.trim().slice(0,60)})()")
    r = run_opencli(["--profile", profile, "browser", "eval", "--session", session, js])
    return bool(r.get("ok")) and "not-found" not in json.dumps(r)


def js_click_like(profile: str, session: str) -> bool:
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
    r = run_opencli(["--profile", profile, "browser", "eval", "--session", session, js])
    return bool(r.get("ok")) and "not-found" not in json.dumps(r)


def _dir_for_context(user_data_dir: str, context: str) -> str:
    """Resolve contextId -> Chrome profile dir from extension storage."""
    needle = context.encode()
    try:
        entries = sorted(Path(user_data_dir).glob("Default*")) + sorted(Path(user_data_dir).glob("Profile*"))
    except Exception:
        return ""
    for entry in entries:
        base = entry / "Local Extension Settings" / "ildkmabpimmkaediidaifkhjpohdnifk"
        if not base.is_dir():
            continue
        for root, _dirs, files in os.walk(base):
            for name in files:
                try:
                    if needle in Path(root, name).read_bytes():
                        return entry.name
                except OSError:
                    continue
    return ""


def ensure_open(binds: list[dict], log, sleep_poll, is_cancelled, timeout_sec: int = 60) -> bool:
    connected = connected_contexts()
    missing = [b for b in binds if b["context"] not in connected]
    if not missing:
        log("Semua Chrome akun terpilih sudah terhubung.\n")
        return True
    exe = chrome_exe()
    if not exe:
        log("chrome.exe tidak ditemukan, tidak bisa membuka Chrome otomatis.\n")
        return False
    for b in missing:
        if isinstance(b, dict) and not b.get("profile_dir"):
            resolved = _dir_for_context(b.get("user_data_dir") or "", str(b.get("context") or ""))
            if resolved:
                b["profile_dir"] = resolved
                log(f"Profile {b['name']}: {resolved} (dari context {b['context']})\n")
        args = [exe, f"--user-data-dir={b['user_data_dir']}"]
        if b["profile_dir"]:
            args.append(f"--profile-directory={b['profile_dir']}")
        else:
            log(f"WARNING: direktori profile untuk {b['name']} kosong, "
                "membuka profile default folder tersebut.\n")
        # The worker owns navigation via its OpenCLI session tab; don't open
        # a second landing/login window here.
        # No window/page at all: the worker's OpenCLI session tab will be the
        # only tab. Chrome must still be launched so its extension connects —
        # a bare launch with no URL argument opens no extra window here.
        log(f"Membuka Chrome untuk {b['name']} ({b['context']})...\n")
        try:
            subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:
            log(f"Gagal membuka Chrome: {exc}\n")
            return False
        time.sleep(1)
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if is_cancelled():
            return False
        connected = connected_contexts()
        missing = [b for b in binds if b["context"] not in connected]
        if not missing:
            log("Semua Chrome akun terpilih sudah terhubung.\n")
            return True
        if not sleep_poll(2):
            return False
    names = ", ".join(f"{b['name']} ({b['context']})" for b in missing)
    log(f"Timeout menunggu Chrome terhubung: {names}. Pastikan ekstensi OpenCLI "
        "terinstall + sudah login di profile tsb, dan direktori profile-nya benar.\n")
    return False
