# AWS deployment notes

This is a pilot layout, not a public-facing service.

## Suggested starting point

- **Instance:** EC2 Ubuntu 24.04 LTS, `t3.medium` (2 vCPU / 4 GiB) for one
  headed Chrome worker under Xvfb. Use `t3.large` when testing 2â€“3 workers
  on one host.
- **Storage:** root EBS for OS/Docker plus a separate persistent gp3 volume
  mounted at `/data` (at least 30 GiB to start). Back up only the Chrome
  profile/state directories you intend to preserve; never snapshot secrets
  into a shared AMI.
- **Network:** private subnet or a security group with **no public inbound
  except tightly restricted SSH (or preferably SSM Session Manager)**.
  Attach an Elastic IP/`public_ipv4` only if you need outbound-only access
  through NAT/instance routing; inbound browser/debug ports stay closed.
- **Access:** SSM Session Manager, Tailscale, or WireGuard. Keep 19825
  (OpenCLI daemon), 5900 (VNC), and 6080 (noVNC) bound to loopback/private
  interfaces only.
- **Secrets:** put `PRSOCIAL_API_TOKEN` in SSM Parameter Store (SecureString)
  or Secrets Manager and inject it at container start. Do not bake it into
  the image or commit `.env`.

## Host setup sketch

```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"   # re-login afterwards
```

Mount the persistent volume at `/data` before starting Compose so Chrome
profiles and worker state survive instance stop/start.

## Cost guardrails

- The worker enforces API pacing: it waits `retry_after` for
  `empty`/`flood`/`account_limit`/`account_paused` and keeps the 15-second
  inter-action delay. Unlimited mode therefore does **not** mean hammering
  the API without pauses.
- Stop the instance when idle; EBS preserves logins/state.
- Add workers horizontally per account subset instead of opening many Chrome
  profiles in one container.

## Egress/IP note

AWS datacenter egress is convenient but looks like datacenter traffic to
Instagram. If account safety becomes the limiting factor, route a worker's
egress through a dedicated home exit node or sticky residential/mobile proxy
assigned consistently to that account group. Do not rotate egress per
request.
