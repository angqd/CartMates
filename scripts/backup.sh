#!/usr/bin/env bash
# Consistent SQLite backups of the bot's data, safe while the bot is running.
#
#   scripts/backup.sh [label]      label defaults to "nightly"; deploy.sh uses "predeploy"
#
# Copies data/registry.db and every data/households/*.db with SQLite's online backup
# (".backup"), which is safe next to the live bot in WAL mode. Each copy must pass
# PRAGMA integrity_check. The set lands in data/backups/<label>-<UTC time>/ and only
# the newest 7 sets per label are kept. Other folders in data/backups (v1-*, pre-m9-*)
# and data/backups/.env.pre-m8 are never touched.
# Exits non-zero on any failure; a failed set is removed, never left half-written.
#
# Nightly cron on the server (as root, `crontab -e`):
#   15 3 * * * /opt/cartmates/scripts/backup.sh nightly >> /var/log/cartmates-backup.log 2>&1
set -euo pipefail
umask 077

KEEP=7
label="${1:-nightly}"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
data="${CARTMATES_DATA:-$root/data}"   # override only for testing
backups="$data/backups"

log() { printf '%s backup[%s]: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$label" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }

# Lowercase word only. "v1" is reserved: pruning "v1-*" would delete the v1 backup.
[[ "$label" =~ ^[a-z][a-z0-9]*$ ]] || die "bad label '$label' (use lowercase letters and digits)"
[[ "$label" != "v1" ]] || die "label 'v1' is reserved"
command -v sqlite3 >/dev/null || die "sqlite3 is not installed"
[[ -f "$data/registry.db" ]] || die "no $data/registry.db"

mkdir -p "$backups"
chmod 700 "$backups"

# One backup at a time (nightly and predeploy could meet). flock is on the server, not on macOS.
if command -v flock >/dev/null; then
    exec 9>"$backups/.lock"
    flock -w 300 9 || die "another backup is still running"
fi

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
final="$backups/$label-$stamp"
work="$backups/.$label-$stamp.partial"
[[ ! -e "$final" ]] || die "$final already exists"
trap 'rm -rf "$work"' EXIT
mkdir -m 700 "$work"

copy() {  # copy <src.db> <dst.db>
    local src="$1" dst="$2" check
    sqlite3 "$src" ".timeout 10000" ".backup '$dst'" || die "backup of $src failed"
    check="$(sqlite3 "$dst" "PRAGMA integrity_check;")" || die "integrity_check could not open $dst"
    [[ "$check" == "ok" ]] || die "integrity_check failed for copy of $src: $check"
    chmod 600 "$dst"
}

copy "$data/registry.db" "$work/registry.db"
count=1
if [[ -d "$data/households" ]]; then
    mkdir -m 700 "$work/households"
    shopt -s nullglob
    for f in "$data/households"/*.db; do
        copy "$f" "$work/households/$(basename "$f")"
        count=$((count + 1))
    done
    shopt -u nullglob
fi
# Opening a copy for the check can leave empty -wal/-shm files behind; they aren't needed.
find "$work" \( -name '*-wal' -o -name '*-shm' \) -delete

mv "$work" "$final"
trap - EXIT
log "ok: $count file(s) in $final"

# Keep the newest $KEEP sets for this label. The name pattern only matches sets this
# script made (label-YYYYMMDDTHHMMSSZ), so other folders are never candidates.
sets=()
shopt -s nullglob
for d in "$backups/$label-"*; do   # glob order is sorted, and the UTC stamps sort by time
    if [[ -d "$d" && "${d##*/}" =~ ^$label-[0-9]{8}T[0-9]{6}Z$ ]]; then sets+=("$d"); fi
done
shopt -u nullglob
for ((i = 0; i < ${#sets[@]} - KEEP; i++)); do
    rm -rf -- "${sets[i]}" || die "could not delete old set ${sets[i]}"
    log "pruned ${sets[i]}"
done
