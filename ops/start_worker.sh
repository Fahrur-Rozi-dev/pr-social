#!/usr/bin/env bash
# Ensure one OpenCLI worker process per account on an Instabox VM.
# Usage: start_worker.sh NAME IG WORKER_ID USER_DATA_DIR PROFILE_DIR CONTEXT_ID
set -u
cd /data/prsocial
mkdir -p /data/prsocial/work
NAME=${1:?} IG=${2:?} WID=${3:?} UDD=${4:?} PDIR=${5:?} CTX=${6:-}
MAX=${MAX_WORKERS:-20}

# The EC2 controller can run this concurrently (timer + manual tick); without
# a lock both would see "not running" and start duplicate workers.
mkdir -p /data/work
exec 9>"/data/work/worker-start-v2.lock"
flock -w 60 9

worker_ids() {
  local p kv
  for p in $(pgrep -f 'python -m worker.main' 2>/dev/null); do
    [ -r "/proc/$p/environ" ] || continue
    while IFS= read -r -d '' kv; do
      if [[ $kv == WORKER_ID=* ]]; then
        echo "${kv#WORKER_ID=}"
        break
      fi
    done < "/proc/$p/environ"
  done
}

if worker_ids | grep -qx "$WID"; then
  echo "already:$NAME"
  exit 0
fi
# After a real VM stop the OpenCLI daemon is gone; the browser extension can
# only reconnect once it runs again.
if ! opencli daemon status 2>/dev/null | grep -q '"running":true'; then
  opencli daemon restart >/dev/null 2>&1 || true
fi
RUNNING=$(worker_ids | grep -c . || true)
if [ "${RUNNING:-0}" -ge "$MAX" ]; then
  echo "cap:$NAME:$RUNNING"
  exit 0
fi

ENVF=".env.$NAME"
python3 - "$NAME" "$IG" "$WID" "$UDD" "$PDIR" "$CTX" <<'PY'
import shlex
import sys
from pathlib import Path

name, ig, wid, udd, pdir, ctx = sys.argv[1:7]
values: dict[str, str] = {}
for line in Path("/data/prsocial/.env").read_text().splitlines():
    if "=" in line and not line.startswith("#"):
        key, value = line.split("=", 1)
        values[key] = value
values.update(
    {
        "ACCOUNT_NAME": name,
        "IG_USERNAME": ig,
        "WORKER_ID": wid,
        "CHROME_USER_DATA_DIR": udd,
        "CHROME_PROFILE_DIRECTORY": pdir,
        "OPENCLI_CONTEXT_ID": ctx,
        "WORKER_DATA_DIR": f"/data/work/{name}",
        "SETUP_ONLY": "false",
        "OPENCLI_EXTENSION_DIR": "/data/prsocial/opencli-extension",
    }
)
Path(f"/data/prsocial/.env.{name}").write_text(
    "\n".join(f"{key}={shlex.quote(value)}" for key, value in values.items()) + "\n"
)
PY
chmod 600 "$ENVF"
mkdir -p "/data/work/$NAME"
set -a
# shellcheck disable=SC1090
. "./$ENVF"
set +a
nohup .venv/bin/python -m worker.main >> "/data/prsocial/work/worker-$NAME.log" 2>&1 9>&- &
echo "started:$NAME:$!"
