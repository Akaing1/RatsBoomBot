from types import SimpleNamespace
from unittest.mock import AsyncMock

import asqlite
import pytest

from bot.services.channels.broadcaster import BroadcasterService
from storage.stream_categories import recent_stream_categories, record_stream_category


@pytest.mark.asyncio
async def test_live_category_history_counts_distinct_streams_and_preserves_recency(tmp_path, monkeypatch):
    def stream(stream_id, category):
        return SimpleNamespace(id=stream_id, game_id=category, game_name=f"Game {category}")

    observations = [
        (0, stream("s1", "wrong")), (298, stream("s1", "wrong")),
        (299, stream("s1", "a")), (599, stream("s1", "a")),
        (600, stream("s1", "b")), (900, stream("s1", "b")),
        (901, stream("s1", "a")), (1201, stream("s1", "a")),
        (1202, None), (1203, stream("s2", "a")), (1502, stream("s2", "a")),
        (1503, stream("s2", "a")), (1508, stream("s2", "a")),
    ]
    fetch_stream = AsyncMock()
    bot = SimpleNamespace(fetch_users=AsyncMock(return_value=[]),
                          create_partialuser=lambda _: SimpleNamespace(fetch_stream=fetch_stream))
    db_path = str(tmp_path / "categories.db")
    async with asqlite.create_pool(db_path) as db:
        service = BroadcasterService(bot, ["1"], db=db)
        await service.setup()
        clock = SimpleNamespace(now=0, monotonic=lambda: clock.now, time=lambda: clock.now)
        monkeypatch.setattr("bot.services.channels.broadcaster.time", clock)
        for now, observed_stream in observations:
            clock.now = now
            fetch_stream.return_value = observed_stream
            await service.refresh_live_statuses()
            if now == 298:
                assert await recent_stream_categories(db, "1") == []
            if now == 1502:
                recent = await recent_stream_categories(db, "1")
                assert [(entry["id"], entry["stream_count"]) for entry in recent] == [("a", 1), ("b", 1)]
        assert [entry["id"] for entry in await recent_stream_categories(db, "1")] == ["a", "b"]
        await record_stream_category(db, "1", "s1", "a", "Old name", 1)
        for timestamp, category in enumerate("cdef", start=1510):
            await record_stream_category(db, "1", "s3", category, category, timestamp)
        await record_stream_category(db, "2", "s3", "g", "Unrelated", 20)

    async with asqlite.create_pool(db_path) as db:
        recent = await recent_stream_categories(db, "1")
        assert [entry["id"] for entry in recent] == list("fedca")
        assert recent[-1] == {"id": "a", "name": "Game a", "stream_count": 2, "last_streamed_at": 1503.0,
                              "in_latest_stream": 0}
        history = await recent_stream_categories(db, "1", limit=None)
        assert [entry["id"] for entry in history] == list("fedcab")
        assert [entry["id"] for entry in history if entry["in_latest_stream"]] == list("fedc")
    assert fetch_stream.await_count == len(observations)
