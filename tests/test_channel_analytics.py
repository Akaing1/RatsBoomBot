from storage import migration_runner
from storage.migrations import MIGRATIONS, Migration
from types import SimpleNamespace
from unittest.mock import AsyncMock
from web.public import routers as public
from test_public_chatter_profiles import FakeChatterStats

import asqlite
import httpx
import pytest
from fastapi import Request

from storage.migration_runner import run_migrations
from web.app import create_app
from storage.viewer_sessions import create_viewer_session, revoke_viewer_session
from web.viewer import routers as viewer
from web.channel.routers import analytics


@pytest.mark.asyncio
async def test_owner_chat_ranges_and_isolation(tmp_path, monkeypatch):
    app = create_app()

    @app.get("/test-login")
    def login(request: Request, channel: str):
        request.session.update(viewer_user_id=channel, viewer_server_token=tokens[channel])

    @app.middleware("http")
    async def delegate(request, call_next):
        if request.headers.get("test-mod"):
            request.state.channel_access = {"broadcaster_id": "a"}
        return await call_next(request)

    async with asqlite.create_pool(str(tmp_path / "channel.db")) as db:
        with monkeypatch.context() as scope:
            scope.setattr(migration_runner, "MIGRATIONS", MIGRATIONS[:107])
            await run_migrations(db)
        tokens = {key: await create_viewer_session(db, key) for key in ("a", "b", "removed")}
        active = {key: SimpleNamespace(id=key) for key in ("a", "b")}
        broadcasters = SimpleNamespace(get_broadcasters=lambda: active)
        monkeypatch.setattr(analytics, "get_db", lambda: db)
        monkeypatch.setattr(viewer, "get_db", lambda: db)
        runtime = SimpleNamespace(services=SimpleNamespace(db=db, broadcasters=broadcasters))
        profile = await FakeChatterStats().get_global_profile("alice")
        profile["identity"]["user_id"] = "a"
        runtime.services.chatter_stats = SimpleNamespace(get_global_profile=AsyncMock(return_value=profile))
        monkeypatch.setattr(public, "get_bot", lambda: runtime)
        monkeypatch.setattr(public, "mod_bar_channels", AsyncMock(return_value=[]))
        monkeypatch.setattr(analytics, "get_bot", lambda: runtime)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
            path = "/channel/analytics"
            assert (await client.get(path)).status_code == 401
            assert (await client.get("/me/analytics")).status_code == 401
            await client.get("/test-login?channel=removed")
            assert (await client.get(path)).status_code == 403
            await client.get("/test-login?channel=a")
            assert (await client.get("/me/analytics")).status_code == 403
            async with db.acquire() as conn:
                for key in active:
                    await conn.execute("INSERT INTO streamer_setup (broadcaster_id,status) VALUES (?, 'finished')", (key,))
                    await conn.execute("INSERT INTO tokens (user_id,token,refresh) VALUES (?, 'fake','fake')", (key,))
            assert (await client.get(path, headers={"test-mod": "yes"})).status_code == 403
            assert (await client.get(path + "?days=365")).status_code == 422
            assert (await client.get(path)).status_code == 503
            await run_migrations(db)
            async with db.acquire() as connection:
                await connection.execute("""
                    INSERT INTO recap_daily(user_id,day,broadcaster_id,messages) VALUES
                    ('private-one',date('now'),'a',3),
                    ('private-two',date('now'),'a',4),
                    ('private-three',date('now'),'a',0),
                    ('private-one',date('now','-6 days'),'a',2),
                    ('private-other',date('now','-7 days'),'a',20),
                    ('private-one',date('now','-30 days'),'a',800),
                    ('private-one',date('now'),'other',500)
                """)
                await connection.execute("INSERT INTO recap_streams VALUES ('a','1',CURRENT_TIMESTAMP)")
                await connection.execute("INSERT INTO recap_categories VALUES ('a','1',unixepoch(),'Music')")
                await connection.execute("INSERT INTO recap_categories VALUES ('other','1',unixepoch(),'Other private')")
                await connection.execute("INSERT INTO recap_counts VALUES ('private-one',strftime('%Y','now'),'a','command','help',17)")
                await connection.execute("INSERT INTO redeem_claims (broadcaster_id,user_id,username,stream_id,redeem_type) VALUES ('a','3','private','1','daily')")
                await connection.commit()
            page = await client.get(path + "?broadcaster_id=other")
            assert page.status_code == 200
            assert "no-store" in page.headers["cache-control"]
            assert "/me/analytics/community" not in page.text
            assert "<dd>9</dd>" in page.text and "<dd>2</dd>" in page.text and "<dd>1</dd>" in page.text
            assert "private-one" not in page.text
            assert page.text.count("data-day=") == 7
            assert 'data-messages="7" data-chatters="2"' in page.text
            assert 'Music' in page.text and 'Other private' not in page.text
            assert '<strong>17</strong>' in page.text
            assert 'data-streams="1" data-claims="1"' in page.text
            assert (await client.get("/me/analytics")).status_code == 200
            with monkeypatch.context() as capture:
                samples = analytics.stream_samples
                capture.setattr(samples, "ENABLED", True)
                capture.setattr(samples, "OPTED_IN", frozenset({"a", "other"}))
                async with db.acquire() as conn:
                    for channel, peak in [("a", 42), ("other", 9988)]:
                        await conn.execute("INSERT INTO stream_samples VALUES (?,date('now'),'stream',unixepoch(),1,?,?,0)", (channel, peak, peak))
                report = await client.get("/me/analytics?broadcaster_id=other")
                assert "Sampled peak <strong>42" in report.text and "9988" not in report.text
                assert "Full duration is unknown" in report.text
                capture.setattr(samples, "OPTED_IN", frozenset())
                assert "Sampled peak" not in (await client.get("/me/analytics")).text
            owner_page = await client.get("/chatters/alice")
            assert 'href="/me/analytics"' not in owner_page.text and 'Streamer Dashboard' in owner_page.text
            active.pop("a")
            assert (await client.get("/me/analytics")).status_code == 403
            active["a"] = SimpleNamespace(id="a")
            await revoke_viewer_session(db, tokens["a"])
            assert (await client.get("/me/analytics")).status_code == 403
            month_token = await create_viewer_session(db, "a")
            tokens["a"] = month_token
            await client.get("/test-login?channel=a")
            month = await client.get(path + "?days=30")
            assert "<dd>29</dd>" in month.text and month.text.count("data-day=") == 30
            original = analytics.observations

            async def revoke_during_query(*args):
                report = await original(*args)
                await revoke_viewer_session(db, month_token)
                return report

            with monkeypatch.context() as scope:
                scope.setattr(analytics, "observations", revoke_during_query)
                denied = await client.get("/me/analytics")
                assert denied.status_code == 403 and "Music" not in denied.text
            await client.get("/test-login?channel=b")
            assert '/me/analytics' not in (await client.get("/chatters/alice")).text
            assert "No chat activity recorded" in (await client.get(path)).text


@pytest.mark.asyncio
async def test_index_upgrade_rollback_and_bounded_plan(tmp_path, monkeypatch):
    migration = MIGRATIONS[107]
    assert migration.name == "recap_channel_chat"

    async def interrupt(conn):
        await migration.run(conn)
        raise RuntimeError("after index creation")

    async with asqlite.create_pool(str(tmp_path / "upgrade.db")) as db:
        with monkeypatch.context() as scope:
            scope.setattr(migration_runner, "MIGRATIONS", MIGRATIONS[:107])
            await run_migrations(db)
            async with db.acquire() as conn:
                await conn.execute("BEGIN")  # Seed the disposable fixture in one transaction.
                await conn.executemany("""
                    INSERT INTO recap_daily(user_id,day,broadcaster_id,messages)
                    VALUES (?,date('2026-12-28',?),?,?)
                """, [(str(i), f'-{i % 90} days', str(i % 11), i % 5) for i in range(10000)])
                await conn.commit()
            scope.setattr(migration_runner, "MIGRATIONS", MIGRATIONS[:107] + (
                Migration(108, migration.name, interrupt),))
            with pytest.raises(RuntimeError, match="after index creation"):
                await run_migrations(db)
        async with db.acquire() as conn:
            assert await migration_runner.get_applied_versions(conn) == set(range(1, 108))
            assert not await conn.fetchone("SELECT 1 FROM sqlite_master WHERE name='recap_channel_chat'")
        await run_migrations(db)
        await run_migrations(db)
        async with db.acquire() as conn:
            assert (await conn.fetchone("SELECT COUNT(*), SUM(messages) FROM recap_daily"))[:] == (10000, 20000)
            for start in ("2026-12-22", "2026-11-29"):
                plan = await conn.fetchall("EXPLAIN QUERY PLAN " + analytics.CHAT_SQL,
                                           ("3", start, "2026-12-28"))
                details = [row["detail"] for row in plan]
                assert any("SEARCH recap_daily USING COVERING INDEX recap_channel_chat" in line
                           and "broadcaster_id=? AND day>? AND day<?" in line for line in details), details
                assert not any("SCAN recap_daily" in line for line in details)
