import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import asqlite
import pytest
from twitchio.authentication import ManagedHTTPClient, OAuth
from twitchio.exceptions import HTTPException

from app.runtime import load_stored_tokens
from bot.bot import TwitchBot
from config.settings import settings


def valid(user_id="123", expires_in=7200, client_id=settings.CLIENT_ID):
    return SimpleNamespace(login="fixture", user_id=user_id, client_id=client_id, expires_in=expires_in)


def failure(status, message):
    return HTTPException("secret-error", status=status, extra={"message": message})


async def stored(db):
    async with db.acquire() as conn:
        return [tuple(row) for row in await conn.fetchall("SELECT user_id, token, refresh FROM tokens")]


@pytest.fixture
async def startup(tmp_path, monkeypatch):
    async with asqlite.create_pool(str(tmp_path / "rotation.db")) as db:
        async with db.acquire() as conn:
            await conn.execute("CREATE TABLE tokens (user_id TEXT PRIMARY KEY, token TEXT, refresh TEXT)")
            await conn.execute("INSERT INTO tokens VALUES ('123', 'expired', 'original')")
        bot = TwitchBot.__new__(TwitchBot)
        bot.token_database = db
        bot._token_save_lock = asyncio.Lock()
        bot._http = ManagedHTTPClient(client_id=settings.CLIENT_ID)
        validate = AsyncMock()
        refresh = AsyncMock(return_value=SimpleNamespace(access_token="new-secret", refresh_token="rotated-secret"))
        monkeypatch.setattr(OAuth, "validate_token", validate)
        monkeypatch.setattr(OAuth, "refresh_token", refresh)
        # Avoid delaying retry tests without changing TwitchIO background sleep.
        monkeypatch.setattr("app.runtime.asyncio", SimpleNamespace(sleep=AsyncMock()))
        try:
            yield bot, db, validate, refresh
        finally:
            await bot.http.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", [failure(401, "Expired"), valid(expires_in=3600)])
async def test_rotation_retries_new_pair_after_validation_outage(startup, initial, caplog):
    bot, db, validate, refresh = startup
    validate.side_effect = [initial, failure(503, "Unavailable"), valid(), valid()]
    refresh.side_effect = [refresh.return_value, failure(400, "Invalid refresh token")]
    assert await load_stored_tokens(bot, db, await stored(db)) == ()
    refresh.assert_awaited_once_with("original")
    assert validate.await_args_list == [call("expired")] + [call("new-secret")] * 3
    assert await stored(db) == [("123", "new-secret", "rotated-secret")]
    assert bot.tokens["123"]["refresh"] == "rotated-secret"
    assert "secret" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_unverified_rotation_survives_restart_without_activation(startup, cancel):
    bot, db, validate, refresh = startup
    validate.side_effect = [failure(401, "Expired")] + [
        asyncio.CancelledError() if cancel else failure(503, "Unavailable") for _ in range(3)
    ]
    with pytest.raises(asyncio.CancelledError if cancel else RuntimeError):
        await load_stored_tokens(bot, db, await stored(db))
    assert not bot.tokens
    assert await stored(db) == [("123", "new-secret", "rotated-secret")]
    validate.side_effect = [valid(), valid()]
    assert await load_stored_tokens(bot, db, await stored(db)) == ()
    assert bot.tokens["123"]["refresh"] == "rotated-secret"
    refresh.assert_awaited_once_with("original")


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [valid(user_id="456"), valid(client_id="other")])
async def test_rotation_rejects_wrong_identity_or_client(startup, invalid):
    bot, db, validate, refresh = startup
    validate.side_effect = [failure(401, "Expired"), invalid]
    with pytest.raises(RuntimeError, match="identity mismatch"):
        await load_stored_tokens(bot, db, await stored(db))
    assert not bot.tokens


@pytest.mark.asyncio
async def test_concurrent_authorization_wins_over_startup_rotation(startup):
    bot, db, validate, refresh = startup
    old = await stored(db)
    async with db.acquire() as conn:
        await conn.execute("UPDATE tokens SET token = 'latest', refresh = 'latest-refresh'")
    validate.side_effect = failure(401, "Expired")
    with pytest.raises(RuntimeError, match="authorization changed"):
        await load_stored_tokens(bot, db, old)
    assert not bot.tokens
    assert await stored(db) == [("123", "latest", "latest-refresh")]


@pytest.mark.asyncio
async def test_explicit_refresh_rejection_still_retires_only_the_matching_pair(startup):
    bot, db, validate, refresh = startup
    validate.side_effect = failure(401, "Expired")
    refresh.side_effect = failure(400, "Invalid refresh token")
    assert await load_stored_tokens(bot, db, await stored(db)) == ("123",)
    assert await stored(db) == []


@pytest.mark.asyncio
async def test_valid_short_lived_rotation_does_not_block_startup(startup):
    bot, db, validate, refresh = startup
    validate.side_effect = [valid(expires_in=3600), valid(expires_in=3650), valid(expires_in=3649)]
    assert await load_stored_tokens(bot, db, await stored(db)) == ()
    assert bot.tokens["123"]["refresh"] == "rotated-secret"
    refresh.assert_awaited_once_with("original")
