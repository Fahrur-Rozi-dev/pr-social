# Oracle Singapore retry-claim (Always Free Ampere A1)

Purpose: keep trying to launch one Always Free ARM instance in
`ap-singapore-1` until capacity appears. Singapore A1 capacity is often
reported as `OutOfHostCapacity`; this script does the boring retries for you.

## Hard limits (read this first)

- Always Free compute must be in the tenancy **home region**. For this
  account that is `ap-singapore-1`; it cannot be changed after signup.
- The script therefore only tries availability domains **inside**
  `ap-singapore-1`. It cannot conjure a free instance in another region.
- Current Always Free Ampere allowance is commonly **2 OCPU / 12 GB**
  (older pages still say 4 OCPU / 24 GB). The script defaults to 2/12.
- Oracle may reclaim idle Always Free instances. Keep the worker doing real
  work and back up the Chrome profile/state volume.

## Prerequisites

Run this from the laptop or from the existing EC2 host:

```bash
# OCI CLI configured for the Singapore-home tenancy
oci iam region home-region-get

# Tools used by the script
sudo apt-get install -y jq   # Debian/Ubuntu EC2
# macOS: brew install jq
```

OCI config should point at the tenancy whose home region is
`ap-singapore-1`. Verify before launching anything:

```bash
oci iam region list --query 'data[?contains(name, `ap-singapore-1`)].name'
```

## Usage

```bash
chmod +x claim-sg.sh

# Optional explicit overrides (recommended):
export OCI_COMPARTMENT_ID="ocid1.compartment.oc1..aaaa..."
export OCI_SUBNET_ID="ocid1.subnet.oc1..aaaa..."
export OCI_IMAGE_ID="ocid1.image.oc1..aaaa..."
export OCI_SSH_AUTHORIZED_KEYS_FILE="$HOME/.ssh/id_rsa.pub"

# Forever (Ctrl-C to stop). Retries every 5 minutes by default.
./claim-sg.sh

# Bounded smoke test (12 rounds ≈ 1 hour with default sleep):
OCI_MAX_ROUNDS=12 ./claim-sg.sh

# Smaller first claim if 2 OCPU/12 GB keeps failing:
OCI_OCPUS=1 OCI_MEMORY_GB=6 ./claim-sg.sh
```

Useful knobs:
- `OCI_RETRY_SLEEP_SECONDS` (default `300`)
- `OCI_MAX_ROUNDS` (`0` = forever)
- `OCI_DISPLAY_NAME` (default `prsocial-playwright-sg`)
- `OCI_SSH_AUTHORIZED_KEYS_FILE`

## After a successful claim

1. Note the instance public IP in OCI Console.
2. SSH in, install Docker, mount/prepare persistent `/data`, and deploy the
   sibling `ServerPlaywright` worker (ARM64 image build on the host).
3. Log into Instagram only in that ARM instance's Chromium profile via the
   private noVNC flow, then set `SETUP_ONLY=false` for the first order.

## Failure meanings

- `OutOfHostCapacity` / “out of capacity for shape”: keep retrying.
- `LimitExceeded`: tenancy quota/account limit problem — retrying the same
  shape will not fix it; check Always Free limits in the Console.
- `NotAuthorized`: API key/permissions problem.
- `ImageNotFound` / subnet errors: fix the exported OCIDs above.
