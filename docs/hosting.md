# Hosting runbook

The bot runs on one EC2 server (Ubuntu 24.04, `ap-southeast-2`) with Docker Compose.
There is no SSH. You reach the server with AWS Session Manager (SSM).
Background and decisions are in `docs/CLOUD.md`.

Placeholders: `<instance-id>` is the EC2 instance id. This repo is public, so never write real
ids, IPs or account numbers in it.

## Layout on the server

| Path | What |
|---|---|
| `/opt/cartmates` | This repo, checked out at a release tag (detached) |
| `/opt/cartmates/data/.env` | Secrets. Placed by hand, `chmod 600`. Never in git. On the data volume so it survives a rebuild and is in the snapshots |
| `/opt/cartmates/.env` | A link to `data/.env` (made by the server's user data). Compose reads it from here |
| `/opt/cartmates/data` | Bot data: `registry.db` and `households/<id>.db` (SQLite, WAL mode) |
| `/opt/cartmates/data/metrics/uptime.log` | One line per watchdog run (every 5 min): `up` or `down <reason>` |
| `/opt/cartmates/data/backups` | Backup sets: `nightly-*`, `predeploy-*`. Also old manual ones (`v1-*`, `pre-m9-*`, `.env.pre-m8`); leave those alone |
| `/opt/cartmates/DEPLOYED` | Which tag is live, its commit, when, and the previous tag |

Production always uses both compose files. Phoenix then listens only on the server itself:

```sh
docker compose -f compose.yml -f compose.prod.yml <command>
```

## Get a shell

```sh
aws ssm start-session --target <instance-id> --profile cartmates --region ap-southeast-2
sudo -i
cd /opt/cartmates
```

Commands below assume this root shell in `/opt/cartmates`.

## First-time setup

1. Clone the repo:
   ```sh
   git clone https://github.com/angqd/CartMates.git /opt/cartmates
   cd /opt/cartmates
   mkdir -m 700 data
   ```
2. Place `.env` (use `.env.example` as the list of keys). Do it in a Session Manager shell, not
   with `aws ssm send-command`: send-command keeps the command text in its history.
   ```sh
   install -m 600 /dev/null data/.env
   nano data/.env   # paste the values, save
   ls -l .env       # should be a link: .env -> /opt/cartmates/data/.env
   ```
   On a hand-built server without the link: `ln -s /opt/cartmates/data/.env .env`.
   Leave `DATA_DIR` out. The image sets it to `/data`.
3. If moving from another machine: stop the bot there first (`docker compose stop`). Then copy
   its `data/registry.db` and `data/households/` (with any `-wal`/`-shm` files) into `data/`.
   Never run the production bot token in two places at once.
4. Install the nightly backup (03:15 UTC):
   ```sh
   ( crontab -l 2>/dev/null | grep -v cartmates/scripts/backup.sh
     echo '15 3 * * * /opt/cartmates/scripts/backup.sh nightly >> /var/log/cartmates-backup.log 2>&1'
   ) | crontab -
   crontab -l
   ```
5. Deploy a tag (next section).

## Deploy

Releases are git tags named `prod-YYYY-MM-DD`. A second release on the same day is
`prod-YYYY-MM-DD.2`. The server never runs a branch.

Normal way: tag a commit on your Mac and push the tag. CI runs the deploy over SSM.

```sh
git tag prod-2026-12-05 <commit>
git push origin prod-2026-12-05
```

Manual way (CI is down, or first deploy), in the root shell:

```sh
/opt/cartmates/scripts/deploy.sh prod-2026-12-05
```

What `deploy.sh` does:
1. Refuses if the tag name is wrong, `.env` is missing, or tracked files were edited on the server.
2. Takes a `predeploy` backup (skipped on the very first deploy, when there is no data yet).
3. Fetches tags and checks out the tag. Refuses if the tag has no `compose.prod.yml`.
4. Writes `DEPLOYED` and prints the previous tag.
5. Rebuilds and starts: `up -d --build --remove-orphans`.
6. Waits up to 90 s for `cartmates ready` in the log, then prints the last 40 log lines.
   Fails if the bot never got ready or keeps restarting.
7. Prunes old Docker images so the disk doesn't fill.

A deploy runs the `deploy.sh` that was checked out *before* it. Changes to `deploy.sh` take
effect from the next deploy.

After a deploy, check in the group: `/status`, add an item, `/list`.

## Logs

```sh
docker compose -f compose.yml -f compose.prod.yml logs --tail 100 cartmates
docker compose -f compose.yml -f compose.prod.yml logs -f cartmates     # follow; Ctrl-C to stop
cat DEPLOYED
tail -n 20 /var/log/cartmates-backup.log
```

Docker keeps at most 3 x 10 MB of logs per container. Don't set `httpx` to DEBUG: Telegram
URLs contain the bot token.

## Phoenix (traces)

Phoenix records prompts and tool results, so it is not public. Open it through SSM port
forwarding from your Mac:

```sh
aws ssm start-session --target <instance-id> \
  --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["6007"],"localPortNumber":["6007"]}' \
  --profile cartmates --region ap-southeast-2
```

Leave it running and open http://localhost:6007.

## Add a household

The bot's "not set up" reply in a new group shows the chat id (a negative number). Then:

```sh
docker compose -f compose.yml -f compose.prod.yml exec cartmates \
  python -m cartmates.admin add-household <chat_id>
```

It is safe to run while the bot is running.

## Pause, resume and broadcast

To take groups offline for repairs without stopping the bot. The router reads each household's status on every
message, so these take effect at once, with no restart. A paused group gets "CartMates is paused in this group for
repairs. The host will post here when it's back." (at most once per chat every 10 minutes).

```sh
# Every household: status, chat id, queued lines, last activity (household files opened read-only)
docker compose -f compose.yml -f compose.prod.yml exec cartmates python -m cartmates.admin households

# Pause by id, or every active household but some. Refuses (and names) any with an order claimed, quoting or
# checking out; --force pauses them anyway. Broken and deleted households are never touched. Safe to rerun.
docker compose -f compose.yml -f compose.prod.yml exec cartmates python -m cartmates.admin pause 2 3
docker compose -f compose.yml -f compose.prod.yml exec cartmates python -m cartmates.admin pause --all-except 1

# Resume by id, or every paused household
docker compose -f compose.yml -f compose.prod.yml exec cartmates python -m cartmates.admin resume 2 3
docker compose -f compose.yml -f compose.prod.yml exec cartmates python -m cartmates.admin resume --all

# Post to the groups (default: active households). --dry-run lists the targets without sending.
docker compose -f compose.yml -f compose.prod.yml exec cartmates python -m cartmates.admin broadcast \
  "CartMates is back. Thanks for waiting." --status inactive --dry-run
docker compose -f compose.yml -f compose.prod.yml exec cartmates python -m cartmates.admin broadcast \
  "CartMates is back. Thanks for waiting." --ids 2 3
```

- pause and resume print a before/after table of id and status. pause exits 1 if it refused any household.
- broadcast prints `sent` or `failed: HTTP <code>` (or the error type) per household and exits 1 if any failed.
  It never prints the bot token.
- To tell paused groups they're back: broadcast to `--status inactive` first, then `resume --all`.

## Alerts

Two layers, because a check on the server can't report the server itself being down.

| What | How | Goes to |
|---|---|---|
| Server down or stopped | CloudWatch alarm `cartmates-server-down`: EC2 status checks failing (or no data, e.g. stopped) 3 of 5 minutes. Also sends "OK" when it recovers | Email, via SNS topic `cartmates-alerts` (confirm the subscription email once) |
| Bot down, back up, crash-restarted; disk ≥ 85% | `scripts/watchdog.sh`, root cron every 5 min (`/etc/cron.d/cartmates-watchdog`, written by `deploy.sh`). "Down" needs 2 failed checks in a row, so a deploy doesn't alert | Telegram, to `ALERT_CHAT_ID` in `data/.env` |

- The watchdog also appends `<time> up|down [reason]` to `data/metrics/uptime.log` every run: the source for an
  uptime %. Its own log is `/var/log/cartmates-watchdog.log` (only events, not every run).
- `ALERT_CHAT_ID` is your Telegram user id. Send the bot a private message first (Telegram doesn't let bots
  message people who never wrote to them), then add `ALERT_CHAT_ID=<id>` to `data/.env`. The bot also sends user reports (`/report`) there.
- Not covered: the bot process running but stuck. Users will notice first.
- Test a Telegram alert without touching the bot:
  `WATCHDOG_CONTAINER=nope WATCHDOG_STATE_DIR=/tmp/wd WATCHDOG_UPTIME_LOG=/tmp/wd/up.log scripts/watchdog.sh` twice
  (the second run sends "DOWN"), then once without `WATCHDOG_CONTAINER` ("back up"); `rm -r /tmp/wd`.

## Usage report

`scripts/usage_report.py` prints totals across every household: households, members and who messaged, agent turns,
reply times (p50/p90/p95), tokens and the cached share, estimated model cost, orders and their value, Swiggy calls and
errors per tool, user reports and uptime. It opens every database read-only and uses only the standard library, so
run it with the server's python3 while the bot is live:

```
sudo python3 /opt/cartmates/scripts/usage_report.py --test 1,2
```

- `--test` lists the household ids that are test groups; they're reported apart from the real ones.
- It prints totals only: no names, chat ids or message text. From `data/.env` it reads only `AGENT_MODEL`,
  `USD_INR` and the `LLM_PRICE_*` settings. Cost appears once `LLM_PRICE_IN` and `LLM_PRICE_OUT` are set.
- Turns, tokens and Swiggy calls start at the release that added `token_usage` and `swiggy_calls` (M10, 5 Dec 2026).
- Over SSM `send-command`, `cd /opt/cartmates && python3 scripts/usage_report.py --test 1,2`.

## Backups

- `scripts/backup.sh [label]` copies `registry.db` and every `households/*.db` into
  `data/backups/<label>-<UTC time>/`. It uses SQLite's online backup, so the bot can keep running.
- Every copy must pass `PRAGMA integrity_check`, or the script fails and keeps nothing.
- It keeps the newest 7 sets per label (`nightly`, `predeploy`) and deletes older ones of that label.
- Take one by hand any time: `scripts/backup.sh manual`.
- These backups are on the same disk as the data. They don't survive losing the server.

## Rollback

Pick the smallest step that fixes it.

### 1. Code only: redeploy the previous tag

`DEPLOYED` and the deploy output show the previous tag.

```sh
cat DEPLOYED
/opt/cartmates/scripts/deploy.sh <previous-tag>
```

This changes code only. The data stays as the bad release left it. That is safe when the bad
release's migrations only added things (new tables or columns). If it changed or dropped
something the old code needs, you also need step 2.

### 2. Data damaged: restore one backup set

Only if the data itself is wrong. You lose every write made since that backup.

1. Stop the bot:
   ```sh
   docker compose -f compose.yml -f compose.prod.yml stop cartmates
   ```
2. Pick ONE set and restore ALL files from it: the registry and every household. Never mix
   files from different sets; the registry and households must match.
   ```sh
   ls data/backups/
   set=data/backups/predeploy-20261205T031500Z      # the set you chose
   aside="data/damaged-$(date -u +%Y%m%dT%H%M%SZ)"
   mkdir -m 700 "$aside"
   mv data/registry.db* data/households "$aside"/     # keep the damaged files, and their -wal/-shm
   cp -a "$set/registry.db" data/
   cp -a "$set/households" data/
   rm -f data/registry.db-wal data/registry.db-shm data/households/*.db-wal data/households/*.db-shm
   chmod 700 data/households; chmod 600 data/registry.db data/households/*.db
   ```
   A household added after that backup is not in it. Add it again afterwards.
3. If the code must go back too, deploy the old tag now (step 1). Otherwise start the bot:
   ```sh
   docker compose -f compose.yml -f compose.prod.yml start cartmates
   docker compose -f compose.yml -f compose.prod.yml logs --tail 40 cartmates
   ```
4. Check `/status` and `/list` in the group. Delete `data/damaged-*` once you are sure.

## Infrastructure (CloudFormation)

`infra/cartmates.yaml` defines all the AWS pieces in one stack:

- the server: EC2 (`t3.small`, Ubuntu 24.04, 20 GB encrypted root, IMDSv2 only, CPU credits
  `standard`), its SSM-only IAM role, and a security group with no inbound rules;
- a separate encrypted **data volume** mounted at `/opt/cartmates/data`, tagged `Backup=daily`;
- a DLM policy that snapshots it daily at 18:30 UTC (00:00 IST) and keeps 7;
- the GitHub OIDC provider (optional) and the deploy role CI assumes: SSM Run Command with
  `AWS-RunShellScript` on instances tagged `Name=cartmates`, nothing else;
- the `cartmates-monthly` budget ($5, email at 80% actual and 100% forecast).

On first boot the server's user data adds swap, installs Docker, clones the repo into
`/opt/cartmates`, formats the data volume only if it is blank, mounts it, and installs the nightly
backup cron. It is done when `/var/lib/cloud/instance/cartmates-ready` exists (log:
`/var/log/cloud-init-output.log`). Then do First-time setup steps 2, 3 and 5; skip 1 and 4.

Look up the current Ubuntu AMI, then create or update the stack:

```sh
aws ssm get-parameter --name /aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
  --query Parameter.Value --output text --profile cartmates --region ap-southeast-2

aws cloudformation deploy --stack-name cartmates --template-file infra/cartmates.yaml \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides VpcId=<vpc-id> SubnetId=<subnet-id> AvailabilityZone=<az> \
      AmiId=<ami-id> BudgetEmail=<email> CreateGitHubOidcProvider=true \
  --profile cartmates --region ap-southeast-2
```

`<subnet-id>` is a public subnet of the default VPC and `<az>` is that subnet's AZ.
Use `CreateGitHubOidcProvider=false` if the account already has the
`token.actions.githubusercontent.com` provider (`aws iam list-open-id-connect-providers`).
On later updates, keep passing the same `AmiId` unless you mean to replace the server.

Read the outputs (instance id, deploy role ARN, data volume id, security group id):

```sh
aws cloudformation describe-stacks --stack-name cartmates --query 'Stacks[0].Outputs' \
  --output table --profile cartmates --region ap-southeast-2
```

Point CI at the deploy role (GitHub repo > Settings > Secrets and variables > Actions > Variables,
or with `gh`):

```sh
gh variable set AWS_DEPLOY_ROLE_ARN --body "$(aws cloudformation describe-stacks --stack-name cartmates \
  --query "Stacks[0].Outputs[?OutputKey=='DeployRoleArn'].OutputValue" --output text \
  --profile cartmates --region ap-southeast-2)"
gh variable set AWS_REGION --body ap-southeast-2
```

Only one instance may carry the tag `Name=cartmates`: CI deploys to every instance with it.
Retire any hand-made server (or change its tag) before the stack's server goes live.

> **Warning:** changing `AmiId` replaces the server, and changing `InstanceType` stops it (and can
> replace it). The data volume survives a replacement (and `.env` with it); the root disk does
> not, and with it go Docker images and the Phoenix traces. Take a backup first
> (`scripts/backup.sh manual`), and follow "Rebuild the server" below rather than just changing
> the parameter.

## Rebuild the server

To move to a new AMI (or recover a broken server): take a backup, then stop the bot
(`docker compose -f compose.yml -f compose.prod.yml down`) and `umount /opt/cartmates/data`.
Deploy the stack with `AttachDataVolume=false` to detach the data volume. Then deploy again with
`AttachDataVolume=true` and the new `AmiId`: CloudFormation creates the new server, attaches the
volume to it, and deletes the old one. (Doing it in one step fails, because the new server would
try to attach the volume while the old one still holds it.) The new server's user data mounts the
existing data without formatting it and links `.env` back to `data/.env`. Wait for
`cartmates-ready`, check `ls -l /opt/cartmates/.env`, and deploy the live tag with
`scripts/deploy.sh <tag>`. The instance id changes, so
use the new `InstanceId` output for Session Manager. If the data volume itself is lost, create a
volume from its latest DLM snapshot in the same AZ and restore from there.
