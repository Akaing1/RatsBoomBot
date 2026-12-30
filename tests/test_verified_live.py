import asyncio
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from bot.services.channels.live_chat import LiveChatService, YouTubeBudgetPause, YouTubeConnection
from bot.services.channels.youtube_discovery import DiscoveryBudget

from bot.services.stream.discord import DiscordStreams
from bot.services.stream.youtube_announcement import LiveBinding, verified_live
from config.settings import settings
from storage.migrations.core.v040_youtube_chat import migrate
from test_discord_settings import BASE, CSRF, app, connected, response


async def test_public_live_is_independent_bound_and_deduplicated(app, monkeypatch):
    entry = await connected(app)
    app.session.post.reset_mock()
    app.session.post.return_value = response({"id": "12"})
    link = LiveBinding("31", "UC" + "a"*22, "2025-01-01T00:00:00Z")
    async with app.db.acquire() as db:
        await migrate(db)
        await db.execute("INSERT INTO youtube_chat_connections VALUES ('31',?,'test','','','',?,'')",
                         (link.channel_id, link.connected_at))
    status = dict(lifeCycleStatus="live", privacyStatus="public")
    snippet = dict(actualStartTime="2025-02-01T00:00:00Z", channelId=link.channel_id, title="Live")
    item = dict(id="abcDEF_1234", snippet=snippet, status=status)

    async def run(binding=link, current=True, **changes):
        await verified_live(DiscordStreams("[]"), app.bot.services, binding, dict(item, **changes),
                            is_current=lambda: current)

    await run()
    app.session.post.assert_not_called()
    entry["events"]["youtube_live"] = dict(enabled=True, template="Live {video_url}")
    result = await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": entry["events"]})
    assert result.status_code == 200
    await run()
    app.session.post.assert_not_called()
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)
    await run(current=False)
    await run(replace(link, connected_at="2024-01-01T00:00:00Z"))
    await run(status=dict(status, privacyStatus="unlisted"))
    await run(status=dict(status, lifeCycleStatus="testing"))
    await run(snippet=dict(snippet, channelId="other"))
    await run(snippet=dict(snippet, actualEndTime="2025-02-01T02:00:00Z"))
    await run(snippet=dict(snippet, actualStartTime="2024-01-01T00:00:00Z"))
    app.session.post.assert_not_called()
    await asyncio.gather(*(run() for _ in range(8)))
    assert app.session.post.call_count == 1
    assert app.session.post.call_args.kwargs["json"]["content"] == "Live https://www.youtube.com/watch?v=abcDEF_1234"


@pytest.mark.parametrize("case", ["public", "disabled", "no_consent", "reconnect", "quota", "private", "revoked", "legacy", "rotated", "failed_budget", "delivery_error"])
async def test_discovery_watcher_to_mock_destination(app, monkeypatch, tmp_path, case):
    entry = await connected(app)
    if case != "no_consent":
        entry["events"]["youtube_live"] = dict(enabled=True, template="Live {video_url}")
        saved = await app.client.post(BASE + "/1/save", json={
            **CSRF, "revision": entry["revision"], "events": entry["events"],
        })
        assert saved.status_code == 200
    app.session.post.reset_mock()
    app.session.post.return_value = response({"id": "12"})
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", case != "disabled")
    owner = "31"
    link = YouTubeConnection(owner, "UC" + "a"*22, "Test", "", "", "", "2025-01-01T00:00:00Z")
    async with app.db.acquire() as db:
        await migrate(db)
        await db.execute("INSERT INTO youtube_chat_connections VALUES ('31',?,'test','','','',?,'')",
                         (link.channel_id, link.connected_at))
    app.bot.services.discord = DiscordStreams("[]")
    service = LiveChatService(app.db, bot=app.bot)
    service.started = True
    service.connections[owner] = link
    service._youtube_independent.add(owner)
    ledger = service.discovery_budget = DiscoveryBudget(tmp_path / "budget.sqlite")
    if case == "legacy":
        service._youtube_independent.clear()
    else:
        ledger.set_enabled(service._youtube_owner(owner), True)
    if case == "delivery_error":
        app.bot.services.discord._media = AsyncMock(side_effect=RuntimeError("synthetic"))
    item = dict(id="abcDEF_1234", snippet=dict(channelId=link.channel_id, liveChatId="chat",
                actualStartTime="2025-02-01T00:00:00Z", title="Synthetic"),
                status=dict(lifeCycleStatus="live", privacyStatus="private" if case == "private" else "public"))
    service._ensure_access_token = AsyncMock(return_value=link)
    result = httpx.Response(200, json={"items": [item]}, request=httpx.Request("GET", "https://example.invalid"))
    service.client = SimpleNamespace(get=AsyncMock(return_value=result))
    if case == "quota":
        ledger.quota_exceeded(int(time.time()))
        with pytest.raises(YouTubeBudgetPause):
            await service._find_active_live_chat(owner)
        service.client.get.assert_not_awaited()
        app.session.post.assert_not_called()
        return

    async def attach(channel, chat):
        if case == "reconnect":
            service.connections[owner] = replace(link, connected_at="2025-01-02T00:00:00Z")
        if case == "failed_budget":
            service._youtube_budget_failed = True
        if case == "rotated":
            service._youtube_generations[owner] = "replacement"
        if case == "revoked":
            service._youtube_independent.clear()
        task = service._youtube_announcements.get(owner)
        if task:
            await task
        raise asyncio.CancelledError

    service._stream_live_chat = AsyncMock(side_effect=attach)
    service._wait_youtube = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(service._watch_youtube(owner), timeout=5)
    service._stream_live_chat.assert_awaited_once_with(owner, "chat")
    service.client.get.assert_awaited_once()
    parts = service.client.get.await_args.kwargs["params"]["part"].split(",")
    assert ("status" in parts) == (case not in {"disabled", "legacy"})
    assert ledger.usage(int(time.time())) == (1, 1)
    if case == "delivery_error":
        app.bot.services.discord._media.assert_awaited_once()
    if case == "public":
        app.session.post.assert_called_once()
        assert app.session.post.call_args.kwargs["json"]["content"] == "Live https://www.youtube.com/watch?v=abcDEF_1234"
    else:
        app.session.post.assert_not_called()
