from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import grpc
import pytest

from bot.services.channels import live_chat, youtube_live_chat_pb2 as wire
from bot.services.channels.live_chat import LiveChatService, YouTubeConnection


def connected():
    service = LiveChatService(None)
    service.started = True
    service.connections["owner"] = YouTubeConnection(
        "owner", "youtube-id", "Channel", "access", "refresh", "2099-01-01T00:00:00Z")
    return service


@pytest.mark.asyncio
async def test_polling_tombstone_updates_subscriber_and_prevents_replay(monkeypatch):
    service = connected()
    queue = service.subscribe("owner")
    item = {"id": "shared", "snippet": {"displayMessage": "hello"}}
    service._publish_youtube_items("other", [item])
    service.active_youtube_chat_ids["owner"] = "chat"
    service._youtube_get = AsyncMock(side_effect=[
        {"items": [item], "nextPageToken": "cursor"},
        {"items": [item, {"id": "shared", "snippet": {"type": "tombstone"}}], "offlineAt": "ended"},
    ])

    async def pause(interval):
        assert service.get_youtube_delivery_state("owner")["receiving"]
        assert not queue.get_nowait().deleted

    monkeypatch.setattr(live_chat.asyncio, "sleep", pause)
    assert await service._poll_live_chat("owner", "chat")
    assert queue.get_nowait().deleted
    assert queue.empty()
    assert not service.history("owner")
    assert service.history("other")[0]["message"] == "hello"


@pytest.mark.asyncio
async def test_stream_waits_for_response_resets_on_deadline_and_applies_wire_deletion(monkeypatch):
    service = connected()
    service._find_active_live_chat = AsyncMock(return_value="chat")
    queue = service.subscribe("owner")
    attempts = []

    async def events(*args, **kwargs):
        attempts.append(1)
        assert not service.get_youtube_delivery_state("owner")["receiving"]
        if len(attempts) == 1:
            yield wire.LiveChatMessageListResponse()
            assert service.get_youtube_delivery_state("owner")["receiving"]
            item = wire.LiveChatMessage(id="sample")
            item.snippet.display_message = "hello"
            yield wire.LiveChatMessageListResponse(items=[item])
            assert not queue.get_nowait().deleted
            raise grpc.aio.AioRpcError(grpc.StatusCode.DEADLINE_EXCEEDED)
        item = wire.LiveChatMessage(id="sample")
        # Google stream_list.proto snippet field 1, enum TOMBSTONE = 2.
        item.snippet.ParseFromString(b"\x08\x02")
        yield wire.LiveChatMessageListResponse(items=[item], offline_at="ended")

    async def pause(interval):
        assert not service.get_youtube_delivery_state("owner")["receiving"]
        if len(attempts) != 1 or interval != 1:
            service.started = False

    channel = MagicMock()
    channel.__aenter__.return_value = MagicMock()
    channel.__aenter__.return_value.unary_stream.return_value = events
    monkeypatch.setattr(live_chat.grpc.aio, "secure_channel", lambda *args: channel)
    monkeypatch.setattr(live_chat.asyncio, "sleep", pause)
    await service._watch_youtube("owner")
    assert queue.get_nowait().deleted
    assert not service.history("owner")


@pytest.mark.parametrize("month,day", [(3, 8), (11, 1)])
def test_quota_reset_tracks_pacific_midnight_across_dst(monkeypatch, month, day):
    pacific = ZoneInfo("America/Los_Angeles")
    now = datetime(2026, month, day, 0, 30, tzinfo=pacific)
    clock = MagicMock()
    clock.now.return_value = now
    monkeypatch.setattr(live_chat, "datetime", clock)
    delay = LiveChatService._seconds_until_youtube_quota_reset()
    wake = (now.astimezone(UTC) + timedelta(seconds=delay)).astimezone(pacific)
    assert wake == datetime(2026, month, day + 1, 0, 1, tzinfo=pacific)
