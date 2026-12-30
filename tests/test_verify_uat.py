import importlib.util
from pathlib import Path
import sqlite3

import pytest

spec = importlib.util.spec_from_file_location("verify_uat", Path("deploy/linux/verify_uat.py"))
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
START = '{"MESSAGE":"Application startup complete","PRIORITY":"6"}'


def test_discord_smoke_without_credentials():
    import subprocess
    import sys

    subprocess.run([sys.executable, "-I", "-B", "-c", """
import importlib.util
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
spec = importlib.util.spec_from_file_location("gate", "deploy/linux/verify_uat.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
gate.ROOT = Path.cwd()
gate.discord_smoke()
assert "config.settings" not in sys.modules
"""], env={}, check=True, timeout=15)


@pytest.fixture
def startup(monkeypatch):
    monkeypatch.setattr(gate, "ROOT", Path.cwd())
    monkeypatch.setattr(gate, "analytics_smoke", lambda: None)
    monkeypatch.setattr(gate, "signed_out_viewer_smoke", lambda: None)
    monkeypatch.setattr(gate, "database_ready", lambda: 101)
    monkeypatch.setattr(gate.time, "sleep", lambda _: None)
    monkeypatch.setattr(gate.time, "time", lambda: 130)
    monkeypatch.setattr(gate, "state", lambda *_: ("a" * 32, 10))
    monkeypatch.setattr(gate, "get", lambda path: (
        b'{"status":"healthy","environment":"uat","version":"1"}'
        if path == "/health" else b'action="/admin/login"'))

    def check(rows=START):
        def journal(*args):
            assert "_SYSTEMD_INVOCATION_ID=" + "a" * 32 in args
            assert "--since=@100" in args and "--until=@130" in args
            return rows
        monkeypatch.setattr(gate, "run", journal)
        gate.verify("b" * 40, "1", 100)
    return check


def test_summary_only(startup, capsys):
    startup()
    output = capsys.readouterr().out
    assert '"discord_stream_routes": 0' in output
    assert '"websub": true' in output
    assert '"openid_disabled": true' in output
    assert '"startup": 1' in output and '"errors": 0' in output and "Application" not in output


@pytest.mark.parametrize("rows", ["", "malformed", (START + "\n") * 2001, START + "\n" + START,
                                  START.replace("startup", "shutdown"),
                                  START + '\n{"MESSAGE":"ERROR secret","PRIORITY":"6"}',
                                  START + '\n{"MESSAGE":"secret","PRIORITY":"3"}'])
def test_incomplete_or_flagged(startup, rows, capsys):
    with pytest.raises(ValueError):
        startup(rows)
    assert "secret" not in capsys.readouterr().out


def test_restarted(startup, monkeypatch):
    states = iter([("a" * 32, 10), ("b" * 32, 11)])
    monkeypatch.setattr(gate, "state", lambda *_: next(states))
    with pytest.raises(ValueError, match="service changed"):
        startup()


def test_wrong_health(startup, monkeypatch):
    monkeypatch.setattr(gate, "get", lambda _: b'{"status":"healthy","environment":"production","version":"1"}')
    with pytest.raises(ValueError, match="health mismatch"):
        startup()


@pytest.mark.parametrize("case", ["ok", "legacy", "missing", "wrong", "extra", "absent_table", "unexpected_binding"])
def test_database_readiness(tmp_path, monkeypatch, case):
    from storage.migrations import MIGRATIONS

    monkeypatch.setattr(gate, "ROOT", tmp_path)
    (tmp_path / ".data").mkdir()
    path = tmp_path / ".data/tokens.db"
    with pytest.raises(sqlite3.OperationalError):
        gate.database_ready()
    assert not path.exists()
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, name TEXT)")
    db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", [(m.version, m.name) for m in MIGRATIONS])
    db.execute("CREATE TABLE youtube_chat_connections(google_subject_key, google_client_id)")
    if case == "unexpected_binding":
        db.execute("INSERT INTO youtube_chat_connections VALUES (NULL, 'fixture')")
    for index in ("recap_channel_chat", "owner_streams", "owner_categories", "owner_commands"):
        db.execute(f"CREATE INDEX {index} ON youtube_chat_connections(google_client_id)")
    db.execute("CREATE TABLE discord_stream_posts(broadcaster_id, stream_id, guild_id, channel_id, message_id)")
    if case != "absent_table":
        db.execute("CREATE TABLE custom_command_revisions(broadcaster_id TEXT, last_revision INTEGER)")
    if case == "legacy":
        db.execute("UPDATE schema_migrations SET name='incoming_raid_recency' WHERE version=64")
    if case == "wrong":
        db.execute("UPDATE schema_migrations SET name='wrong' WHERE version=64")
    if case == "missing":
        db.execute("DELETE FROM schema_migrations WHERE version=98")
    if case == "extra":
        db.execute("INSERT INTO schema_migrations VALUES (9999, 'future')")
    db.commit()
    db.close()
    before = path.read_bytes()
    if case in ("ok", "legacy"):
        assert gate.database_ready() == len(MIGRATIONS)
    else:
        with pytest.raises((ValueError, sqlite3.OperationalError)):
            gate.database_ready()
    assert path.read_bytes() == before


def test_reject_leftover_discord_router(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    gate.discord_smoke()
    router = tmp_path / "web/viewer/discord.py"
    router.parent.mkdir(parents=True)
    router.touch()
    with pytest.raises(ValueError, match="unexpected Discord"):
        gate.discord_smoke()

@pytest.mark.parametrize("bad", [None, "/me/analytics", "/channel/analytics", "/me/analytics/community"])
def test_private_analytics_status(monkeypatch, bad):
    from unittest.mock import Mock
    conn = Mock()
    conn.getresponse.side_effect = lambda: Mock(status=conn.status)
    def check(method, path):
        assert method == "GET"
        conn.status = 200 if bad == path else 404 if path.endswith("/community") else 401
    conn.request.side_effect = check
    monkeypatch.setattr(gate.http.client, "HTTPConnection", lambda *a, **kw: conn)
    if bad:
        with pytest.raises(ValueError, match="analytics access"):
            gate.analytics_smoke()
    else:
        gate.analytics_smoke()
        assert conn.close.call_count == 3


@pytest.mark.parametrize("status,location,cache", [
    (303, "/me/connect", "no-store"),
    (200, "/me/connect", "no-store"),
    (303, "/", "no-store"),
    (303, "/me/connect", "public"),
])
def test_signed_out_viewer_gate(monkeypatch, status, location, cache):
    from unittest.mock import Mock

    conn = Mock()
    response = conn.getresponse.return_value
    response.status = status
    response.getheader.side_effect = {"Location": location, "Cache-Control": cache}.get
    monkeypatch.setattr(gate.http.client, "HTTPConnection", lambda *a, **kw: conn)
    if (status, location, cache) == (303, "/me/connect", "no-store"):
        gate.signed_out_viewer_smoke()
    else:
        with pytest.raises(ValueError, match="viewer sign-in"):
            gate.signed_out_viewer_smoke()
    conn.request.assert_called_once_with("GET", "/me")
    conn.close.assert_called_once()
