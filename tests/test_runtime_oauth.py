import logging

import asqlite
import pytest

import app.runtime as runtime
from storage.migration_runner import run_migrations


@pytest.fixture(autouse=True)
def validated_oauth(monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.setattr(runtime, "_needs_rotation", AsyncMock(return_value=False))


class InvalidTokenError(Exception):
    invalid_type = "refresh"
    status = 400
    extra = {"message": "Invalid refresh token"}


class FakeBot:

    def __init__(self):
        self.loaded_tokens = []

    async def add_token(self, token: str, refresh_token: str) -> None:
        if token == "sensitive-invalid-token":
            raise InvalidTokenError

        self.loaded_tokens.append((token, refresh_token))


@pytest.mark.asyncio
async def test_invalid_stored_token_is_removed_without_exposing_it(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.setattr(runtime, "InvalidTokenException", InvalidTokenError)

    async with asqlite.create_pool(str(tmp_path / "tokens.db")) as database:
        await run_migrations(database)

        async with database.acquire() as connection:
            await connection.execute("INSERT INTO tokens (user_id, token, refresh) VALUES (?, ?, ?)", ("good-user", "good-token", "good-refresh"))
            await connection.execute("INSERT INTO tokens (user_id, token, refresh) VALUES (?, ?, ?)", ("bad-user", "sensitive-invalid-token", "sensitive-refresh"))

        bot = FakeBot()

        with caplog.at_level(logging.WARNING, logger="RatBoomBot"):
            invalid_user_ids = await runtime.load_stored_tokens(bot, database, (
                ("good-user", "good-token", "good-refresh"),
                ("bad-user", "sensitive-invalid-token", "sensitive-refresh")
            ))

        async with database.acquire() as connection:
            rows = await connection.fetchall("SELECT user_id FROM tokens ORDER BY user_id")

    assert invalid_user_ids == ("bad-user",)
    assert bot.loaded_tokens == [("good-token", "good-refresh")]
    assert [row["user_id"] for row in rows] == ["good-user"]
    assert "bad-user" in caplog.text
    assert "sensitive-invalid-token" not in caplog.text
    assert "sensitive-refresh" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 429, 503])
async def test_uncertain_oauth_retains_authorization(tmp_path, monkeypatch, caplog, status):
    from unittest.mock import AsyncMock
    from twitchio.exceptions import HTTPException, InvalidTokenException

    failure = InvalidTokenException(
        "secret-token", type_="refresh",
        original=HTTPException("failure", status=status, extra={"message": "invalid client"}),
    )
    bot = FakeBot()
    bot.add_token = AsyncMock(side_effect=failure)
    monkeypatch.setattr(runtime.asyncio, "sleep", AsyncMock())
    async with asqlite.create_pool(str(tmp_path / "tokens.db")) as db:
        await run_migrations(db)
        async with db.acquire() as conn:
            await conn.execute("INSERT INTO tokens (user_id, token, refresh) VALUES ('1','secret-token','r')")
        with pytest.raises(RuntimeError, match="retained") as caught:
            await runtime.load_stored_tokens(bot, db, [("1", "secret-token", "r")])
        assert caught.value.__context__ is None
        assert bot.add_token.await_count == 3
        async with db.acquire() as conn:
            assert (await conn.fetchone("SELECT token FROM tokens"))[0] == "secret-token"
        assert "secret-token" not in caplog.text


@pytest.mark.asyncio
async def test_recovery_and_rotated_credentials_are_preserved(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from twitchio.exceptions import HTTPException, InvalidTokenException

    failure = InvalidTokenException(
        "old-secret", type_="refresh",
        original=HTTPException("failure", status=400, extra={"message": "Invalid refresh token"}),
    )
    bot = FakeBot()
    bot.add_token = AsyncMock(side_effect=[TimeoutError(), None, failure])
    monkeypatch.setattr(runtime.asyncio, "sleep", AsyncMock())
    async with asqlite.create_pool(str(tmp_path / "rotation.db")) as db:
        await run_migrations(db)
        async with db.acquire() as conn:
            await conn.execute("INSERT INTO tokens (user_id, token, refresh) VALUES ('2','new','new-refresh')")
        rejected = await runtime.load_stored_tokens(bot, db, [("1", "first", "r"), ("2", "old-secret", "old")])
        assert rejected == ("2",)
        assert bot.add_token.await_count == 3
        async with db.acquire() as conn:
            assert (await conn.fetchone("SELECT token FROM tokens"))[0] == "new"
