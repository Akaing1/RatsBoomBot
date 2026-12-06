"""Check production migration history against the pre-deployment checkout."""

import json
import sqlite3
import sys
from pathlib import Path


def history(database):
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        return dict(connection.execute("SELECT version, name FROM schema_migrations ORDER BY version"))


def snapshot(database):
    # Import the registry from the installed checkout before git pull changes it.
    sys.path.insert(0, str(Path.cwd()))
    from storage.migrations import MIGRATIONS

    registered = {migration.version: migration.name for migration in MIGRATIONS}
    return {"registered": registered, "previously_applied": history(database)}


def check(database, manifest):
    applied = history(database)
    previous = {int(k): v for k, v in manifest["previously_applied"].items()}
    registered = {int(k): v for k, v in manifest["registered"].items()}
    for version, name in previous.items():
        if applied.get(version) != name:
            raise ValueError(f"Previously applied migration {version} changed or disappeared.")
    for expected, (version, name) in enumerate(applied.items(), 1):
        if version != expected or (version not in previous and registered.get(version) != name):
            raise ValueError(f"Rollback target cannot verify applied migration {version} ({name}).")


if __name__ == "__main__":
    action, filename, manifest_path = sys.argv[1:]
    database = Path(filename)
    manifest = Path(manifest_path)
    if action == "snapshot":
        manifest.write_text(json.dumps(snapshot(database)))
    elif action == "check":
        check(database, json.loads(manifest.read_text()))
    else:
        raise SystemExit("Expected snapshot or check")
