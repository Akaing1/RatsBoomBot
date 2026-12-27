import asyncio
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import asqlite
import pytest

from bot.bot import TwitchBot
from bot.services.channels.chat_identity import ChatIdentityService
from storage.database import save_token, setup_database
from storage.migration_runner import run_migrations
from web import state
from web.admin import auth
from web.admin.routers.channels import delete_broadcaster, disconnect_custom_bot
from web.channel.routers.oauth import CHANNEL_USER_ID_KEY, disconnect_channel_custom_bot


@pytest.fixture
async def linked_bot(tmp_path, monkeypatch):
    async with asqlite.create_pool(str(tmp_path / "tokens.db")) as db:
        await run_migrations(db)
        bot = TwitchBot.__new__(TwitchBot)
        bot._bot_id = "999"
        bot.token_database = db
        bot.broadcaster_ids = ["456"]
        bot._token_save_lock = asyncio.Lock()
        tokens = {}

        async def authorize(token, refresh):
            tokens["234"] = {"token": token, "refresh": refresh}
            return SimpleNamespace(user_id="234")

        bot._http = SimpleNamespace(_tokens=tokens, remove_token=lambda uid: tokens.pop(uid, None), add_token=authorize)
        identities = ChatIdentityService(bot, db)
        bot.services = SimpleNamespace(
            chat_identity=identities,
            broadcasters=SimpleNamespace(get_broadcasters=lambda: {"456": "name"}, remove_broadcaster=Mock()),
            stream_logs=SimpleNamespace(is_active=lambda uid: False),
            raid_bosses=AsyncMock(), passive_points=AsyncMock(), viewer_queue=AsyncMock(),
        )
        monkeypatch.setattr(state, "bot", bot)
        monkeypatch.setattr(state, "db", db)
        for uid in ("123", "456"):
            tokens[uid] = {"token": "old", "refresh": "original"}
            await save_token(db, uid, "old", "original")
        await identities.set_premium_enabled("456", True)
        await identities.connect("456", "123", "mock", "Mock")
        async with db.acquire() as conn:
            await conn.execute("INSERT INTO administrators (id, username, password_hash, role) VALUES (1, 'test', 'fixture', 'owner')")
        request = SimpleNamespace(state=SimpleNamespace(), session={
            CHANNEL_USER_ID_KEY: "456", auth.CSRF_SESSION_KEY: "test",
            auth.ADMIN_SESSION_KEY: 1, auth.ADMIN_SESSION_STARTED_KEY: time.time(),
        })
        yield bot, request


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", [disconnect_channel_custom_bot, disconnect_custom_bot, delete_broadcaster])
async def test_disconnect_then_inflight_refresh_cannot_restore_credentials(linked_bot, handler):
    bot, request = linked_bot
    args = () if handler is disconnect_channel_custom_bot else ("456",)
    response = await handler(request, *args, csrf_token="test")
    assert response.status_code == 303
    retired = {"123", "456"} if handler is delete_broadcaster else {"123"}
    assert retired.isdisjoint(bot.tokens)
    for uid in retired:
        # TwitchIO may have copied the old mapping for a refresh before removal.
        bot._http._tokens[uid] = {"token": "late", "refresh": "stale"}
        await bot.event_token_refreshed(SimpleNamespace(user_id=uid))
    assert retired.isdisjoint(bot.tokens)
    tokens, _, broadcasters = await setup_database(bot.token_database)
    assert retired.isdisjoint(row[0] for row in tokens)
    assert broadcasters == ([] if handler is delete_broadcaster else ["456"])


@pytest.mark.asyncio
async def test_cancelled_disconnect_finishes_cleanup_before_refresh(linked_bot, monkeypatch):
    bot, request = linked_bot
    started, resume = asyncio.Event(), asyncio.Event()
    remove = bot.remove_token

    async def pause(uid):
        started.set()
        await resume.wait()
        await remove(uid)

    monkeypatch.setattr(bot, "remove_token", pause)
    disconnect = asyncio.create_task(disconnect_channel_custom_bot(request, "test"))
    await asyncio.wait_for(started.wait(), timeout=5)
    refresh = asyncio.create_task(bot.event_token_refreshed(SimpleNamespace(user_id="123")))
    disconnect.cancel()
    await asyncio.sleep(0)
    assert not refresh.done()
    resume.set()
    with pytest.raises(asyncio.CancelledError):
        await disconnect
    await refresh
    assert "123" not in bot.tokens
    assert not bot.services.chat_identity.get_state("456").connected
    assert (await setup_database(bot.token_database))[2] == ["456"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [True, False])
async def test_custom_bot_replacement_is_atomic(linked_bot, fail):
    bot, _ = linked_bot
    if fail:
        async with bot.token_database.acquire() as conn:
            await conn.execute("""
                CREATE TRIGGER fail_delete BEFORE DELETE ON tokens
                BEGIN SELECT RAISE(ABORT,'injected'); END
            """)
    change = bot.onboard_custom_bot_account("456", "new", "234", "rotated", "second", "Second")
    if fail:
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            await change
    else:
        await change
    expected = "123" if fail else "234"
    assert bot.services.chat_identity.sender_id("456") == expected
    assert set(bot.tokens) == {"456", expected}
    tokens, _, broadcasters = await setup_database(bot.token_database)
    assert {row[0] for row in tokens} == {"456", expected}
    assert broadcasters == ["456"]
