import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asqlite
import httpx
import pytest

from bot.services.channels import live_chat, youtube_live_chat_pb2
from bot.services.channels.live_chat import LiveChatService, YouTubeBudgetPause, YouTubeReconnectRequired
from bot.services.channels.youtube_discovery import DAILY
from storage.migrations.core.v040_youtube_chat import migrate
from storage.migrations.core.v107_youtube_identity import migrate as migrate_identity
from web.shared.youtube_oauth import YouTubeChannel, YouTubeTokenResponse


NOW = int(datetime(2026, 9, 8, 14, tzinfo=UTC).timestamp())
TOKEN = YouTubeTokenResponse("access", "refresh", "2099-01-01T00:00:00Z")


def response(data, status=200):
    return httpx.Response(status, json=data, request=httpx.Request("GET", "https://example.invalid"))


@pytest.fixture
async def service(monkeypatch, tmp_path):
    monkeypatch.setattr(live_chat.settings, "YOUTUBE_CLIENT_ID", "test")
    monkeypatch.setattr(live_chat.settings, "YOUTUBE_CLIENT_SECRET", "test")
    monkeypatch.setattr(live_chat.settings, "YOUTUBE_REDIRECT_URI", "https://example.invalid")
    monkeypatch.setattr(live_chat.settings, "YOUTUBE_DISCOVERY_BUDGET_PATH", str(tmp_path / "usage.sqlite"))
    monkeypatch.setattr(live_chat, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: 0))
    async with asqlite.create_pool(str(tmp_path / "service.db")) as db:
        async with db.acquire() as conn:
            await migrate(conn)
            await migrate_identity(conn)
        service = LiveChatService(db)
        await service.connect_youtube("owner", YouTubeChannel("yt", "Test"), TOKEN)
        service._refresh_seventv_global_loop = AsyncMock()
        client = SimpleNamespace(get=AsyncMock(), post=AsyncMock(), aclose=AsyncMock())
        monkeypatch.setattr(live_chat.httpx, "AsyncClient", lambda **kwargs: client)
        await service.start()
        try:
            yield service
        finally:
            await service.stop()


async def test_idle_discovery_schedule_manual_wake_and_twitch_stop(service):
    waiting, attached = asyncio.Event(), asyncio.Event()
    calls = []
    schedule = lambda seconds: datetime.fromtimestamp(NOW + seconds, UTC).isoformat()

    async def get(url, params, headers):
        assert url.endswith("/liveBroadcasts")
        assert headers["Authorization"] == "Bearer access"
        calls.append(params["broadcastStatus"])
        if calls == ["active"]:
            return response({"items": []})
        if calls[-1] == "upcoming":
            return response({"items": [
                {"snippet": {"channelId": "other", "scheduledStartTime": schedule(320)}},
                {"snippet": {"channelId": "yt", "scheduledStartTime": "bad"}},
                {"snippet": {"channelId": "yt", "scheduledStartTime": schedule(400)}},
            ]})
        return response({"items": [{"snippet": {"channelId": "yt", "liveChatId": "chat"}}]})

    async def stream(owner, chat):
        assert (owner, chat) == ("owner", "chat")
        attached.set()
        await asyncio.Event().wait()

    wait = service._wait_youtube

    async def observe_wait(*args, **kwargs):
        waiting.set()
        await wait(*args, **kwargs)

    service._wait_youtube = observe_wait
    service.client.get.side_effect = get
    service._stream_live_chat = stream
    assert not service.tasks
    assert service.get_youtube_state("owner").discovery_available
    await service.set_youtube_discovery("owner", True, expected_channel_id="yt")
    await asyncio.wait_for(waiting.wait(), 3)
    budget = service.discovery_budget
    assert budget.due(service._youtube_owner("owner"), NOW) == NOW + 100
    assert calls == ["active", "upcoming"]
    checks = await asyncio.gather(*(service.recheck_youtube("owner") for _ in range(10)), return_exceptions=True)
    assert checks.count(None) == 1
    assert sum(isinstance(error, ValueError) for error in checks) == 9
    await asyncio.wait_for(attached.wait(), 3)
    assert calls == ["active", "upcoming", "active"]
    assert budget.usage(NOW) == (3, 3)
    watcher = service.tasks["owner"]
    service.start_youtube_for_twitch_stream("owner")
    await service.stop_youtube_for_twitch_stream("owner")
    assert service.tasks["owner"] is watcher and not watcher.done()
    assert service.active_youtube_chat_ids["owner"] == "chat"
    with pytest.raises(ValueError, match="attached"):
        await service.recheck_youtube("owner")
    await service.set_youtube_discovery("owner", False)
    assert watcher.done() and not service.active_youtube_chat_ids
    assert not service.get_youtube_state("owner").independent
    assert not budget.enabled(service._youtube_owner("owner"))


async def test_restart_opt_in_is_scoped_to_the_account_and_revoked_on_replacement(service):
    service._watch_youtube = AsyncMock()
    await service.set_youtube_discovery("owner", True)
    await service.stop()
    await service.start()
    assert service.get_youtube_state("owner").independent
    assert "owner" in service.tasks
    budget = service.discovery_budget
    previous = service._youtube_owner("owner")
    await service.connect_youtube("owner", YouTubeChannel("second", "Other"), TOKEN)
    assert not budget.enabled(previous)
    assert not service.get_youtube_state("owner").independent
    assert not service.tasks
    with pytest.raises(ValueError, match="changed"):
        await service.set_youtube_discovery("owner", True, expected_channel_id="yt")
    with pytest.raises(ValueError, match="changed"):
        await service.recheck_youtube("owner", expected_channel_id="yt")
    await service.set_youtube_discovery("owner", True, expected_channel_id="second")
    await service.disconnect_youtube("owner")
    assert not budget.enabled_owners()
    assert not service.get_youtube_state("owner").independent
    assert not service.tasks


async def test_disabling_while_discovering_cannot_attach_stale_result(service):
    started = asyncio.Event()

    async def get(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    service.client.get.side_effect = get
    service._stream_live_chat = AsyncMock()
    await service.set_youtube_discovery("owner", True)
    await asyncio.wait_for(started.wait(), 3)
    await asyncio.wait_for(service.set_youtube_discovery("owner", False), 3)
    service._stream_live_chat.assert_not_awaited()
    assert not service.tasks
    service.require_youtube_reauthorization("owner", "Reconnect YouTube.")
    with pytest.raises(YouTubeReconnectRequired):
        await service.set_youtube_discovery("owner", True)
    assert not service.discovery_budget.enabled_owners()


@pytest.mark.parametrize("operation,cost", [("active", 1), ("poll", 5), ("send", 20)])
async def test_legacy_retries_are_charged_once_per_request(service, operation, cost):
    budget = service.discovery_budget
    assert not service.get_youtube_state("owner").independent
    service._refresh_access_token_if_needed = AsyncMock(return_value=service.connections["owner"])
    mock = service.client.post if operation == "send" else service.client.get
    mock.side_effect = [response({}, 401), response({"id": "sent", "offlineAt": "ended"})]
    if operation == "active":
        assert await service._find_active_live_chat("owner") is None
    elif operation == "poll":
        assert await service._poll_live_chat("owner", "chat")
    else:
        service.active_youtube_chat_ids["owner"] = "chat"
        assert (await service.send_youtube_message("owner", "message"))["id"] == "sent"
    assert mock.await_count == 2
    assert budget.usage(NOW) == (2 * cost, 2 if operation == "active" else 0)


async def test_reconnect_charges_each_grpc_stream(service, monkeypatch):
    calls = []

    class Channel:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def unary_stream(self, *args, **kwargs):
            async def stream(*args, **kwargs):
                calls.append(kwargs)
                if len(calls) == 2:
                    yield youtube_live_chat_pb2.LiveChatMessageListResponse(offline_at="ended")
            return stream

    monkeypatch.setattr(live_chat.grpc.aio, "secure_channel", lambda *args: Channel())
    monkeypatch.setattr(live_chat.asyncio, "sleep", AsyncMock())
    assert await service._stream_live_chat("owner", "chat")
    assert len(calls) == 2
    assert service.discovery_budget.usage(NOW) == (10, 0)


async def test_provider_quota_error_stops_all_consumers_until_reset(service, monkeypatch):
    service.client.get.return_value = response({"error": {"errors": [{"reason": "quotaExceeded"}]}}, 403)
    with pytest.raises(httpx.HTTPStatusError):
        await service._find_active_live_chat("owner")
    assert service.discovery_budget.usage(NOW) == (DAILY, 1)
    service.active_youtube_chat_ids["owner"] = "chat"
    with pytest.raises(YouTubeBudgetPause):
        await service.send_youtube_message("owner", "message")
    lookup = AsyncMock()
    monkeypatch.setattr(live_chat, "fetch_youtube_channel", lookup)
    with pytest.raises(YouTubeBudgetPause):
        await service.check_youtube_authorization("owner")
    with pytest.raises(YouTubeBudgetPause):
        await service.reserve_youtube_lookup("new")
    with pytest.raises(YouTubeBudgetPause):
        await service._poll_live_chat("owner", "chat")
    service.client.post.assert_not_awaited()
    service.client.get.assert_awaited_once()
    lookup.assert_not_awaited()
    assert not service.get_youtube_state("owner").reauth_required


async def test_disabled_and_inaccessible_ledgers(service, monkeypatch, tmp_path):
    await service.stop()
    monkeypatch.setattr(live_chat.settings, "YOUTUBE_DISCOVERY_BUDGET_PATH", "")
    await service.start()
    assert not service.get_youtube_state("owner").discovery_available
    with pytest.raises(ValueError, match="unavailable"):
        await service.set_youtube_discovery("owner", True)
    await service.reserve_youtube_lookup("owner")
    await service.stop()
    monkeypatch.setattr(live_chat.settings, "YOUTUBE_DISCOVERY_BUDGET_PATH", str(tmp_path))
    await service.start()
    with pytest.raises(YouTubeBudgetPause):
        await service.reserve_youtube_lookup("owner")
    await service.disconnect_youtube("owner")
    assert not service.get_youtube_state("owner").connected


async def test_no_retry_when_send_would_exceed_daily_cap(service):
    service.active_youtube_chat_ids["owner"] = "chat"
    service._refresh_access_token_if_needed = AsyncMock(return_value=service.connections["owner"])
    service.client.post.return_value = response({}, 401)
    budget = service.discovery_budget
    with budget._transaction() as db:
        db.execute("INSERT INTO usage VALUES (?, ?, 0)", (budget._day(NOW), DAILY - 39))
    with pytest.raises(YouTubeBudgetPause, match="quota"):
        await service.send_youtube_message("owner", "message")
    service.client.post.assert_awaited_once()
    assert budget.usage(NOW) == (DAILY - 19, 0)


async def test_multiple_simultaneous_broadcasts_do_not_attach_arbitrarily(service):
    service.client.get.return_value = response({"items": [
        {"snippet": {"channelId": "yt", "liveChatId": "a"}},
        {"snippet": {"channelId": "yt", "liveChatId": "b"}},
    ]})
    service._stream_live_chat = AsyncMock()
    waiting = asyncio.Event()

    async def wait(*args, **kwargs):
        waiting.set()
        await asyncio.Event().wait()

    service._wait_youtube = wait
    await service.set_youtube_discovery("owner", True)
    await asyncio.wait_for(waiting.wait(), 3)
    assert "Multiple" in service.get_youtube_state("owner").detail
    assert not service.active_youtube_chat_ids
    service._stream_live_chat.assert_not_awaited()


async def test_old_ledger_cannot_restore_consent_after_relink(service, monkeypatch):
    service._watch_youtube = AsyncMock()
    await service.set_youtube_discovery("owner", True)
    old = service._youtube_owner("owner")
    path = live_chat.settings.YOUTUBE_DISCOVERY_BUDGET_PATH
    monkeypatch.setattr(live_chat.settings, "YOUTUBE_DISCOVERY_BUDGET_PATH", "")
    await service._start_youtube_budget()
    await service.disconnect_youtube("owner")
    await service.connect_youtube("owner", YouTubeChannel("yt", "Test"), TOKEN)
    assert service._youtube_owner("owner") != old
    monkeypatch.setattr(live_chat.settings, "YOUTUBE_DISCOVERY_BUDGET_PATH", path)
    await service._start_youtube_budget()
    assert not service.get_youtube_state("owner").independent


async def test_dashboard_refreshes_share_verified_identity(service, monkeypatch):
    fetch = AsyncMock(return_value=YouTubeChannel("yt", "Test"))
    monkeypatch.setattr(live_chat, "fetch_youtube_channel", fetch)
    await asyncio.gather(*(service.check_youtube_authorization("owner") for _ in range(20)))
    fetch.assert_awaited_once()
    assert service.discovery_budget.usage(NOW) == (1, 1)


async def test_cancelled_schedule_stops_accelerating_idle_checks(service):
    service._watch_youtube = AsyncMock()
    await service.set_youtube_discovery("owner", True)
    budget = service.discovery_budget
    key = service._youtube_owner("owner")
    budget.schedule(key, NOW + 120)
    service.client.get.return_value = response({"items": []})
    await service._youtube_upcoming("owner")
    permit = budget.reserve(key, "liveBroadcasts.list", NOW)
    assert budget.finish(permit, NOW, live=False) >= NOW + 300


async def test_partial_active_results_cannot_select_a_chat(service):
    service._watch_youtube = AsyncMock()
    await service.set_youtube_discovery("owner", True)
    service.client.get.return_value = response({
        "items": [{"snippet": {"channelId": "yt", "liveChatId": "first"}}],
        "nextPageToken": "more",
    })
    with pytest.raises(YouTubeBudgetPause):
        await service._find_active_live_chat("owner")
    assert not service.active_youtube_chat_ids


async def test_partial_upcoming_page_preserves_nearer_valid_hint(service):
    service._watch_youtube = AsyncMock()
    await service.set_youtube_discovery("owner", True)
    budget = service.discovery_budget
    key = service._youtube_owner("owner")
    budget.schedule(key, NOW + 120)
    service.client.get.return_value = response({
        "items": [{"snippet": {"channelId": "yt", "scheduledStartTime":
                               datetime.fromtimestamp(NOW + 7200, UTC).isoformat()}}],
        "nextPageToken": "more",
    })
    await service._youtube_upcoming("owner")
    permit = budget.reserve(key, "liveBroadcasts.list", NOW)
    assert budget.finish(permit, NOW, live=False) <= NOW + 144
