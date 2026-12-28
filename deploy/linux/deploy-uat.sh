#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

APP_DIR="/opt/ratsboombot-uat"
VENV_DIR="$APP_DIR/.venv"
SERVICE_NAME="ratsboombot-uat"
DEPLOY_REF="${1:-uat}"
HEALTH_URL="http://127.0.0.1:4346/health"
HEALTH_TIMEOUT=60

BACKUP_DIR="$APP_DIR/.data/backups"
DATABASE_PATH="$APP_DIR/.data/tokens.db"
DEPLOYMENT_STAMP_PATH="$APP_DIR/.data/deployment.txt"
TIMESTAMP="$(date '+%Y%m%d-%H%M%S')"
MAX_BACKUPS=3

echo "[UAT Deploy] Starting isolated RatsBoomBot UAT deployment for $DEPLOY_REF."

if [ ! -d "$APP_DIR/.git" ]; then
    echo "[UAT Deploy] ERROR: $APP_DIR is not initialized. Complete deploy/linux/UAT.md first."
    exit 1
fi

if [ ! -f "$APP_DIR/.env" ]; then
    echo "[UAT Deploy] ERROR: $APP_DIR/.env is missing."
    exit 1
fi

if [ "$DEPLOY_REF" != "uat" ] && [[ ! "$DEPLOY_REF" =~ ^[0-9a-f]{40}$ ]]; then
    echo "[UAT Deploy] ERROR: deployment ref must be uat or a full commit SHA."
    exit 1
fi

# Serialize Actions and direct invocations before touching Git or backing up data.
exec 9>"$APP_DIR/.git/uat-deployment.lock"
if ! flock -w 60 9; then
    echo "[UAT Deploy] ERROR: another UAT deployment holds the deployment lock."
    exit 1
fi

wait_for_checkout_locks() {
    local deadline=$((SECONDS + 180))
    while ! python3 "$SCRIPT_DIR/recover_git_locks.py" "$APP_DIR/.git"; do
        if (( SECONDS >= deadline )); then
            echo "[UAT Deploy] ERROR: Git checkout locks did not become safe within 180 seconds."
            return 1
        fi
        echo "[UAT Deploy] Waiting for checkout locks to become safe; retrying in 10 seconds."
        sleep 10
    done
}

checkout_commit() {
    local commit="$1"
    local attempt
    for attempt in {1..3}; do
        wait_for_checkout_locks || return 1
        # A failed checkout can update files before failing to update HEAD.
        # Preserve both staged and unstaged edits before every attempt.
        if ! git diff --quiet -- || ! git diff --cached --quiet --; then
            git -c user.name="RatsBoomBot UAT deployment" -c user.email="uat-deploy@localhost" \
                stash push -m "uat-pre-deploy-$TIMESTAMP-attempt-$attempt" || return 1
            echo "[UAT Deploy] Preserved tracked checkout changes in git stash."
        fi
        if git -c core.filesRefLockTimeout=10000 checkout --detach "$commit"; then
            if [[ "$(git rev-parse HEAD)" == "$commit" ]]; then
                return 0
            fi
            echo "[UAT Deploy] ERROR: checkout did not select the validated commit."
            return 1
        fi
        # Retry only a checkout lock failure; surface other Git errors immediately.
        if [[ ! -e "$APP_DIR/.git/HEAD.lock" && ! -e "$APP_DIR/.git/index.lock" ]]; then
            return 1
        fi
        echo "[UAT Deploy] Checkout attempt $attempt/3 encountered a Git lock."
    done
    echo "[UAT Deploy] ERROR: checkout exhausted its retry limit."
    return 1
}

wait_for_health() {
    local deadline=$((SECONDS + HEALTH_TIMEOUT))
    local remaining response
    while (( SECONDS < deadline )); do
        remaining=$((deadline - SECONDS))
        if (( remaining > 5 )); then remaining=5; fi
        if response="$(curl --fail --silent --max-time "$remaining" "$HEALTH_URL")" && grep -q '"environment":"uat"' <<< "$response"; then
            return 0
        fi

        remaining=$((deadline - SECONDS))
        if (( remaining > 2 )); then remaining=2; fi
        if (( remaining > 0 )); then sleep "$remaining"; fi
    done
    return 1
}

wait_for_checkout_locks

cd "$APP_DIR"

PREVIOUS_COMMIT="$(git rev-parse HEAD)"
PREVIOUS_DEPLOYMENT_STAMP=""

if [ -f "$DEPLOYMENT_STAMP_PATH" ]; then
    PREVIOUS_DEPLOYMENT_STAMP="$(<"$DEPLOYMENT_STAMP_PATH")"
fi

mkdir -p "$BACKUP_DIR"

if [ -f "$DATABASE_PATH" ]; then
    sqlite3 "$DATABASE_PATH" ".backup '$BACKUP_DIR/tokens-$TIMESTAMP.db'"
    find "$BACKUP_DIR" -maxdepth 1 -type f -name 'tokens-*.db' -printf '%T@ %p\n' | sort -nr | tail -n +$((MAX_BACKUPS + 1)) | cut -d' ' -f2- | xargs -r rm -f
    echo "[UAT Deploy] Database backup created."
fi

git fetch --no-tags origin "$DEPLOY_REF"
NEW_COMMIT="$(git rev-parse FETCH_HEAD)"
if [[ "$DEPLOY_REF" != uat && "$NEW_COMMIT" != "$DEPLOY_REF" ]]; then
    echo "[UAT Deploy] ERROR: fetched revision differs from candidate."
    exit 1
fi
checkout_commit "$NEW_COMMIT"

"$VENV_DIR/bin/python" -m pip install -r requirements.txt
"$VENV_DIR/bin/python" -m compileall app bot config storage web rpg_minigame pets loyalty viewer_queue main.py

APP_VERSION="$("$VENV_DIR/bin/python" -c 'from config.version import APP_VERSION; print(APP_VERSION)')"
SHORT_COMMIT="$(git rev-parse --short=8 HEAD)"
DEPLOYMENT_STAMP="$(date '+%m.%d.%Y')-v$APP_VERSION-uat-$SHORT_COMMIT"

mkdir -p "$(dirname "$DEPLOYMENT_STAMP_PATH")"
printf '%s\n' "$DEPLOYMENT_STAMP" > "$DEPLOYMENT_STAMP_PATH"

STARTED_AT="$(date +%s)"
echo "[UAT Deploy] Waiting up to $HEALTH_TIMEOUT seconds for startup health."
if sudo systemctl restart "$SERVICE_NAME" && wait_for_health; then
    # Keep the lock while observing startup. Evidence failures block promotion
    # without rolling back a healthy service for missing journal access.
    "$VENV_DIR/bin/python" -I "$SCRIPT_DIR/verify_uat.py" "$NEW_COMMIT" "$APP_VERSION" "$STARTED_AT"
    echo "[UAT Deploy] Health check passed at $NEW_COMMIT."
    exit 0
fi

systemctl show "$SERVICE_NAME" --property=ActiveState,SubState,Result,ExecMainStatus,NRestarts || true
JOURNAL_PATH="$BACKUP_DIR/failed-startup-$TIMESTAMP.log"
if (umask 077; journalctl -u "$SERVICE_NAME" --since "@$STARTED_AT" --no-pager -n 2000 > "$JOURNAL_PATH"); then
    echo "[UAT Deploy] Startup journal saved to $JOURNAL_PATH."
    # Report known startup errors without printing the service journal in Actions.
    grep -Eo 'Database migration [0-9]+ is (unknown to this application|named)|database is locked|attempt to write a readonly database|unable to open database file|Address already in use' "$JOURNAL_PATH" | sort -u || true
else
    echo "[UAT Deploy] Could not capture the startup journal."
fi

echo "[UAT Deploy] ERROR: UAT did not become healthy. Rolling back to $PREVIOUS_COMMIT."
checkout_commit "$PREVIOUS_COMMIT"

if [ -n "$PREVIOUS_DEPLOYMENT_STAMP" ]; then
    printf '%s\n' "$PREVIOUS_DEPLOYMENT_STAMP" > "$DEPLOYMENT_STAMP_PATH"
else
    rm -f "$DEPLOYMENT_STAMP_PATH"
fi

"$VENV_DIR/bin/python" -m pip install -r requirements.txt
if sudo systemctl restart "$SERVICE_NAME" && wait_for_health; then
    echo "[UAT Deploy] Rollback succeeded."
    exit 1
fi

echo "[UAT Deploy] CRITICAL: rollback failed; manual intervention is required."
exit 2
