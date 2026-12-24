#!/usr/bin/env bash
# Retry-claim an Always Free Ampere A1 instance in ap-singapore-1.
#
# Why this exists: Singapore Always Free A1 capacity is often unavailable.
# The OCI API returns OutOfHostCapacity. This script retries periodically
# across availability domains until one launch succeeds, then stops.
#
# It does NOT create resources in other regions and does NOT bypass quota:
# Always Free compute must live in the tenancy home region (ap-singapore-1).
set -u

REGION="${OCI_REGION:-ap-singapore-1}"
SHAPE="${OCI_SHAPE:-VM.Standard.A1.Flex}"
OCPUS="${OCI_OCPUS:-2}"
MEMORY_GB="${OCI_MEMORY_GB:-12}"
SLEEP_SECONDS="${OCI_RETRY_SLEEP_SECONDS:-300}"
MAX_ROUNDS="${OCI_MAX_ROUNDS:-0}"   # 0 = forever; set e.g. 12 for a 1-hour test
DISPLAY_NAME="${OCI_DISPLAY_NAME:-prsocial-playwright-sg}"
COMPARTMENT_ID="${OCI_COMPARTMENT_ID:-}"
SUBNET_ID="${OCI_SUBNET_ID:-}"
IMAGE_ID="${OCI_IMAGE_ID:-}"
SSH_AUTHORIZED_KEYS_FILE="${OCI_SSH_AUTHORIZED_KEYS_FILE:-$HOME/.ssh/id_rsa.pub}"

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }

need() { command -v "$1" >/dev/null 2>&1 || { echo "Missing dependency: $1" >&2; exit 2; }; }
need oci
need jq

if [ -z "$COMPARTMENT_ID" ]; then
  # Root compartment = tenancy itself in a personal tenancy. If your instances
  # must live in a child compartment, export OCI_COMPARTMENT_ID explicitly.
  COMPARTMENT_ID="$(oci iam tenancy get --tenancy-id "$(oci iam region-subscription list --query 'data[?\"is-home-region\"].id | [0]' --raw-output 2>/dev/null || oci iam user list --all --query 'data[0].\"compartment-id\"' --raw-output)" \
    --query 'data.id' --raw-output 2>/dev/null || true)"
fi
if [ -z "$COMPARTMENT_ID" ]; then
  COMPARTMENT_ID="$(oci iam compartment list --all --query "data[0].id" --raw-output 2>/dev/null || true)"
fi

if [ -z "$SUBNET_ID" ]; then
  SUBNET_ID="$(oci network subnet list --compartment-id "$COMPARTMENT_ID" \
    --query "data[?contains(\"display-name\", 'public')].id | [0]" --raw-output 2>/dev/null || true)"
fi
if [ -z "$SUBNET_ID" ]; then
  SUBNET_ID="$(oci network subnet list --compartment-id "$COMPARTMENT_ID" \
    --query "data[0].id" --raw-output 2>/dev/null || true)"
fi

if [ -z "$IMAGE_ID" ]; then
  IMAGE_ID="$(oci compute image list --compartment-id "$COMPARTMENT_ID" \
    --operating-system "Oracle Linux" --operating-system-version "9" --state AVAILABLE \
    --shape "$SHAPE" --sort-by TIMECREATED --sort-order DESC \
    --query "data[0].id" --raw-output)"
fi

[ -n "$COMPARTMENT_ID" ] || { echo "Could not resolve compartment OCID. Set OCI_COMPARTMENT_ID." >&2; exit 2; }
[ -n "$SUBNET_ID" ] || { echo "Could not resolve subnet OCID. Set OCI_SUBNET_ID." >&2; exit 2; }
[ -n "$IMAGE_ID" ] || { echo "Could not resolve image OCID. Set OCI_IMAGE_ID." >&2; exit 2; }
[ -f "$SSH_AUTHORIZED_KEYS_FILE" ] || { echo "SSH public key not found: $SSH_AUTHORIZED_KEYS_FILE" >&2; exit 2; }

SSH_METADATA="$(printf 'ssh_authorized_keys=%s' "$(cat "$SSH_AUTHORIZED_KEYS_FILE")")"

mapfile -t AVAILABILITY_DOMAINS < <(oci iam availability-domain list --query 'data[].name' --raw-output)
if [ "${#AVAILABILITY_DOMAINS[@]}" -eq 0 ]; then
  echo "No availability domains returned. Check OCI config/region." >&2
  exit 2
fi

log "Home-region claim loop for $REGION"
log "shape=$SHAPE ocpus=$OCPUS memory=${MEMORY_GB}GB sleep=${SLEEP_SECONDS}s"
log "availability domains: ${AVAILABILITY_DOMAINS[*]}"
log "image=$IMAGE_ID subnet=$SUBNET_ID"

round=0
while true; do
  round=$((round + 1))
  if [ "$MAX_ROUNDS" -gt 0 ] && [ "$round" -gt "$MAX_ROUNDS" ]; then
    log "Max rounds reached ($MAX_ROUNDS); exiting without an instance."
    exit 3
  fi

  for ad in "${AVAILABILITY_DOMAINS[@]}"; do
    log "Round $round: trying $ad"
    output="$(oci compute instance launch \
      --compartment-id "$COMPARTMENT_ID" \
      --availability-domain "$ad" \
      --shape "$SHAPE" \
      --image-id "$IMAGE_ID" \
      --subnet-id "$SUBNET_ID" \
      --display-name "$DISPLAY_NAME" \
      --assign-public-ip true \
      --metadata "$SSH_METADATA" \
      --shape-config-ocpus "$OCPUS" \
      --shape-config-memory-in-gbs "$MEMORY_GB" \
      --wait-for-state RUNNING \
      --max-wait-seconds 300 2>&1)"
    status=$?
    if [ "$status" -eq 0 ]; then
      instance_id="$(printf '%s' "$output" | jq -r '.data.id // empty')"
      public_ip="$(oci compute instance list --compartment-id "$COMPARTMENT_ID" \
        --display-name "$DISPLAY_NAME" --query "data[0].\"primary-private-ip\"" --raw-output 2>/dev/null || true)"
      log "SUCCESS instance_id=$instance_id"
      log "Next: open the instance in OCI Console, note its public IP, then SSH in and deploy ServerPlaywright (ARM64)."
      printf '%s\n' "$output"
      exit 0
    fi

    if printf '%s' "$output" | grep -Eqi 'OutOfHostCapacity|Out of capacity|capacity.*shape|ServiceUnavailable|TooManyRequests'; then
      log "Capacity unavailable in $ad; continuing."
    else
      log "Launch failed in $ad (exit $status):"
      printf '%s\n' "$output" | tail -20
      # Quota/auth/network errors will not fix themselves by retrying every
      # AD; stop loudly instead of spinning forever.
      case "$output" in
        *LimitExceeded*|*NotAuthorized*|*InvalidParameter*|*ImageNotFound*|*SubnetNotFound*) exit 4 ;;
      esac
    fi
  done

  log "No capacity this round; sleeping ${SLEEP_SECONDS}s"
  sleep "$SLEEP_SECONDS"
done
