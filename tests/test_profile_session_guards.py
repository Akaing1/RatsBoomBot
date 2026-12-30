"""Profile owner controls must follow the server session, even on public links."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asqlite
import httpx
import pytest
from fastapi import Request

from storage.migration_runner import run_migrations
from storage.viewer_sessions import create_viewer_session, revoke_viewer_session
from test_public_chatter_profiles import FakeChatterStats, FakePets
from web.app import create_app
from web.public import routers as public
from web.viewer import routers as viewer


@pytest.mark.asyncio
async def test_profile_views_recheck_revocation_and_share_owner_pet_data(tmp_path, monkeypatch):
    app = create_app()
    async with asqlite.create_pool(str(tmp_path / "profiles.db")) as db:
        await run_migrations(db)
        token = await create_viewer_session(db, "user-1")

        @app.get("/fixture")
        async def fixture(request: Request):
            request.session.update(viewer_user_id="user-1", viewer_server_token=token)

        stats = FakeChatterStats()

        async def global_profile(value):
            return await FakeChatterStats().get_global_profile("alice" if value == "user-1" else value)

        stats.get_global_profile = AsyncMock(side_effect=global_profile)
        pets = FakePets()
        pets.get_unobtained_pets = AsyncMock(return_value=[dict(
            pet_id="sleepy_fox", display_name="Missing fox", rarity="common",
            sprite_path="/fox.png", frame_count=4,
        )])
        pets.get_collection = AsyncMock(return_value=[await pets.get_equipped_pet("user-1")])
        runtime = SimpleNamespace(services=SimpleNamespace(chatter_stats=stats, pets=pets))
        for module in (public, viewer):
            monkeypatch.setattr(module, "get_db", lambda: db)
            monkeypatch.setattr(module, "get_bot", lambda: runtime)
            monkeypatch.setattr(module, "mod_bar_channels", AsyncMock(return_value=[]))

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
            await client.get("/fixture")
            for path in ("/me", "/chatters/alice"):
                page = await client.get(path)
                assert page.status_code == 200 and "Missing fox" in page.text
                assert "You have collected every pet!" not in page.text
                assert "Sign out" in page.text and "no-store" in page.headers["cache-control"]
            assert "Your activity in" in (await client.get("/chatters/alice/channels/testchannel")).text
            pets.get_unobtained_pets.return_value = []
            assert "You have collected every pet!" in (await client.get("/chatters/alice")).text

            monkeypatch.setattr(viewer, "get_db", lambda: None)
            assert (await client.get("/me")).status_code == 503
            assert "Sign in with Twitch" in (await client.get("/chatters/alice")).text
            monkeypatch.setattr(viewer, "get_db", lambda: db)
            assert "Sign out" in (await client.get("/me")).text

            await revoke_viewer_session(db, token)
            stats.get_global_profile.reset_mock()
            pets.get_unobtained_pets.reset_mock()
            expired = await client.get("/me")
            assert expired.status_code == 303 and expired.headers["location"] == "/me/connect"
            stats.get_global_profile.assert_not_awaited()
            for path in ("/chatters/alice", "/chatters/alice/channels/testchannel"):
                await client.get("/fixture")  # Restore only the stale cookie for each entry point.
                page = await client.get(path)
                assert page.status_code == 200 and "Sign in with Twitch" in page.text
                assert 'data-owner="0"' in page.text and "Sign out" not in page.text
                assert "Unobtained pets" not in page.text
                if path == "/chatters/alice":
                    assert "Silly Bat" in page.text and "1 collected" in page.text
            token = await create_viewer_session(db, "other")
            await client.get("/fixture")
            assert (await client.get("/me")).status_code == 303
            token = await create_viewer_session(db, "user-1")
            async with db.acquire() as connection:
                await connection.execute("UPDATE viewer_sessions SET expires_at=0 WHERE user_id='user-1'")
                await connection.commit()
            await client.get("/fixture")
            assert "Sign in with Twitch" in (await client.get("/chatters/alice")).text
            pets.get_unobtained_pets.assert_not_awaited()
