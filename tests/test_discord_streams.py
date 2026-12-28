import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import asqlite
import pytest
from twitchio.models.eventsub_ import StreamOnline

from bot.services.stream import discord
from bot.shared.events.streams import StreamEvents
from storage import migration_runner
from storage.migrations import MIGRATIONS
from storage.migrations.core.v102_discord_stream_posts import migrate

ROUTE = dict(broadcaster_id="31", guild_id="21", channel_id="11",
             webhook="https://discord.com/api/webhooks/71/secret-token")
TARGET = dict(type=1, guild_id="21", channel_id="11")


def response(status=200, data=None, headers=None):
    result = MagicMock(status=status, headers=headers or {})
    result.json = AsyncMock(return_value=data or {})
    result.__aenter__.return_value = result
    return result


@pytest.fixture
async def setup(tmp_path, monkeypatch):
    session = MagicMock()
    session.get.side_effect = lambda *args, **kwargs: response(data=TARGET)
    session.post.side_effect = lambda *args, **kwargs: response(data={"id": "51"})
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    monkeypatch.setattr(discord.aiohttp, "ClientSession", factory)
    monkeypatch.setattr(discord, "DEFAULT_ROUTES", json.dumps([ROUTE]))
    async with asqlite.create_pool(str(tmp_path / "discord.db")) as db:
        async with db.acquire() as connection:
            await migrate(connection)
        yield session, SimpleNamespace(services=SimpleNamespace(db=db))


def online(**changes):
    event = dict(broadcaster_user_id="31", broadcaster_user_login="example", broadcaster_user_name="Example",
                 id="41", type="live", started_at="2026-01-01T00:00:00Z")
    return StreamOnline({**event, **changes}, http=None)


async def test_real_listener_duplicate_delivery_and_restart(setup):
    session, bot = setup
    component = StreamEvents(bot)
    listeners = component.__all_listeners__["event_stream_online"]
    assert len(listeners) == 2
    notify = next(listener for listener in listeners if listener.func.__name__ == "notify_discord")
    await asyncio.gather(notify(online()), StreamEvents(bot).notify_discord(online()))
    await StreamEvents(bot).notify_discord(online())
    session.post.assert_called_once_with(
        "https://discord.com/api/v10/webhooks/71/secret-token", params={"wait": "true"},
        json={"content": "example is live! https://www.twitch.tv/example", "allowed_mentions": {"parse": []}},
        allow_redirects=False,
    )
    assert session.get.call_args.kwargs == {"allow_redirects": False}
    async with bot.services.db.acquire() as connection:
        assert tuple(await connection.fetchone("SELECT * FROM discord_stream_posts")) == ("31","41","21","11","51")
    await notify(online(id="42"))
    assert session.post.call_count == 2


@pytest.mark.parametrize("routes", [
    [], [ROUTE, ROUTE], [dict(ROUTE, webhook="https://other.invalid/secret-token")],
    [dict(ROUTE, guild_id=None)], [dict(ROUTE, webhook=ROUTE["webhook"] + "?thread_id=1")],
])
async def test_fail_closed(setup, routes, monkeypatch, caplog):
    session, bot = setup
    monkeypatch.setattr(discord, "DEFAULT_ROUTES", json.dumps(routes))
    await StreamEvents(bot).notify_discord(online())
    session.get.assert_not_called()
    session.post.assert_not_called()
    assert "secret-token" not in caplog.text


async def test_skip_unsubscribed_reruns_and_invalid_logins(setup):
    session, bot = setup
    component = StreamEvents(bot)
    for payload in (online(type="rerun"), online(broadcaster_user_id="33"), online(broadcaster_user_login="@everyone")):
        await component.notify_discord(payload)
    session.get.assert_not_called()
    session.post.assert_not_called()


@pytest.mark.parametrize("wrong", [dict(guild_id="88"), dict(channel_id="77"), dict(type=2)])
async def test_reject_wrong_target(setup, wrong):
    session, bot = setup
    session.get.side_effect = [response(data={**TARGET, **wrong})]
    await StreamEvents(bot).notify_discord(online())
    session.post.assert_not_called()


async def test_independent_destinations_and_uncertain_post(setup, monkeypatch, caplog):
    session, bot = setup
    other = dict(ROUTE, channel_id="12", webhook=ROUTE["webhook"].replace("71", "72"))
    monkeypatch.setattr(discord, "DEFAULT_ROUTES", json.dumps([ROUTE, other]))
    session.get.side_effect = [response(data=TARGET), response(data=dict(TARGET, channel_id="12"))]
    session.post.side_effect = [TimeoutError(ROUTE["webhook"]), response(data={"id": "52"})]
    await StreamEvents(bot).notify_discord(online())
    await StreamEvents(bot).notify_discord(online())
    assert session.post.call_count == 2
    assert "secret-token" not in caplog.text
    async with bot.services.db.acquire() as connection:
        rows = await connection.fetchall("SELECT channel_id, message_id FROM discord_stream_posts ORDER BY channel_id")
        assert [tuple(row) for row in rows] == [("11", None), ("12", "52")]


async def test_rate_limit_and_transient_lookup(setup, monkeypatch):
    session, bot = setup
    sleep = AsyncMock()
    monkeypatch.setattr(discord, "asyncio", SimpleNamespace(Lock=asyncio.Lock, sleep=sleep))
    session.get.side_effect = [response(503), response(data=TARGET), response(data=TARGET)]
    session.post.side_effect = [response(429, {"retry_after": 1.5}, {"Retry-After": "2"}), response(data={"id": "51"})]
    await StreamEvents(bot).notify_discord(online())
    assert session.post.call_count == 2
    assert sleep.await_args_list[0].args == (1,)
    assert 1.8 < sleep.await_args_list[1].args[0] <= 2


async def test_long_global_limit_does_not_retry_early(setup):
    session, bot = setup
    session.get.side_effect = [response(429, {"retry_after": 65, "global": True})]
    component = StreamEvents(bot)
    await component.notify_discord(online())
    await component.notify_discord(online(id="42"))
    assert session.get.call_count == 1
    session.post.assert_not_called()


async def test_cancel_during_send_does_not_repeat(setup):
    session, bot = setup
    session.post.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await StreamEvents(bot).notify_discord(online())
    await StreamEvents(bot).notify_discord(online())
    assert session.post.call_count == 1


async def test_upgrade_preserves_opening_messages(tmp_path, monkeypatch):
    async with asqlite.create_pool(str(tmp_path / "upgrade.db")) as db:
        monkeypatch.setattr(migration_runner, "MIGRATIONS", tuple(m for m in MIGRATIONS if m.version <= 101))
        await migration_runner.run_migrations(db)
        async with db.acquire() as connection:
            await connection.execute("INSERT INTO stream_start_posts VALUES ('31','41')")
        monkeypatch.setattr(migration_runner, "MIGRATIONS", MIGRATIONS)
        await migration_runner.run_migrations(db)
        await migration_runner.run_migrations(db)
        async with db.acquire() as connection:
            assert tuple(await connection.fetchone("SELECT * FROM stream_start_posts")) == ("31", "41")
            assert not await connection.fetchall("SELECT * FROM discord_stream_posts")


async def test_deleted_webhook_does_not_keep_sending(setup):
    session, bot = setup
    session.get.side_effect = [response(404)]
    component = StreamEvents(bot)
    await component.notify_discord(online())
    await component.notify_discord(online(id="42"))
    assert session.get.call_count == 1
    session.post.assert_not_called()


async def test_refused_connection_can_retry_but_post_5xx_is_uncertain(setup, monkeypatch):
    session, bot = setup
    monkeypatch.setattr(discord, "asyncio", SimpleNamespace(Lock=asyncio.Lock, sleep=AsyncMock()))
    session.post.side_effect = [discord.aiohttp.ClientConnectorError(None, OSError("refused")), response(503)]
    await StreamEvents(bot).notify_discord(online())
    await StreamEvents(bot).notify_discord(online())
    assert session.post.call_count == 2


async def test_deployed_listener_ignores_legacy_environment(monkeypatch):
    monkeypatch.setenv("DISCORD_STREAM_ROUTES", json.dumps([ROUTE]))
    session = MagicMock()
    monkeypatch.setattr(discord.aiohttp, "ClientSession", session)
    component = StreamEvents(SimpleNamespace(services=SimpleNamespace()))
    assert component.discord.routes == {}
    await component.notify_discord(online())
    session.assert_not_called()
