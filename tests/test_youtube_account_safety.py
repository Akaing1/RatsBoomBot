import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asqlite
import httpx
import pytest

from bot.services.channels.live_chat import LiveChatService, YouTubeConnection, YouTubeReconnectRequired
from storage.migration_runner import run_migrations
from web.channel import auth
from web.channel.routers import youtube as youtube_router
from web.shared.youtube_oauth import YouTubeChannel, YouTubeTokenResponse


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["account-a", None])
async def test_youtube_callback_rejects_account_switch_or_unbound_state(monkeypatch, owner):
    request = SimpleNamespace(session={
        auth.CHANNEL_USER_ID_KEY: "account-b",
        auth.YOUTUBE_OAUTH_STATE_KEY: "valid-state",
        auth.YOUTUBE_OAUTH_OWNER_KEY: owner,
    })
    exchange = AsyncMock()
    monkeypatch.setattr(youtube_router, "exchange_youtube_code", exchange)
    response = await youtube_router.youtube_callback(request, code="code", state="valid-state")
    assert "youtube_result=error" in response.headers["location"]
    exchange.assert_not_awaited()
    assert auth.YOUTUBE_OAUTH_STATE_KEY not in request.session
    assert auth.YOUTUBE_OAUTH_OWNER_KEY not in request.session


@pytest.mark.asyncio
async def test_youtube_callback_accepts_initiating_account(monkeypatch):
    request = SimpleNamespace(session={
        auth.CHANNEL_USER_ID_KEY: "account-a",
        auth.YOUTUBE_OAUTH_STATE_KEY: "valid-state",
        auth.YOUTUBE_OAUTH_OWNER_KEY: "account-a",
    })
    token = SimpleNamespace(access_token="access")
    channel = YouTubeChannel("youtube-a", "Channel A")
    connect = AsyncMock()
    monkeypatch.setattr(youtube_router, "exchange_youtube_code", AsyncMock(return_value=token))
    monkeypatch.setattr(youtube_router, "fetch_youtube_channel", AsyncMock(return_value=channel))
    monkeypatch.setattr(youtube_router, "get_bot", lambda: SimpleNamespace(
        services=SimpleNamespace(live_chat=SimpleNamespace(connect_youtube=connect))
    ))
    response = await youtube_router.youtube_callback(request, code="code", state="valid-state")
    assert "youtube_result=success" in response.headers["location"]
    connect.assert_awaited_once_with("account-a", channel, token)


@pytest.mark.parametrize("action", ["logout", "switch"])
def test_channel_account_change_clears_pending_youtube_authorization(action):
    request = SimpleNamespace(session={
        auth.CHANNEL_USER_ID_KEY: "account-a",
        auth.YOUTUBE_OAUTH_STATE_KEY: "state",
        auth.YOUTUBE_OAUTH_OWNER_KEY: "account-a",
    })
    if action == "logout":
        auth.logout_channel_user(request)
    else:
        auth.login_channel_user(request, "account-b", "b", "B")
    assert auth.YOUTUBE_OAUTH_STATE_KEY not in request.session
    assert auth.YOUTUBE_OAUTH_OWNER_KEY not in request.session


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["connect", "disconnect", "send"])
async def test_youtube_connection_operations_wait_for_refresh(operation):
    service = LiveChatService(None)
    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()
    finished = []

    async def refresh(_):
        refresh_started.set()
        await release_refresh.wait()
        finished.append("refresh")
        return object()

    async def operation_body(*args):
        finished.append(operation)

    service._refresh_access_token_if_needed = refresh
    service._connect_youtube_locked = operation_body
    service._disconnect_youtube_locked = operation_body
    service._send_youtube_message_locked = operation_body
    refreshing = asyncio.create_task(service._ensure_access_token("channel"))
    await refresh_started.wait()
    if operation == "connect":
        changing = asyncio.create_task(service.connect_youtube("channel", None, None))
    elif operation == "disconnect":
        changing = asyncio.create_task(service.disconnect_youtube("channel"))
    else:
        changing = asyncio.create_task(service.send_youtube_message("channel", "hello"))
    await asyncio.sleep(0)
    assert finished == []
    release_refresh.set()
    await asyncio.wait_for(asyncio.gather(refreshing, changing), timeout=2)
    assert finished == ["refresh", operation]


@pytest.mark.asyncio
async def test_account_replacement_persists_new_credentials_after_inflight_refresh():
    writes = []

    class Database:
        def acquire(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def execute(self, sql, args):
            writes.append(args)

        async def fetchone(self, sql, args):
            writes.append(args)
            return ("channel",)

    service = LiveChatService(Database())
    service.connections["channel"] = YouTubeConnection(
        "channel", "old-id", "Old", "old-access", "old-refresh", datetime.now(UTC).isoformat()
    )
    started = asyncio.Event()
    release = asyncio.Event()

    async def post(*args, **kwargs):
        started.set()
        await release.wait()
        return SimpleNamespace(
            status_code=200, raise_for_status=lambda: None,
            json=lambda: {"access_token": "refreshed-old", "expires_in": 3600},
        )

    service.client = SimpleNamespace(post=post)
    refreshing = asyncio.create_task(service._ensure_access_token("channel"))
    await started.wait()
    token = YouTubeTokenResponse(
        "new-access", "new-refresh", (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    )
    replacing = asyncio.create_task(service.connect_youtube(
        "channel", YouTubeChannel("new-id", "New"), token
    ))
    await asyncio.sleep(0)
    assert writes == []
    release.set()
    await asyncio.wait_for(asyncio.gather(refreshing, replacing), timeout=2)
    assert writes[0][0] == "refreshed-old"
    assert writes[-1][1:5] == ("new-id", "New", "new-access", "new-refresh")
    assert service.connections["channel"].access_token == "new-access"


@pytest.fixture
async def linked_service(monkeypatch, tmp_path):
    monkeypatch.setattr("bot.services.channels.live_chat.settings.YOUTUBE_CLIENT_ID", "client")
    monkeypatch.setattr("bot.services.channels.live_chat.settings.YOUTUBE_CLIENT_SECRET", "secret")
    monkeypatch.setattr("bot.services.channels.live_chat.settings.YOUTUBE_REDIRECT_URI", "https://example.invalid")
    async with asqlite.create_pool(str(tmp_path / "youtube.db")) as db:
        await run_migrations(db)
        service = LiveChatService(db)
        await service.connect_youtube("owner", YouTubeChannel("yt", "Channel"),
            YouTubeTokenResponse("access", "refresh", "2099-01-01T00:00:00Z"))
        yield service
        await service.stop_youtube_for_twitch_stream("owner")


async def stored_credentials(service):
    async with service.db.acquire() as db:
        row = await db.fetchone(
            "SELECT youtube_channel_id, access_token, refresh_token FROM youtube_chat_connections "
            "WHERE broadcaster_id = 'owner'"
        )
    return tuple(row) if row else None


@pytest.mark.asyncio
async def test_cancelled_reconnect_drains_old_watcher_before_unlocking(linked_service):
    service = linked_service
    draining, release = asyncio.Event(), asyncio.Event()

    async def old_watcher():
        try:
            await asyncio.Event().wait()
        finally:
            draining.set()
            await release.wait()

    service.tasks["owner"] = asyncio.create_task(old_watcher())
    service.active_youtube_chat_ids["owner"] = "old-chat"
    service.youtube_page_tokens["owner"] = ("old-chat", "old-cursor")
    reconnect = asyncio.create_task(service.connect_youtube("owner", YouTubeChannel("new", "New"),
        YouTubeTokenResponse("new-access", "new-refresh", "2099-01-01T00:00:00Z")))
    await asyncio.wait_for(draining.wait(), 2)
    reconnect.cancel()
    await asyncio.sleep(0)
    reconnect.cancel()
    read = asyncio.create_task(service._ensure_access_token("owner"))
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(reconnect, 2)
    current = await asyncio.wait_for(read, 2)
    expected = ("new", "new-access", "new-refresh")
    assert await stored_credentials(service) == expected
    assert (current.channel_id, current.access_token, current.refresh_token) == expected
    assert "owner" not in service.active_youtube_chat_ids
    assert "owner" not in service.youtube_page_tokens


def google_response(status, payload):
    return httpx.Response(status, json=payload, request=httpx.Request("POST", "https://example.invalid"))


@pytest.mark.asyncio
@pytest.mark.parametrize("rotation", [None, "rotated"])
async def test_cancelled_refresh_finishes_rotation_under_lock(linked_service, rotation):
    service = linked_service
    service.connections["owner"].expires_at = datetime.now(UTC).isoformat()
    started, release = asyncio.Event(), asyncio.Event()

    async def refresh(*args, **kwargs):
        started.set()
        await release.wait()
        payload = {"access_token": "renewed"}
        if rotation:
            payload["refresh_token"] = rotation
        return google_response(200, payload)

    service.client = SimpleNamespace(post=AsyncMock(side_effect=refresh))
    task = asyncio.create_task(service._ensure_access_token("owner"))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert await stored_credentials(service) == ("yt", "renewed", rotation or "refresh")
    current = await service._ensure_access_token("owner")
    assert (current.access_token, current.refresh_token) == ("renewed", rotation or "refresh")
    service.client.post.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["yt", "replacement"])
async def test_refresh_cannot_overwrite_relinked_credentials(linked_service, channel):
    service = linked_service
    service.connections["owner"].expires_at = datetime.now(UTC).isoformat()

    async def refresh(*args, **kwargs):
        async with service.db.acquire() as db:
            await db.execute(
                "UPDATE youtube_chat_connections SET youtube_channel_id = ?, access_token = 'new', "
                "refresh_token = 'new-refresh' WHERE broadcaster_id = 'owner'", (channel,)
            )
        return google_response(200, {"access_token": "stale", "refresh_token": "stale-refresh"})

    service.client = SimpleNamespace(post=refresh)
    with pytest.raises(YouTubeReconnectRequired):
        await service._ensure_access_token("owner")
    assert await stored_credentials(service) == (channel, "new", "new-refresh")
    assert service.get_youtube_state("owner").reauth_required


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["invalid_client", "unauthorized_client"])
@pytest.mark.parametrize("status", [400, 401])
async def test_client_configuration_error_does_not_revoke_owner(linked_service, reason, status, monkeypatch):
    service = linked_service
    service.connections["owner"].expires_at = datetime.now(UTC).isoformat()
    service.client = SimpleNamespace(post=AsyncMock(return_value=google_response(status, {"error": reason})))
    monkeypatch.setattr(youtube_router, "get_bot", lambda: SimpleNamespace(services=SimpleNamespace(live_chat=service)))
    response = await youtube_router.youtube_authorization_status(SimpleNamespace(session={auth.CHANNEL_USER_ID_KEY: "owner"}))
    assert response.status_code == 503
    service.active_youtube_chat_ids["owner"] = "chat"
    with pytest.raises(ValueError, match="administrator"):
        await service.send_youtube_message("owner", "hello")
    assert not service.get_youtube_state("owner").reauth_required
    service.started = True
    monkeypatch.setattr("bot.services.channels.live_chat.asyncio.sleep", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await service._watch_youtube("owner")
    assert not service.get_youtube_state("owner").reauth_required
    assert await stored_credentials(service) == ("yt", "access", "refresh")


@pytest.mark.asyncio
@pytest.mark.parametrize("inflight", [True, False])
async def test_channel_mismatch_blocks_watcher_reads_and_sends_until_relink(linked_service, monkeypatch, inflight):
    service = linked_service
    service.started = True
    started, release = asyncio.Event(), asyncio.Event()

    async def discover(*args, **kwargs):
        started.set()
        await release.wait()
        return google_response(200, {"items": [{"snippet": {"channelId": "yt", "liveChatId": "chat"}}]})

    service.client = SimpleNamespace(get=AsyncMock(side_effect=discover), post=AsyncMock())
    service._stream_live_chat = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr("bot.services.channels.live_chat.fetch_youtube_channel",
                        AsyncMock(return_value=YouTubeChannel("other", "Other")))
    if inflight:
        service.start_youtube_for_twitch_stream("owner")
        await asyncio.wait_for(started.wait(), 2)
    assert await service.check_youtube_authorization("owner")
    service.start_youtube_for_twitch_stream("owner")
    release.set()
    watcher = service.tasks.get("owner")
    if watcher:
        await asyncio.wait_for(asyncio.gather(watcher, return_exceptions=True), 2)
    service._stream_live_chat.assert_not_awaited()
    assert service.client.get.await_count == int(inflight)
    service.active_youtube_chat_ids["owner"] = "stale"
    with pytest.raises(YouTubeReconnectRequired):
        await service.send_youtube_message("owner", "hello")
    with pytest.raises(YouTubeReconnectRequired):
        await service._find_active_live_chat("owner")
    service.client.post.assert_not_awaited()
    assert service.client.get.await_count == int(inflight)
    await service.stop_youtube_for_twitch_stream("owner")
    assert service.get_youtube_state("owner").status == "unavailable"
    await service.connect_youtube("owner", YouTubeChannel("yt", "Channel"),
        YouTubeTokenResponse("new", "new-refresh", "2099-01-01T00:00:00Z"))
    assert await service._find_active_live_chat("owner") == "chat"


@pytest.mark.asyncio
async def test_discovery_requires_linked_channel_id(linked_service):
    service = linked_service
    service._youtube_get = AsyncMock(return_value={"items": [
        {"snippet": {"liveChatId": "missing"}},
        {"snippet": {"channelId": "other", "liveChatId": "wrong"}},
        {"snippet": {"channelId": "yt", "liveChatId": "correct"}},
    ]})
    assert await service._find_active_live_chat("owner") == "correct"
    service._youtube_get.return_value["items"].pop()
    service.started = True
    service._stream_live_chat = AsyncMock(side_effect=asyncio.CancelledError)
    await asyncio.wait_for(service._watch_youtube("owner"), 2)
    assert service.get_youtube_state("owner").reauth_required
    service._stream_live_chat.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [True, False])
async def test_cancel_after_database_write_keeps_cache_in_sync(linked_service, disconnect):
    service = linked_service
    pool = service.db
    written, release = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def acquire():
        async with pool.acquire() as db:
            yield db
        written.set()
        await release.wait()

    service.db = SimpleNamespace(acquire=acquire)
    change = service.disconnect_youtube("owner") if disconnect else service.connect_youtube(
        "owner", YouTubeChannel("new", "New"), YouTubeTokenResponse("a", "r", "2099-01-01T00:00:00Z")
    )
    task = asyncio.create_task(change)
    await asyncio.wait_for(written.wait(), 2)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    expected = None if disconnect else ("new", "a", "r")
    assert await stored_credentials(service) == expected
    current = service.connections.get("owner")
    actual = (current.channel_id, current.access_token, current.refresh_token) if current else None
    assert actual == expected


@pytest.mark.asyncio
async def test_mismatch_while_refreshing_does_not_send_with_rotated_token(linked_service):
    service = linked_service
    service.connections["owner"].expires_at = datetime.now(UTC).isoformat()
    service.active_youtube_chat_ids["owner"] = "chat"

    async def refresh(*args, **kwargs):
        service.require_youtube_reauthorization("owner", "Reconnect YouTube.")
        return google_response(200, {"access_token": "renewed", "refresh_token": "rotated"})

    service.client = SimpleNamespace(post=AsyncMock(side_effect=refresh))
    with pytest.raises(YouTubeReconnectRequired):
        await service.send_youtube_message("owner", "hello")
    service.client.post.assert_awaited_once()
    assert await stored_credentials(service) == ("yt", "renewed", "rotated")
