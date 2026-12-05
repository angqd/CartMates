# Developing CartMates (for people and agents)

Read this before changing code. It covers how a change reaches production and what in the code that path
depends on. Code rules (transactions, Swiggy write tools, secrets, tests) are in
`.claude/skills/cartmates-conventions` and `docs/DESIGN.md`. Server operations are in `docs/hosting.md`.
`docs/CLOUD.md` is the hosting log.

## Where things run

| | Where | Bot token |
|---|---|---|
| Production | One AWS EC2 server (`ap-southeast-2`), Docker Compose, release = a `prod-*` tag | The real bot |
| Development | Your machine, `docker compose up` or `python -m cartmates` | A **separate dev bot**, never the real one |

Telegram lets only **one process poll a bot token**. Starting the bot locally with the production token takes
messages away from production, and both copies misbehave. Never run with the production token anywhere
but the server.

## How a change reaches production

```
branch -> PR -> CI (test + secrets) -> merge to main -> tag prod-YYYY-MM-DD[.N] -> Deploy workflow -> server
```

1. **Branch and PR.** `main` is protected: no direct pushes, no force-push. A PR can merge only when both
   required checks pass. This applies to admins too.
   - `test`: `pytest -rf` on Linux, Python 3.14 (`.github/workflows/ci.yml`).
   - `secrets`: gitleaks over the full history.
2. **Merging does not deploy.** `main` can be ahead of production.
3. **A tag deploys.** The owner pushes `prod-YYYY-MM-DD` (or `.2`, `.3` for later releases that day).
   `.github/workflows/deploy.yml` then:
   - checks the tag name;
   - runs CI again on the tag;
   - gets a 1-hour AWS role through GitHub OIDC (there are no stored AWS keys);
   - sends an SSM command to the server.
4. **The server runs the tag's `scripts/deploy.sh`.** That script:
   - takes a predeploy backup;
   - checks out the tag (detached);
   - runs `docker compose -f compose.yml -f compose.prod.yml up -d --build`;
   - waits up to 90 s for the log line `cartmates ready`;
   - fails if the container restarts.
5. **Rollback is code-only.** Redeploy the previous tag with "Run workflow" (`workflow_dispatch`) from `main`.
   Restoring data is a separate, manual step (`docs/hosting.md`).

Agents: don't push to `main`, create or push `prod-*` tags, run deploys, touch AWS, or stop or restart any
running bot. The owner does those. Work on a branch and open a PR.

## Things in the code the deploy path depends on

- **The `cartmates ready` log line** (`cartmates/__main__.py`) is how `deploy.sh` knows the bot started.
  Don't rename it or log it before startup has really finished.
- **Migrations run at startup and only go forward.**
  - Each migration is a new numbered `.sql` file (`cartmates/store/migrations/`,
    `cartmates/store/registry_migrations/`).
  - Rollback only redeploys old code, and it runs against a database the new code already migrated. So keep
    migrations **additive**: add tables and columns, and don't drop or rename them in the same release that
    stops using them (expand, then contract in a later release).
  - Never edit a migration that has shipped.
- **New settings (env vars):**
  - Add each one to `.env.example`, and give it a safe default in `cartmates/config.py`.
  - The server's `.env` is edited by hand (`/opt/cartmates/data/.env`). A required new variable with no
    default crashes the bot on deploy, and the deploy fails. If a release needs one, say so in the PR so the
    owner adds it first.
- **Dependencies:**
  - Pin them in `requirements.txt`.
  - The image is built **on the server** (a t3.small: 2 vCPU, 2 GB RAM, 1 GB swap). Heavy packages slow
    every deploy and can run it out of memory.
- **Data files:**
  - The layout is `data/registry.db`, `data/households/<id>.db`, `data/backups/`, `data/.env`.
  - `scripts/backup.sh` copies `registry.db` and `households/*.db`. A new database file needs adding there,
    or it isn't backed up.
  - The whole `data/` folder is a separate disk with daily snapshots.
- **Ports:**
  - `compose.prod.yml` binds Phoenix to `127.0.0.1` only.
  - Don't add public ports. The server's firewall has no inbound rules, and nothing needs them: the bot
    long-polls Telegram.
- **Log line contracts:** besides `cartmates ready`, people read `turn: rounds=… tools=… outcome=…` in logs.
  Keep that line's fields stable, or update `docs/hosting.md`.
- **Tracing:** Phoenix traces include message text and tool arguments (on by default,
  `CARTMATES_TRACE_CONTENT`). Never put tokens, login URLs or codes in span attributes.
- **Latency:** production is in Sydney, so each Swiggy call takes about 0.2 s longer than from India. Don't
  tune timeouts to local timings.

## Before you open a PR

- Run `.venv/bin/python -m pytest -q -rf` and read the output; don't pipe it through anything that can hide
  a failure.
- Enable the secret-scan hook once per clone: `git config core.hooksPath .githooks` (needs `gitleaks`).
- CI runs on Linux. Timing-sensitive tests have flaked there but not on macOS, twice so far:
  - a fake clock moved before a handler finished;
  - a timestamped folder name crossed a second boundary.

  Wait for real conditions, and keep clock-derived values out of comparisons.
- **The repo is public.** No account IDs, IPs, emails, instance IDs, tokens, or Claude session links in
  code, docs, commit messages or PR text.
- Agent-quality changes (prompt, tools, model) should also pass the evals once they exist (`docs/eval_plan.md`).

## Pointers

| File | What |
|---|---|
| `docs/hosting.md` | Server runbook: shell access, deploy, logs, Phoenix, backups, rollback, rebuild |
| `docs/CLOUD.md` | Hosting progress and lessons learned |
| `infra/cartmates.yaml` | CloudFormation: server, data disk, snapshots, deploy role, budget |
| `.github/workflows/` | `ci.yml` (tests + gitleaks), `deploy.yml` (tag deploys) |
| `scripts/deploy.sh`, `scripts/backup.sh` | What runs on the server |
| `compose.yml`, `compose.prod.yml` | Containers; prod override (Phoenix local-only, log rotation, restart policy) |
