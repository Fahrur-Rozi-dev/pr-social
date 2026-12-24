# PR.Social Runner

Automasi task Instagram (follow & like) untuk [pr.social](https://pr.social)
dengan arsitektur terpisah antara **control plane** dan **browser executor**:

```
┌──────────────────────────────┐         ┌─────────────────────────────────┐
│  Dashboard (Next.js + SQLite)│         │  VM Instabox per akun            │
│  EC2 · systemd · port 3107   │◄──HTTPS─│  Chrome/Chromium + OpenCLI ext. │
│  https://dashboard.…my.id    │  jobs/  │  Python worker (1 akun/worker)  │
│                              │  result │                                 │
└──────────────────────────────┘         └─────────────────────────────────┘
         ▲                                            ▲
         │  login admin                               │  OpenCLI daemon
         │                                            │  (127.0.0.1:19825, lokal)
   Browser admin                              Chrome profile per akun IG
```

Dashboard yang memiliki job, akun, token, dan jadwal. Worker di VM hanya
meng-claim satu job dalam satu waktu, mengeksekusinya di Chrome yang sudah
login, lalu melaporkan hasilnya. Daemon OpenCLI tidak pernah diekspose ke
internet — hanya job/result yang melewati HTTPS.

## Komponen

| Folder | Isi |
|---|---|
| `dashboard/` | Next.js 16 + React 19 + SQLite (better-sqlite3). UI admin, API worker (`heartbeat`, `next-job`, `result`, `event`), dan sync status pr.social. |
| `Server/` | Worker Python utama berbasis **OpenCLI** (bukan Playwright) + remote dispatch ke dashboard. |
| `ServerPlaywright/` | Varian lama berbasis Playwright. **Tidak dipakai** — disimpan sebagai referensi/rollback. |
| `ops/` | `instabox_vm_controller.py` (suspend/resume VM saat cooldown, auto-start worker) dan `start_worker.sh` (start worker per akun secara idempotent). |
| `follow_loop_ui.py` | App desktop Tkinter lama. Token API di file ini sengaja dikosongkan — isi sendiri dari `accounts.json` lokal (file itu tidak ikut repo). |

## Cara kerja

1. Admin membuat job (follow/like, jumlah task atau `unlimited`) untuk akun tertentu.
2. Worker akun itu meng-claim job (`POST /api/worker/next-job`), menarik order
   dari pr.social (`/getOrder`), lalu menjalankan aksi di Chrome lewat OpenCLI.
3. Hasil dilaporkan (`/api/worker/result`): `done`, `on_check`, `ignored`
   (retry), `failed` retryable (retry), atau `failed` fatal (job berhenti).
4. Follow diprioritaskan; like berjalan saat follow sedang cooldown.
   Cooldown follow dan like disimpan **terpisah** per worker.

### Aturan scheduling & cooldown

- `empty` dari pr.social → backoff **2 jam** (`EMPTY_RETRY_SECONDS`, default 7200).
- Cooldown **> 7 menit** (`COOLDOWN_SWITCH_SECONDS`, default 420) → task diparkir,
  worker pindah ke aksi/job lain.
- Delay acak antar-aksi manusiawi: **20–45 detik** (`ACTION_DELAY_MIN/MAX`).
- **Guard akun baru** (sekali per akun): setelah 5 follow pada task unlimited,
  akun diberi jeda follow **12 jam**, lalu lanjut normal mengikuti API pr.social.
- Task yang di-`pause` dianggap cooldown untuk keputusan sleep VM.

### Deteksi akun suspended (dua jalur)

1. **Browser:** halaman target redirect ke `/accounts/suspended/` →
   worker melapor `suspended` dan berhenti.
2. **API pr.social:** sync menemukan `check_reason` ∈
   {`ig_gone`, `account_suspended`, `account_not_found`} → dashboard langsung
   menandai akun suspended pada deteksi pertama.

Keduanya bermuara ke penanganan yang sama: akun ditandai `suspended`
(banner merah di UI), semua job aktif di-pause, worker di-set `offline`,
tombol **Run** dinonaktifkan, dan controller ikut mematikan proses worker-nya.
Reaktivasi manual lewat Edit akun (dropdown status) + resume job.

### Controller VM EC2 (`ops/instabox_vm_controller.py`)

Timer systemd user tiap 60 detik, untuk **semua VM terdaftar** (API key per VM
di tabel `machines`):

- VM hanya di-suspend kalau **semua** aksi yang punya job di semua akun VM itu
  sedang cooldown/paused > 7 menit; di-resume 2 menit sebelum cooldown
  tercepat habis (`WAKE_BEFORE_SECONDS=120`).
- Menyalakan satu worker per akun aktif (`start_worker.sh`, cap
  `MAX_WORKERS`, default 20) dan mematikan worker akun suspended.
- Tombol **On/Off manual** di dashboard memberi override 15 menit agar tidak
  langsung ditimpa controller.

## Menjalankan lokal

### Dashboard

```bash
cd dashboard
cp .env.example .env.local   # isi semua variabel di bawah
npm install
npm run dev                  # http://localhost:3000
```

### Worker (di VM, satu proses per akun)

```bash
cd Server
cp .env.example .env         # sesuaikan identitas akun — lihat tabel di bawah
python3 -m venv .venv && .venv/bin/pip install requests
.venv/bin/python -m worker.main
```

Worker membutuhkan Chrome/Chromium yang sudah login Instagram pada profile
akun tersebut, extension OpenCLI dari Chrome Web Store, dan daemon OpenCLI
yang jalan (`opencli daemon status`, port `127.0.0.1:19825`).

## Konfigurasi

### Dashboard (`.env.local` di server)

| Variabel | Keterangan |
|---|---|
| `ADMIN_PASSWORD` | Password login dashboard (wajib). |
| `ADMIN_SESSION_SECRET` | Secret signing sesi; kosong = pakai `ADMIN_PASSWORD`. |
| `WORKER_SHARED_TOKEN` | Token bersama worker (`X-Worker-Token`). |
| `PRSOCIAL_API_TOKEN` | **API key pr.social global** — dipakai semua akun yang tidak punya token sendiri. |
| `DATABASE_PATH` | Lokasi SQLite. Default `<dashboard>/data/prsocial.db`. |
| `INSTABOX_API_KEY` / `INSTABOX_MACHINE_ID` | Fallback VM utama (key per-VM tersimpan di tabel `machines`). |
| `INSTABOX_VM_SLUG` / `INSTABOX_VM_NAME` | Seed VM pertama di registry. |
| `PROFILE_BASE_DIR` | Folder induk Chrome profile di VM (default `/data/prsocial/profiles`). |

### Worker (`.env` di VM)

| Variabel | Keterangan |
|---|---|
| `ACCOUNT_NAME`, `IG_USERNAME` | Identitas akun di VM ini. |
| `WORKER_ID` | Harus sama dengan binding akun di dashboard (`<vm-slug>-<nama>`). |
| `OPENCLI_CONTEXT_ID` | Context/profile ID dari daemon OpenCLI (`opencli profile list`). |
| `CHROME_USER_DATA_DIR`, `CHROME_PROFILE_DIRECTORY` | Chrome profile yang login akun ini. |
| `DISPATCH_MODE=remote`, `DASHBOARD_BASE_URL`, `WORKER_SHARED_TOKEN` | Koneksi ke dashboard. |
| `PRSOCIAL_API_TOKEN` | Fallback bila dashboard tidak mengirim token akun. |
| `ACTION_DELAY_MIN/MAX` | Delay acak sebelum klik (default 20/45 detik). |
| `COOLDOWN_SWITCH_SECONDS` | Ambang parkir task (default 420). |
| `EMPTY_RETRY_SECONDS` | Backoff `empty` (default 7200). |

## Keamanan

- **Jangan pernah commit** `.env`, `.env.*` (selain `.env.example`),
  `accounts.json`, atau database SQLite — semuanya sudah di-`.gitignore`.
- Token yang pernah tertanam di histori chat/log harus dianggap bocor dan
  dirotasi bila repo ini dibagikan.
- Daemon OpenCLI hanya di `127.0.0.1:19825` per VM; jangan expose ke publik.
- Dashboard wajib di balik HTTPS dengan password admin yang kuat.

## Status

Sistem produksi pribadi (bukan SaaS): satu operator, banyak VM Instabox,
maksimal 500 akun aktif per API key pr.social. `ServerPlaywright/` adalah
varian lama yang tidak dipakai lagi.
