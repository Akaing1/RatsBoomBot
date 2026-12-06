#!/usr/bin/env bash

set -euo pipefail

APP_DIR="/opt/ratsboombot"
VENV_DIR="$APP_DIR/.venv"
SERVICE_NAME="ratsboombot"
DEPLOY_BRANCH="master"
HEALTH_URL="http://127.0.0.1:4345/health"

BACKUP_DIR="$APP_DIR/deploy/linux/backup"
DATABASE_PATH="$APP_DIR/.data/tokens.db"
DEPLOYMENT_STAMP_PATH="$APP_DIR/.data/deployment.txt"
TIMESTAMP="$(date '+%Y%m%d-%H%M%S')"

MAX_BACKUPS=3

wait_for_health() {
    local deadline=$((SECONDS + 180))
    local remaining
    while (( SECONDS < deadline )); do
        remaining=$((deadline - SECONDS))
        if (( remaining > 5 )); then remaining=5; fi
        if (( remaining > 0 )) && curl --fail --silent --max-time "$remaining" "$HEALTH_URL" > /dev/null; then
            return 0
        fi
        remaining=$((deadline - SECONDS))
        if (( remaining > 2 )); then remaining=2; fi
        if (( remaining > 0 )); then sleep "$remaining"; fi
    done
    return 1
}

echo "[Deploy] Starting RatsBoomBot deployment."

cd "$APP_DIR"

PREVIOUS_COMMIT="$(git rev-parse HEAD)"
PREVIOUS_DEPLOYMENT_STAMP=""

if [ -f "$DEPLOYMENT_STAMP_PATH" ]; then
    PREVIOUS_DEPLOYMENT_STAMP="$(<"$DEPLOYMENT_STAMP_PATH")"
fi

echo "[Deploy] Current commit: $PREVIOUS_COMMIT"

echo "[Deploy] Creating pre-deployment database backup."

mkdir -p "$BACKUP_DIR"

if [ -f "$DATABASE_PATH" ]; then
    sqlite3 "$DATABASE_PATH" ".backup '$BACKUP_DIR/tokens-$TIMESTAMP.db'"
    echo "[Deploy] Database backup created: tokens-$TIMESTAMP.db"

    echo "[Deploy] Pruning old database backups."

    find "$BACKUP_DIR" \
        -maxdepth 1 \
        -type f \
        -name 'tokens-*.db' \
        -printf '%T@ %p\n' \
        | sort -nr \
        | tail -n +$((MAX_BACKUPS + 1)) \
        | cut -d' ' -f2- \
        | xargs -r rm -f
else
    echo "[Deploy] WARNING: Database not found; skipping backup."
fi

echo "[Deploy] Fetching latest code."
git fetch origin "$DEPLOY_BRANCH"

CURRENT_BRANCH="$(git branch --show-current)"

if [ "$CURRENT_BRANCH" != "$DEPLOY_BRANCH" ]; then
    echo "[Deploy] Switching from $CURRENT_BRANCH to $DEPLOY_BRANCH."
    git checkout "$DEPLOY_BRANCH"
fi

echo "[Deploy] Updating $DEPLOY_BRANCH."
git pull --ff-only origin "$DEPLOY_BRANCH"

NEW_COMMIT="$(git rev-parse HEAD)"

echo "[Deploy] New commit: $NEW_COMMIT"

echo "[Deploy] Installing dependencies."
"$VENV_DIR/bin/python" -m pip install -r requirements.txt

echo "[Deploy] Running compile checks."
"$VENV_DIR/bin/python" -m compileall app bot config storage web rpg_minigame pets loyalty viewer_queue main.py

APP_VERSION="$("$VENV_DIR/bin/python" -c 'from config.version import APP_VERSION; print(APP_VERSION)')"
DEPLOYMENT_STAMP="$(date '+%m.%d.%Y')-v$APP_VERSION"

mkdir -p "$(dirname "$DEPLOYMENT_STAMP_PATH")"
printf '%s\n' "$DEPLOYMENT_STAMP" > "$DEPLOYMENT_STAMP_PATH"

echo "[Deploy] Application version: v$APP_VERSION"
echo "[Deploy] Deployment stamp: $DEPLOYMENT_STAMP"

echo "[Deploy] Restarting systemd service."
sudo systemctl restart "$SERVICE_NAME"

echo "[Deploy] Waiting up to 180 seconds for production health."
if wait_for_health; then
    echo "[Deploy] RatsBoomBot deployment completed successfully."
    exit 0
fi

echo "[Deploy] ERROR: RatsBoomBot did not become healthy."
echo "[Deploy] Rolling back to commit $PREVIOUS_COMMIT."

git reset --hard "$PREVIOUS_COMMIT"

if [ -n "$PREVIOUS_DEPLOYMENT_STAMP" ]; then
    printf '%s\n' "$PREVIOUS_DEPLOYMENT_STAMP" > "$DEPLOYMENT_STAMP_PATH"
else
    rm -f "$DEPLOYMENT_STAMP_PATH"
fi

echo "[Deploy] Restoring dependencies for previous commit."
"$VENV_DIR/bin/python" -m pip install -r requirements.txt

echo "[Deploy] Restarting rolled-back service."
sudo systemctl restart "$SERVICE_NAME"

echo "[Deploy] Waiting up to 180 seconds for rollback health."
if wait_for_health; then
    echo "[Deploy] Previous version restored: $PREVIOUS_COMMIT"
    exit 1
fi

echo "[Deploy] CRITICAL: Rollback failed."
echo "[Deploy] Manual intervention is required."

exit 2
