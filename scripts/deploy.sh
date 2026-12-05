#!/usr/bin/env bash
# Deploy a release tag on the server. Run as root from anywhere; it works in the repo it lives in.
#
#   /opt/cartmates/scripts/deploy.sh prod-2026-12-05      (or prod-2026-12-05.2 for a second one that day)
#
# Steps: predeploy backup, fetch tags, check out the tag (detached), record it in DEPLOYED,
# install the watchdog cron (scripts/watchdog.sh), rebuild and start with the production override,
# wait for "cartmates ready", prune old images.
# Exits non-zero if anything fails or the bot doesn't come up. See docs/hosting.md.
#
# This script checks out another commit, which can replace this very file while it runs.
# Bash reads a script as it goes, so a changed file could make it run half old, half new
# lines. To avoid that, everything is inside main(), and the last line calls main and exits.
# Bash has to read the whole function before it can call it, so the checkout can't change
# what runs. The effect: a deploy always runs the deploy.sh that was checked out before it,
# and changes to this file take effect from the next deploy on.
#
# Never prints secrets: no `set -x`, and .env is only checked for existence.
set -euo pipefail

main() {
    local tag="${1:-}"
    local ready_timeout=90
    local -a dc=(docker compose -f compose.yml -f compose.prod.yml)

    if [[ ! "$tag" =~ ^prod-[0-9]{4}-[0-9]{2}-[0-9]{2}(\.[0-9]+)?$ ]]; then
        echo "usage: $0 prod-YYYY-MM-DD[.N]" >&2
        exit 2
    fi

    local root
    root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
    cd "$root"
    say "deploying $tag in $root"

    [[ -f .env ]] || fail ".env is missing in $root (place it at data/.env by hand, chmod 600; see docs/hosting.md)"
    # Code is never edited on the server. Untracked files (DEPLOYED) don't count.
    if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
        git status --short --untracked-files=no >&2
        fail "the working tree has local changes; refusing to deploy over them"
    fi

    # 1. Backup first, before anything changes.
    if [[ -f data/registry.db ]]; then
        say "predeploy backup"
        scripts/backup.sh predeploy || fail "predeploy backup failed; nothing was changed"
    else
        say "no data/registry.db yet (first deploy?): skipping the predeploy backup"
    fi

    # 2. Fetch and check the tag before touching the working tree.
    git fetch --tags --force origin
    local commit
    commit="$(git rev-parse -q --verify "refs/tags/$tag^{commit}")" || fail "tag $tag not found on origin"
    git cat-file -e "$commit:compose.prod.yml" 2>/dev/null \
        || fail "$tag has no compose.prod.yml; it would start Phoenix on a public port. Tag a commit that has it."

    local previous="(none)"
    if [[ -f DEPLOYED ]]; then
        previous="$(sed -n 's/^tag=//p' DEPLOYED | head -n 1)"
    fi
    say "previous tag: ${previous:-(unknown)}   (to roll back: $0 ${previous:-<previous-tag>})"

    # 3. Check out the tag.
    git -c advice.detachedHead=false checkout --detach "$commit"
    {
        echo "tag=$tag"
        echo "commit=$commit"
        echo "deployed_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
        echo "previous=${previous:-}"
    } > DEPLOYED
    say "checked out $tag ($commit)"

    # 3b. Scheduled jobs that ship with the code. Rewritten on every deploy; the -x guard keeps an
    # older tag without the script (a rollback) from failing every 5 minutes.
    printf '%s\n' "*/5 * * * * root [ -x $root/scripts/watchdog.sh ] && $root/scripts/watchdog.sh >> /var/log/cartmates-watchdog.log 2>&1" \
        > /etc/cron.d/cartmates-watchdog
    chmod 644 /etc/cron.d/cartmates-watchdog

    # 4. Build and start.
    "${dc[@]}" up -d --build --remove-orphans

    # 5. Wait for the ready line from the current run of the container.
    local cid started restarting status restarts ready=0 deadline
    cid="$("${dc[@]}" ps -q cartmates)"
    [[ -n "$cid" ]] || fail "no cartmates container after compose up"
    deadline=$((SECONDS + ready_timeout))
    while ((SECONDS < deadline)); do
        read -r status restarting started restarts < <(docker inspect \
            -f '{{.State.Status}} {{.State.Restarting}} {{.State.StartedAt}} {{.RestartCount}}' "$cid") || true
        # grep without -q: -q stops reading early and, under pipefail, fails the pipe.
        if [[ "$status" == "running" ]] \
            && docker logs --since "$started" "$cid" 2>&1 | grep -F "cartmates ready" >/dev/null; then
            ready=1
            break
        fi
        sleep 3
    done

    local ok=1
    if ((ready)); then
        # Still up a few seconds later, and not restarting?
        sleep 5
        local status2 restarting2 restarts2
        read -r status2 restarting2 _ restarts2 < <(docker inspect \
            -f '{{.State.Status}} {{.State.Restarting}} {{.State.StartedAt}} {{.RestartCount}}' "$cid") || true
        if [[ "$status2" != "running" || "$restarting2" == "true" || "$restarts2" != "$restarts" ]]; then
            say "ERROR: the bot was ready but then stopped or restarted (status=$status2, restarts=$restarts2)"
            ok=0
        fi
    else
        say "ERROR: no 'cartmates ready' within ${ready_timeout}s (status=${status:-?}, restarting=${restarting:-?}, restarts=${restarts:-?})"
        ok=0
    fi

    echo "----- last 40 log lines (cartmates) -----"
    "${dc[@]}" logs --no-color --tail 40 cartmates || true
    echo "-----------------------------------------"

    # 6. Keep the 20 GB disk from filling with old builds.
    docker image prune -f >/dev/null || say "warning: docker image prune failed"

    if ((ok)); then
        say "OK: $tag is live"
    else
        fail "$tag did not come up. Roll back with: $0 ${previous:-<previous-tag>}"
    fi
}

say() { printf '%s deploy: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }
fail() { say "ERROR: $*" >&2; exit 1; }

main "$@"; exit
