from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import asqlite
import pytest

from bot.shared.events.streams import StreamEvents
from storage.migrations.core.v096_stream_start_posts import migrate


@pytest.mark.asyncio
async def test_opening_messages_post_in_order_once_per_channel_and_stream(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "streams.db")) as db:
        async with db.acquire() as connection:
            await migrate(connection)
        send = AsyncMock()
        bot = SimpleNamespace(services=SimpleNamespace(db=db, chat_identity=SimpleNamespace(send_message=send)),
                              create_partialuser=Mock(side_effect=lambda channel: channel))
        for channel, stream in (("a", "1"), ("a", "1"), ("b", "1"), ("a", "2")):
            await StreamEvents(bot).post_opening_messages(channel, stream, "Welcome!\nToday's schedule")
        assert send.await_args_list == [
            call(channel, message) for channel in ("a", "b", "a") for message in ("Welcome!", "Today's schedule")
        ]
