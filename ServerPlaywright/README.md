# ServerPlaywright (Playwright variant)

Folder ini adalah varian Playwright/Chromium untuk AWS. Folder tetangga `Server` adalah varian OpenCLI dan sengaja tidak diubah setelah pemisahan ini.

---

# PR.Social AWS worker (separate from the desktop app)

This folder is a self-contained Linux deployment for AWS. It does **not**
modify the Windows desktop app in the project root (`follow_loop_ui.py`,
`follow-loop.ps1`, `accounts.json`).

## Runtime model

One container = one worker = one Instagram account/Chrome profile.

```text
pr.social Worker API
        â†• HTTP (orders/check/ignore, pacing)
Python worker â”€â”€ Playwright â”€â”€ Chromium headed under Xvfb
        â”‚
        â”œâ”€â”€ /data/chrome-profiles/<account>   (persistent login/sessions)
        â””â”€â”€ /data/work                        (logs + pending assignments)
```

Do not put hundreds of browser profiles in one worker. Scale by adding
workers/instances, each pinned to a small account subset.

## Pilot on EC2 (Ubuntu/Debian)

1. Create the instance (see `aws/README-AWS.md`), attach a persistent EBS
   volume, and open only SSH/SSM/VPN access. Do **not** expose 19825, 5900,
   or 6080 publicly.
2. Install Docker Engine + Compose plugin on the host.
3. Stage this `ServerPlaywright` folder on the instance.
4. Configure secrets:

   ```bash
   cp .env.example .env
   # Edit .env: PRSOCIAL_API_TOKEN, OPENCLI_CONTEXT_ID,
   # CHROME_PROFILE_DIRECTORY, SERVICE_ID, COUNT/UNLIMITED.
   ```

5. Build and start the pilot worker:

   ```bash
   docker compose up -d --build
   docker compose logs -f worker-whatifaioffic
   ```

6. For the first login, temporarily set `START_VNC=true`, restart the worker,
   and connect to noVNC only through SSM/Tailscale/VPN. Log into Instagram in
   that Chromium profile, then restart without VNC (or leave VNC private and
   disabled by default).

> The Windows Chrome profile from the laptop cannot simply be copied to
> Linux. The Instagram session must be created in the Linux Chrome profile.
> This Playwright folder does not need the OpenCLI daemon or Browser Bridge extension.

## Environment

| Variable | Meaning |
|---|---|
| `ACCOUNT_NAME`, `IG_USERNAME` | Worker label and the Instagram username being executed |
| `OPENCLI_CONTEXT_ID` | Browser Bridge/OpenCLI profile id for this account |
| `PRSOCIAL_API_TOKEN` | Worker API token for this account/key |
| `SERVICE_ID` | `1` = Follow on Instagram, `2` = Like on Instagram (verify with `/services`) |
| `COUNT`, `UNLIMITED` | Finite tasks per run, or continuous retries/cycles |
| `CHROME_USER_DATA_DIR` | Persistent per-account Chrome directory |
| `CHROME_PROFILE_DIRECTORY` | Chrome profile directory inside that user-data dir (`Default`, `Profile 5`, â€¦) |
| `START_VNC` | Enable private noVNC for first login/setup only |
| `BROWSER_BACKEND` | Fixed to `playwright` in this folder |

## Safety guards already in this worker

- Orders are pulled in single mode for the exact account this worker owns.
- An order assigned to a different account is ignored, never executed by the
  wrong profile.
- Every pulled order is written to `/data/work/pending_assignments.json`
  before execution and removed after a successful `/check`.
- Failed executions are released with `/ignore` instead of being left to the
  600-second TTL.
- `empty`, `flood`, `account_limit`, and `account_paused` honor
  `retry_after`; the 15-second action delay is per worker/account.
- If a target page is unavailable, the assignment is released immediately.
- Logs are persisted under `/data/work/worker.log` as well as stdout.

## Scaling note

Start with **one account**. Only add accounts after login, order pull,
execution, `/check`, and restart recovery are verified. For hundreds of
accounts, partition accounts across workers and use sticky egress per account
group; IP reputation and pace limits matter more than raw Chrome count.
