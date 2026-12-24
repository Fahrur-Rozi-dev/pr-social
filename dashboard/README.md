# PR.Social Runner Dashboard (Next.js)

Control plane for the automation:

- Next.js stores accounts, jobs, assignments, workers, and events in SQLite.
- The Python Playwright worker in `../ServerPlaywright` claims jobs, executes
  Follow/Like in its persistent Chromium profile, settles via the pr.social
  Worker API, and reports results back here.
- The desktop Tkinter app and the sibling OpenCLI folder (`../Server`) are
  untouched by this dashboard.

## Local run

```bash
cp .env.example .env.local
# Edit ADMIN_PASSWORD and WORKER_SHARED_TOKEN in .env.local
npm install
npm run dev
```

Open http://localhost:3000 and sign in with `ADMIN_PASSWORD`.

## Worker contract

Worker requests send:

```http
X-Worker-Token: <WORKER_SHARED_TOKEN>
```

Endpoints:

- `POST /api/worker/heartbeat`
- `POST /api/worker/next-job` — claim one queued/running job for this worker
- `POST /api/worker/result` — report `done`, `on_check`, `failed`, or `ignored`
- `POST /api/worker/event` — append a log event

Admin endpoints require the dashboard login cookie:

- `GET/POST/DELETE /api/admin/accounts`
- `GET/POST/PATCH /api/admin/jobs`
- `GET /api/admin/state`

## Worker on Instabox (pilot)

In `ServerPlaywright`, set:

```dotenv
DISPATCH_MODE=remote
DASHBOARD_BASE_URL=https://your-dashboard.example.com
WORKER_SHARED_TOKEN=<same value as dashboard>
WORKER_ID=instabox-rozyy-animatedparallax
SETUP_ONLY=false
```

Important: in remote mode the dashboard supplies the account API token and
profile path in the claimed job, but this worker still enforces that the job
profile matches its own `CHROME_USER_DATA_DIR`. One worker = one Chrome
profile at a time.

## Production notes

- Put the dashboard behind HTTPS and a private network/VPN/Tailscale. Do not
  expose it publicly without the admin password set.
- SQLite is intended for the pilot. Move `DATABASE_PATH` to persistent disk
  and back up the `.db`, `-wal`, and `-shm` files together.
- Rotate `WORKER_SHARED_TOKEN` and account API tokens if either is shared in
  chat/logs.
