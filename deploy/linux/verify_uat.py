"""Read-only UAT startup gate. Emit counts and identifiers only, never journal text."""
from contextlib import closing
import http.client
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

ROOT = Path("/opt/ratsboombot-uat")
UNIT = "ratsboombot-uat.service"
ERROR = re.compile("error|exception|critical|fatal|traceback|failed", re.I)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def run(*args):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=12, text=True).strip()


def state(sha, version, since):
    fields = run("systemctl", "show", UNIT,
                 "--property=ActiveState,InvocationID,MainPID,ExecMainStartTimestamp,NRestarts")
    props = dict(line.split("=", 1) for line in fields.splitlines())
    token, pid = props["InvocationID"], int(props["MainPID"])
    require(props["ActiveState"] == "active" and props["NRestarts"] == "0"
            and re.fullmatch("[a-f0-9]{32}", token), "unstable service")
    require(pid > 0 and Path("/proc", str(pid), "cwd").resolve(strict=True) == ROOT, "wrong process")
    command = Path("/proc", str(pid), "cmdline").read_bytes().split(b"\0")
    require(command == [bytes(ROOT / ".venv/bin/python"), bytes(ROOT / "main.py"), b""], "wrong command")
    require(run("git", "-C", str(ROOT), "rev-parse", "HEAD") == sha, "checkout mismatch")
    stamp = ROOT / ".data/deployment.txt"
    require(stamp.read_text().strip().endswith(f"-v{version}-uat-{sha[:8]}"), "stamp mismatch")
    started = int(run("date", "-d", props["ExecMainStartTimestamp"], "+%s"))
    require(started >= max(since, int(stamp.stat().st_mtime)), "stale process")
    return token, pid


def get(path):
    conn = http.client.HTTPConnection("127.0.0.1", 4346, timeout=5)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        require(response.status == 200, "smoke HTTP failure")
        return response.read(65536)
    finally:
        conn.close()


def signed_out_viewer_smoke():
    """Check the local entry point without following sign-in or using an account."""
    conn = http.client.HTTPConnection("127.0.0.1", 4346, timeout=5)
    try:
        conn.request("GET", "/me")
        response = conn.getresponse()
        require(response.status == 303 and response.getheader("Location") == "/me/connect"
                and "no-store" in response.getheader("Cache-Control", "").lower().split(", "),
                "viewer sign-in gate mismatch")
    finally:
        conn.close()


def analytics_smoke():
    """No cookies, authorization headers, redirects or response data."""
    for path, expected in (("/me/analytics", 401), ("/channel/analytics", 401),
                           ("/me/analytics/community", 404)):
        conn = http.client.HTTPConnection("127.0.0.1", 4346, timeout=5)
        try:
            conn.request("GET", path)
            require(conn.getresponse().status == expected, "analytics access mismatch")
        finally:
            conn.close()


def database_ready():
    from storage.migrations import MIGRATIONS

    uri = (ROOT / ".data/tokens.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        rows = db.execute("SELECT version, name FROM schema_migrations ORDER BY version LIMIT ?",
                          (len(MIGRATIONS) + 1,)).fetchall()
        require(len(rows) == len(MIGRATIONS), "incomplete or unexpected migrations")
        for migration, row in zip(MIGRATIONS, rows):
            # Migration 66 repairs this historical collision without rewriting row 64.
            if row == (64, "incoming_raid_recency") and migration.version == 64 and migration.name == "honey_hen":
                continue
            require(row == (migration.version, migration.name), "migration mismatch")
        # Compile a real application query without retrieving any channel data.
        db.execute("SELECT broadcaster_id, last_revision FROM custom_command_revisions LIMIT 0")
        db.execute("SELECT broadcaster_id, stream_id, guild_id, channel_id, message_id FROM discord_stream_posts LIMIT 0")
        require(not db.execute(
            "SELECT 1 FROM youtube_chat_connections WHERE google_subject_key IS NOT NULL "
            "OR google_client_id IS NOT NULL LIMIT 1").fetchone(), "unexpected identity binding")
        for index in ("recap_channel_chat", "owner_streams", "owner_categories", "owner_commands"):
            require(db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
                               (index,)).fetchone(), "analytics index missing")
    return len(rows)


def websub_smoke():
    """Exercise the deployed parser with synthetic bytes only."""
    from datetime import UTC, datetime, timedelta
    import hmac
    from runpy import run_path
    from types import SimpleNamespace

    # Avoid initializing unrelated channel services or loading OAuth configuration.
    feed = SimpleNamespace(**run_path(str(ROOT / "bot/services/channels/youtube_websub.py")))

    now = datetime.now(UTC)
    channel = "UC" + "a" * 22
    link = feed.Subscription("smoke", channel, b"x" * 32, now, now + timedelta(minutes=1))
    body = f"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
        <link rel="self" href="{feed.topic(channel)}"/>
        <entry><id>yt:video:00000000001</id><yt:videoId>00000000001</yt:videoId>
        <yt:channelId>{channel}</yt:channelId></entry></feed>""".encode()
    signature = "sha256=" + hmac.digest(link.secret, body, "sha256").hex()
    require(feed.notification_ids(link, now, body, signature) == ("00000000001",), "upload parser failed")
    try:
        feed.notification_ids(link, now, body + b" ", signature)
    except ValueError:
        return
    raise ValueError("modified upload accepted")


def youtube_scope_smoke():
    """Build a URL locally using fixture settings. Never navigate or read .env."""
    subprocess.run([sys.executable, "-I", "-B", "-c", """
import sys
from urllib.parse import parse_qs, urlsplit
sys.path.insert(0, sys.argv[1])
from web.shared.youtube_oauth import build_youtube_oauth_url, settings
query = parse_qs(urlsplit(build_youtube_oauth_url("fixture")).query)
if (settings.YOUTUBE_OPENID_ENABLED is not False or "nonce" in query
        or query.get("scope") != ["https://www.googleapis.com/auth/youtube.force-ssl"]):
    sys.exit(1)
""", str(ROOT)], env={"PYTHON_DOTENV_DISABLED": "1", "SESSION_SECRET": "fixture",
                      "YOUTUBE_OPENID_ENABLED": "true"}, timeout=10, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def discord_smoke():
    """Reject leftover integration entry points on the deployed checkout."""
    for path in ("bot/services/stream/discord.py", "bot/services/stream/discord_settings.py",
                 "web/channel/routers/discord.py", "web/discord_interactions.py",
                 "web/viewer/discord.py", "web/youtube_uploads.py"):
        require(not (ROOT / path).exists(), "unexpected Discord integration")


def verify(sha, version, since):
    require(re.fullmatch("[a-f0-9]{40}", sha), "invalid candidate")
    token, pid = state(sha, version, since)
    time.sleep(15)
    health = json.loads(get("/health"))
    require(health.get("environment") == "uat" and health.get("status") == "healthy"
            and health.get("version") == version, "health mismatch")
    require(b'action="/admin/login"' in get("/admin/login"), "login form missing")
    signed_out_viewer_smoke()
    analytics_smoke()
    migrations = database_ready()
    websub_smoke()
    discord_smoke()
    youtube_scope_smoke()
    until = int(time.time())
    require(15 <= until - since <= 180, "invalid startup window")
    rows = run("journalctl", "--no-pager", "-u", UNIT, "_SYSTEMD_INVOCATION_ID=" + token,
               f"--since=@{since}", f"--until=@{until}", "-n", "2001", "-o", "json",
               "--output-fields=MESSAGE,PRIORITY").splitlines()
    require(0 < len(rows) <= 2000, "journal missing or truncated")
    errors = ready = 0
    for line in rows:
        row = json.loads(line)
        message = row["MESSAGE"]
        errors += int(int(row["PRIORITY"]) <= 3 or bool(ERROR.search(message)))
        ready += int("Application startup complete" in message)
    require(state(sha, version, since) == (token, pid), "service changed during check")
    print(json.dumps(dict(sha=sha, invocation=token, pid=pid, since_epoch=since, until_epoch=until,
                          records=len(rows), startup=ready, errors=errors, health=True, login=True, websub=True, openid_disabled=True, analytics_private=True, viewer_signed_out=True,
                          discord_stream_routes=0, migrations=migrations)))
    require(ready == 1 and errors == 0, "startup marker or error count failed")


if __name__ == "__main__":
    try:
        sys.path.insert(0, str(ROOT))  # Import only the deployed checkout’s migration registry.
        verify(sys.argv[1], sys.argv[2], int(sys.argv[3]))
    except Exception as exc:
        # Exceptions from decoding, HTTP or subprocesses can contain sensitive data.
        sys.exit(f"[UAT Deploy] Incomplete or flagged startup evidence ({type(exc).__name__}). Hold merge.")
