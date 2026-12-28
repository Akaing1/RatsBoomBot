import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.services.channels.live_chat import LiveChatService, YouTubeConnection


@pytest.mark.asyncio
async def test_stream_stop_during_failed_refresh_does_not_retry_or_orphan_watcher():
    service = LiveChatService(None)
    service.started = True
    service.connections["owner"] = YouTubeConnection(
        "owner", "yt", "Channel", "access", "refresh", "2000-01-01T00:00:00Z"
    )
    refreshing = asyncio.Event()
    fail_refresh = asyncio.Event()

    async def refresh(*args, **kwargs):
        refreshing.set()
        await fail_refresh.wait()
        raise TimeoutError("simulated token endpoint timeout")

    service.client = SimpleNamespace(post=AsyncMock(side_effect=refresh))
    service._start_watcher("owner")
    watcher = service.tasks["owner"]
    await asyncio.wait_for(refreshing.wait(), timeout=2)

    # Stop cancels the watcher before yielding to gather. Release the refresh
    # only once that cancellation is pending, so it fails while being drained.
    asyncio.get_running_loop().call_soon(fail_refresh.set)
    async with asyncio.timeout(2):
        await service.stop_youtube_for_twitch_stream("owner")

    assert watcher.cancelled()
    assert "owner" not in service.tasks
    assert not service.youtube_refresh_locks["owner"].locked()
    service.client.post.assert_awaited_once()
