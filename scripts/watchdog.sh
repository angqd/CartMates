#!/usr/bin/env bash
# Is the bot up? Run by root cron every 5 minutes on the server (deploy.sh installs the cron file):
#
#   */5 * * * * root /opt/cartmates/scripts/watchdog.sh >> /var/log/cartmates-watchdog.log 2>&1
#
# Each run:
#   - appends one line to data/metrics/uptime.log: "<UTC time> up|down [reason]" (on the data volume,
#     so it survives a rebuild; scripts/stats can turn it into an uptime %);
#   - sends a Telegram message to ALERT_CHAT_ID (from data/.env) when the bot goes down (2 failed checks
#     in a row, so a deploy's restart doesn't alert), comes back, restarted on its own since the last
#     check (a crash), or a disk is over 85% full.
# Without ALERT_CHAT_ID it still records uptime and logs what it would have sent.
#
# The server itself being down (no cron at all) is covered by the CloudWatch alarm in infra/cartmates.yaml.
# Not covered: the process running but stuck. Never prints the bot token (it reaches curl on stdin).
set -euo pipefail

ROOT=${CARTMATES_ROOT:-/opt/cartmates}
CONTAINER=${WATCHDOG_CONTAINER:-cartmates-cartmates-1}
STATE_DIR=${WATCHDOG_STATE_DIR:-/var/lib/cartmates-watchdog}
UPTIME_LOG=${WATCHDOG_UPTIME_LOG:-$ROOT/data/metrics/uptime.log}
ENV_FILE=${WATCHDOG_ENV_FILE:-$ROOT/data/.env}
DOWN_AFTER=2      # failed checks in a row before alerting
DISK_PCT=85       # alert when / or the data volume is at least this full

main() {
    local now
    now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    mkdir -p -m 700 "$STATE_DIR"
    mkdir -p -m 700 "$(dirname "$UPTIME_LOG")"

    # Previous run (a file only this script writes; plain k=v lines).
    local fails=0 alerted=0 down_since="" last_id="" last_restarts=0 disk_alerted=0
    # shellcheck disable=SC1091
    [[ -f "$STATE_DIR/state" ]] && source "$STATE_DIR/state"

    # This run.
    # docker inspect prints an empty line for a missing container, so check for an empty status too.
    local status="" restarts=0 id="" reason=""
    read -r status restarts id < <(docker inspect -f '{{.State.Status}} {{.RestartCount}} {{.Id}}' \
        "$CONTAINER" 2>/dev/null) || true
    if [[ -z "$status" ]]; then
        reason="container not found (or Docker not responding)"
        restarts=0 id=""
    elif [[ "$status" != running ]]; then
        reason="container is $status"
    fi

    if [[ -z "$reason" ]]; then
        echo "$now up" >> "$UPTIME_LOG"
        if ((alerted)); then
            send "🟢 CartMates is back up (down since ${down_since:-?})." && alerted=0
        fi
        # Same container, more restarts: Docker restarted it after a crash.
        if [[ "$id" == "$last_id" ]] && ((restarts > last_restarts)); then
            send "⚠️ CartMates restarted on its own $((restarts - last_restarts)) time(s) in the last 5 min (crash?). Check: docker compose logs cartmates" || true
        fi
        fails=0
        ((alerted)) || down_since=""
    else
        echo "$now down $reason" >> "$UPTIME_LOG"
        fails=$((fails + 1))
        down_since=${down_since:-$now}
        if ((fails >= DOWN_AFTER && !alerted)); then
            send "🔴 CartMates is DOWN on AWS since $down_since: $reason. Check: docker compose ps / logs (docs/hosting.md)" \
                && alerted=1
        fi
    fi

    # Disks.
    local full="" pct mnt
    while read -r pct mnt; do
        pct=${pct%\%}
        if ((pct >= DISK_PCT)); then full+="$mnt ${pct}% "; fi
    done < <(df --output=pcent,target / "$ROOT/data" 2>/dev/null | tail -n +2 | sort -u)
    if [[ -n "$full" && "$disk_alerted" == 0 ]]; then
        send "💾 CartMates server disk nearly full: ${full}" && disk_alerted=1
    elif [[ -z "$full" ]]; then
        disk_alerted=0
    fi

    # Save state atomically.
    {
        echo "fails=$fails"
        echo "alerted=$alerted"
        echo "down_since=$down_since"
        echo "last_id=$id"
        echo "last_restarts=${restarts:-0}"
        echo "disk_alerted=$disk_alerted"
    } > "$STATE_DIR/state.tmp"
    mv "$STATE_DIR/state.tmp" "$STATE_DIR/state"
}

env_get() {  # value of KEY in the .env, quotes stripped; empty if missing
    [[ -r "$ENV_FILE" ]] || return 0
    sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | sed -e 's/^["'\'']//' -e 's/["'\'']$//' -e 's/\r$//'
}

send() {  # send "text" to ALERT_CHAT_ID; returns non-zero if it wasn't delivered
    local text="$1" token chat code
    token=$(env_get TELEGRAM_BOT_TOKEN)
    chat=$(env_get ALERT_CHAT_ID)
    if [[ -z "$token" || -z "$chat" ]]; then
        log "no ALERT_CHAT_ID or TELEGRAM_BOT_TOKEN; would have sent: $text"
        return 1
    fi
    # The URL (with the token) goes in on stdin as curl config, so it never shows in ps or in errors.
    code=$(printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$token" \
        | curl -sS -m 15 -o /dev/null -w '%{http_code}' -K - \
            --data-urlencode "chat_id=$chat" --data-urlencode "text=$text" 2>/dev/null) || true
    if [[ "$code" != 200 ]]; then
        log "alert not delivered (HTTP ${code:-none}); will retry next run: $text"
        return 1
    fi
    log "sent: $text"
}

log() { printf '%s watchdog: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

main "$@"
