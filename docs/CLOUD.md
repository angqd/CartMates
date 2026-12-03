# Cloud hosting: progress and learnings

A running log of moving the bot off the Mac onto AWS. Newest entries at the bottom of each section.
The plan this follows is the hosting handoff (kept outside git). Nothing secret goes in this file: no
account IDs, IPs, tokens or emails. The repo is public.

## Where it runs

| Thing | Choice | Why |
|---|---|---|
| Cloud | AWS, new AWS experience, Free plan (for now) | $100 credits; upgrade to Paid before the plan ends (~6 months) or the project closes |
| Region | `ap-southeast-2` (Sydney) | New-experience projects are locked to one Region by contact address. Mumbai is blocked by a managed SCP. A standard AWS account can pick `ap-south-1` later |
| Server | EC2 `t3.small`, Ubuntu 24.04, 20 GB gp3 encrypted, 1 GB swap | Free-tier eligible on the Free plan. CPU credits set to `standard` so bursts never bill extra |
| Access | SSM Session Manager | No inbound ports, no SSH keys, works for CI deploys too |
| Firewall | Security group `cartmates-sg`: no inbound, all outbound | The bot long-polls Telegram; nothing needs to reach it |
| IAM | `cartmates-ec2-role`: `AmazonSSMManagedInstanceCore` only | Least privilege |
| Cost guard | Budget `cartmates-monthly-5usd`, email at 80% actual / 100% forecast | Counts spend after credits, so it only fires on real money |

## Status

- [x] AWS CLI, uv, Session Manager plugin, AWS Agent Toolkit on the Mac (`cartmates` profile)
- [x] IAM role, security group, EC2 instance, budget
- [x] Docker + Compose on the server (cloud-init user data)
- [x] Swiggy reachability from AWS: unauthenticated probe
- [x] Swiggy full path from AWS: OAuth paste-back login, reads, cart write + restore
- [ ] Repo: `compose.prod.yml`, `scripts/deploy.sh`, `scripts/backup.sh`, `docs/hosting.md`
- [ ] Dev bot (second BotFather bot) for the Mac
- [ ] Daily EBS snapshots (DLM, keep 7) and nightly SQLite backups copied off the server
- [ ] CI: GitHub Actions tests on push; deploy on `prod-*` tags via OIDC + SSM
- [ ] Cutover from the Mac
- [ ] Token refresh from the server (does open bug L1 happen there too?)
- [ ] Upgrade to Paid plan before the Free plan ends

## Learnings

### 2026-11-23: setup

- The AWS Agent Toolkit only lives in `us-east-1`; that's independent of where resources go.
- Free plan and "new AWS experience" are separate things. The Region lock comes from the experience
  (one Region per project, from the contact address), not from the Free plan.
- AWS's installer for the CLI writes to `~/.local/bin`; on this Mac that folder was root-owned, so
  Homebrew (`brew install awscli uv`) was the clean route.

### 2026-12-03: first server and the Swiggy test

- Permissions were checked with dry runs (`--dry-run` / `DryRun: true`) and IAM policy simulation
  before creating anything. A simulation without `aws:RequestedRegion` shows false "explicitDeny"s
  under the project's SCPs; pass the Region as a context key.
- Swiggy's MCP sits behind CloudFront. From the Mac (India) and from Sydney the unauthenticated
  answer was the same `401` + `Bearer` challenge, so AWS IPs are not blocked at the edge.
  Sydney adds ~0.2 s per call versus India.
- Some sites (e.g. ifconfig.co via Cloudflare) do challenge AWS IPs. Swiggy did not, at any step.
- Full test from the server (`swiggy_smoke.py`, run in a `python:3.14-slim` container with the
  bot's pinned `mcp`/`httpx`/`httpx2`): client registration 201, code exchange 200 (access token
  ~120 h), `list_tools` 17 tools, `get_addresses`, `get_cart`, `search_products`, `update_cart`
  (real write, Rs 32 item showed Rs 104 to pay with fees), read-back, and restore. All passed.
  `checkout` was blocked in the script and never called.
- `update_cart` replaces the whole cart, so any test that writes must snapshot and restore it.
- The paste-back OAuth loop works unchanged when hosted: the redirect goes to `localhost` on the
  user's own device, the page fails to load, and the user pastes the URL back. The server never
  needs to be reachable. The PKCE verifier never leaves the server, so the pasted code is useless
  on its own (single use, ~2 minutes).
- SSM `send-command` keeps command text in its history. Fine for a spent one-time code; never
  pass long-lived secrets that way. Put them in files over a Session Manager shell instead.

### 2026-12-03: secret scan before going public-facing

- gitleaks 8.30.1 over the full history (20 commits, all refs): 0 findings. Nothing to rotate.
- Working-tree scan only flagged the gitignored `.env` and `data/backups/.env.pre-m8`, which were
  never committed. Expected: that's where secrets are meant to live.
- Next: gitleaks pre-commit hook + CI step, and GitHub secret scanning / push protection.
