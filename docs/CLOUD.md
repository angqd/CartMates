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
| Firewall | Stack security group: no inbound, all outbound | The bot long-polls Telegram; nothing needs to reach it |
| IAM | Stack instance role: `AmazonSSMManagedInstanceCore` only; GitHub deploy role limited to SSM commands on the `cartmates` server | Least privilege |
| Cost guard | Budget `cartmates-monthly` ($5), email at 80% actual / 100% forecast | Counts spend after credits, so it only fires on real money |

## Status

- [x] AWS CLI, uv, Session Manager plugin, AWS Agent Toolkit on the Mac (`cartmates` profile)
- [x] IAM role, security group, EC2 instance, budget
- [x] Docker + Compose on the server (cloud-init user data)
- [x] Swiggy reachability from AWS: unauthenticated probe
- [x] Swiggy full path from AWS: OAuth paste-back login, reads, cart write + restore
- [x] Repo: `compose.prod.yml`, `scripts/deploy.sh`, `scripts/backup.sh`, `docs/hosting.md`
- [ ] Dev bot (second BotFather bot) for the Mac
- [x] Daily EBS snapshots of the data volume (DLM, keep 7) and nightly SQLite backups (cron) on the server
- [ ] Copy backups off the server (optional; snapshots already live outside the instance)
- [x] CI: GitHub Actions tests + gitleaks on push (green); deploy workflow on `prod-*` tags via OIDC + SSM (written, not yet run)
- [x] CloudFormation template `infra/cartmates.yaml` (lint + validate pass, NOT deployed)
- [x] Tore down the hand-made resources and deployed the `cartmates` stack (2026-12-04): server online in SSM, Docker + Compose, data volume mounted at `/opt/cartmates/data`, swap, nightly backup cron, DLM snapshots, budget, OIDC deploy role
- [x] GitHub: vars AWS_DEPLOY_ROLE_ARN + AWS_REGION, `production` environment (tag `prod-*`, branch `main`), `main` protected (PR required, `test` + `secrets` must pass, applies to admins, no force-push/delete), secret scanning + push protection
- [x] Cutover from the Mac (2026-12-05): Mac bot stopped, `registry.db` + 2 household DBs moved via a temporary private S3 bucket and a 10-minute presigned URL (bucket deleted after), first release `prod-2026-12-05` live
- [x] Alerts: CloudWatch status-check alarm -> SNS email (server down/stopped); `scripts/watchdog.sh` cron -> Telegram (bot down/up/crash, disk); uptime log in `data/metrics/`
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

### 2026-12-04: deploy pieces (`compose.prod.yml`, `scripts/`, `docs/hosting.md`)

- `ports: !override` works on Compose v5; `docker compose -f compose.yml -f compose.prod.yml config`
  shows Phoenix with only `127.0.0.1:6007->6006`. `config` needs a `.env` to exist (an empty one is
  enough), so check it in a temp copy, never next to the real one.
- `deploy.sh` checks out another commit, which can rewrite the script while bash is still reading
  it. The body is one `main()` function called from the last line, so bash has read all of it
  before the checkout. A deploy therefore runs the previous release's `deploy.sh`.
- The commit the handoff names for the first deploy (b8a9fe8, before M9) has no `compose.prod.yml`
  or `scripts/`. Deploying it as-is would start Phoenix on a public port, so `deploy.sh` refuses any
  tag without `compose.prod.yml`. The first `prod-*` tag must be a commit that has these files.
- `grep -q` in a pipe under `set -o pipefail` can report "not found" when the text is there: grep
  exits early, the writer gets SIGPIPE, and the pipe fails. The ready check uses `grep >/dev/null`.
- `DEPLOYED` sits untracked in the repo, so the "no local edits" check ignores untracked files
  (`git status --untracked-files=no`). `data/` and `.env` are gitignored anyway.
- SQLite `.backup` copies keep the WAL flag in the header; opening one for `integrity_check` leaves
  empty `-wal`/`-shm` files, which the backup script removes. A restore uses the copy as is.

### 2026-12-04: pipeline, CI and infra as code

- First CI run failed on Linux only: an idle-lane test moved its fake clock before the handler's
  `finally` stamped `last_event`. Reproduced in a `python:3.14` container, fixed with `House.idle()`.
  Lesson: "reply was sent" is not "handler finished".
- Pushing `.github/workflows/*` needs a token with the `workflow` scope.
- Unauthenticated GitHub API = 60 requests/hour; a 10 s poll loop burns it. Job logs need auth even on
  a public repo. Use `gh` (authenticated) for CI logs and `gh run watch`.
- The stack keeps SQLite on its own EBS volume (Snapshot on delete/replace) so replacing the server
  never loses data; the AMI is pinned so stack updates never replace the server by surprise.
- Next: owner approves teardown + stack deploy, then GitHub settings, `.env` on the server, first
  `prod-*` tag, cutover.

### 2026-12-04: stack deployed

- Hand-made resources were deleted in dependency order: instance (wait for `terminated`), role out of
  the instance profile, profile, policy detach, role, security group, budget.
- `aws cloudformation deploy` created all 12 resources first time. The server was Online in SSM
  within a couple of minutes; cloud-init finished cleanly.
- The data volume got a UUID-based `fstab` line with `nofail`, so a missing volume never blocks boot.
- Next: GitHub settings, `.env` on the server over Session Manager, first `prod-*` tag, cutover.
- `.env` moved to the data volume (`data/.env`, link at `/opt/cartmates/.env`). Before, it sat on the
  root disk and a server rebuild would lose it, including `CARTMATES_MASTER_KEY` (without which the
  stored Swiggy logins can't be decrypted). Changing `UserData` stopped and started the server (same
  instance id); user data only runs on first boot, so the link was also made by hand on the live server.
- `aws cloudformation deploy` without `--tags` removes stack tags set earlier; always pass
  `--tags Project=cartmates`. Preview with `--no-execute-changeset` first.

### 2026-12-04: GitHub settings

- Secret scanning and push protection were already on: GitHub enables them by default on public repos.
- Set with `gh`: repo variables, the `production` environment with deployment rules (tag `prod-*`,
  branch `main`), and classic branch protection on `main`. Check names are the job names (`test`,
  `secrets`). 0 approvals required, since it's a solo repo: the PR is there for the CI gate.
- From here, every change goes branch -> PR -> green CI -> merge. This note was the first.

### 2026-12-05: cutover and first deploy

- Moving the data: no inbound ports and no S3 permissions on the server, so a temporary private bucket
  plus a presigned URL (`curl` on the server) did it. Checked by sha256 on both ends and
  `PRAGMA integrity_check` on each DB. Bucket deleted straight after.
- macOS `tar` adds AppleDouble `._*` files (and `LIBARCHIVE.xattr` headers). One was `households/._1.db`,
  which looks like a household DB. Deleted them; next time use `COPYFILE_DISABLE=1 tar ... --no-xattrs`.
- `find -size -1k` rounds up to whole KiB, so it matches only empty files. Match by name instead.
- SSM `AWS-RunShellScript` runs `sh` (dash): `set -o pipefail` fails. Wrap multi-line scripts in `bash <<'EOS'`.
- The first tag deploy failed safely: OIDC, the deploy role and SSM all worked, but the workflow copied
  `deploy.sh` to `/tmp`, and the script finds the repo from its own path (`scripts/..`), so it looked
  in `/` and stopped at "`.env` is missing". Ran the same release by hand from the repo to end the
  downtime, then fixed the workflow to write the copy to `scripts/.deploy-run.sh`.
- A tag push uses the workflow file *at that tag*, so the fix only covers tags made after it. To redeploy
  an older tag (rollback), use "Run workflow" (`workflow_dispatch`) from `main`, which uses `main`'s file.
- Phoenix starts a few seconds after the bot, so the first span batch fails with "connection refused".
  Harmless; later batches go through.

### 2026-12-05: alerts

- Two layers: a CloudWatch alarm on `StatusCheckFailed` (`TreatMissingData: breaching`, so a stopped server
  alarms too) emails through SNS; a 5-minute root cron on the server checks the container and messages
  Telegram. The cron can't report its own server being down; the alarm can't see the bot. Both are free tier.
- The watchdog cron is written by `deploy.sh`, not the server's user data: changing `UserData` stops and
  starts the server, and a deploy-installed cron also stays in step with the code.
- `docker inspect` on a missing container prints an empty line before failing, so `read` succeeds with
  empty fields. Check for an empty status, not just the exit code.
- The bot token reaches `curl` on stdin as a config file (`-K -`), so it's never in `ps` or curl's errors.
