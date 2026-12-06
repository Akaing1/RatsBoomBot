from datetime import UTC, datetime
from types import SimpleNamespace

import asqlite
import pytest
from unittest.mock import AsyncMock, Mock

from bot.services.channels.live_chat import LiveChatService, UnifiedChatMessage
from bot.shared.events.community import CommunityEvents
from bot.shared.events.raids import RaidEvents
from storage.migration_runner import run_migrations
from web.channel.routers.dashboard import get_redemption_dashboard_data


@pytest.mark.asyncio
async def test_stream_events_restore_in_separate_dashboard_feed(tmp_path, monkeypatch):
    monkeypatch.setattr("bot.shared.events.raids.automatic_shoutout", AsyncMock())
    async with asqlite.create_pool(str(tmp_path / "community.db")) as db:
        await run_migrations(db)
        service = LiveChatService(db)
        await service.setup()
        owner = SimpleNamespace(id="1", name="owner")
        services = SimpleNamespace(
            db=db, live_chat=service, stream_logs=Mock(), features=SimpleNamespace(is_enabled=lambda *_: False),
            broadcasters=SimpleNamespace(get_broadcasters=lambda: {"1": owner}),
            redeems=SimpleNamespace(get_dashboard_activity=AsyncMock(return_value={
                "redemptions": [{"username": "viewer", "redeemed_at": "2026-01-02T00:00:00+00:00"}],
            })),
        )
        bot = SimpleNamespace(services=services)
        follower = SimpleNamespace(id="2", name="viewer", display_name="Viewer")
        follow = SimpleNamespace(broadcaster=owner, user=follower, followed_at=datetime(2026, 1, 1, tzinfo=UTC))
        await CommunityEvents(bot).event_follow(follow)
        await CommunityEvents(bot).event_follow(follow)
        raids = RaidEvents(bot)
        await raids.handle_raid(SimpleNamespace(from_broadcaster=follower, to_broadcaster=owner, viewer_count=7))
        await raids.handle_raid(SimpleNamespace(from_broadcaster=owner, to_broadcaster=follower, viewer_count=10))
        chat = {"broadcaster": owner, "chatter": follower, "text": "", "timestamp": datetime(2026, 1, 3, tzinfo=UTC)}
        for kind in ("sub", "resub", "sub_gift", "community_sub_gift"):
            notice = SimpleNamespace(**chat, id=kind, notice_type=kind,
                                     system_message="Viewer subscribed at Tier 1." if kind == "sub" else "")
            service.publish_twitch_notification(notice)
            service.publish_twitch_notification(notice)
        service.publish_twitch_notification(SimpleNamespace(**chat, id="bundled", notice_type="sub_gift",
            sub_gift=SimpleNamespace(community_gift_id="batch")))
        service.publish_twitch(SimpleNamespace(**chat, id="cheer", cheer=SimpleNamespace(bits=100)))
        service.publish_twitch(SimpleNamespace(**chat, id="shared-cheer", cheer=SimpleNamespace(bits=500),
            source_broadcaster=SimpleNamespace(id="3", name="other")))
        service.publish("1", UnifiedChatMessage(id="command", platform="twitch", kind="command",
            username="viewer", display_name="Viewer", message="!points", timestamp="2026-01-02T12:00:00+00:00"))
        await service.activity_history.flush()

        restored = LiveChatService(db)
        await restored.setup()
        services.live_chat = restored
        activity = await get_redemption_dashboard_data(services, "1")
        assert [entry["kind"] for entry in activity["feed"]] == ["redemption"]
        events = activity["community_events"]
        assert [entry["kind"] for entry in events] == ["raid", "sub", "resub", "sub_gift", "community_sub_gift", "bits", "follow"]
        assert events[0]["viewer_count"] == 7
        assert events[0]["event_text"] == "Viewer raided with 7 viewers."
        assert events[1]["event_text"] == "Viewer subscribed at Tier 1."
        assert events[-2]["label"] == "100 Bits"
        assert events[-2]["event_text"] == "Viewer cheered 100 Bits."
        assert events[-1]["user_label"] == "Viewer"
        assert [entry["kind"] for entry in activity["all_events"]] == [
            "raid", "sub", "resub", "sub_gift", "community_sub_gift", "bits", "command", "redemption", "follow",
        ]
        assert activity["all_events"][6]["detail"] == "!points"
        assert activity["all_events"][6]["chat_message"] == restored.history("1", "commands")[0]
        assert restored.get_community_activity("2") == []
        combined = await get_redemption_dashboard_data(services, "1", combined_only=True)
        assert set(combined) == {"all_events", "mod_actions", "automod"}
        assert combined["all_events"] == activity["all_events"]


@pytest.mark.asyncio
async def test_commands_and_moderation_restore_without_busy_chat_or_cross_channel_leaks(tmp_path):
    async with asqlite.create_pool(str(tmp_path / 'activity.db')) as db:
        await run_migrations(db)
        service = LiveChatService(db)
        await service.setup()
        command = UnifiedChatMessage(id='command', platform='twitch', kind='command', username='viewer',
                                     display_name='Viewer', message='!points', timestamp=datetime.now(UTC).isoformat())
        service.publish('1', command)
        for index in range(300):
            service.publish('1', UnifiedChatMessage(id=str(index), platform='twitch', kind='chat', username='viewer',
                display_name='Viewer', message='hello', timestamp=command.timestamp))
        service.record_mod_action(SimpleNamespace(broadcaster=SimpleNamespace(id='1'), action='clear', moderator=None))
        await service.activity_history.flush()
        assert service.history('1', 'commands')[0]['message'] == '!points'
        restored = LiveChatService(db)
        await restored.setup()
        assert restored.history('1', 'commands') == service.history('1', 'commands')
        assert restored.publish('1', command) is False
        assert restored.get_moderation_activity('1')['mod_actions'] == service.get_moderation_activity('1')['mod_actions']
        assert restored.history('2', 'commands') == []
        assert restored.get_moderation_activity('2')['mod_actions'] == []
        await restored.remove_message('1', 'command')
        await restored.activity_history.flush()
        changed = restored.activity_history.changed = Mock(wraps=restored.activity_history.changed)
        await restored.remove_message('1', 'ordinary-chat')
        restored.clear_chat('1')
        changed.assert_not_called()
        again = LiveChatService(db)
        await again.setup()
        assert again.history('1', 'commands') == []


@pytest.mark.asyncio
async def test_activity_history_is_bounded_and_explicit_clear_is_persisted(tmp_path):
    async with asqlite.create_pool(str(tmp_path / 'bounded.db')) as db:
        await run_migrations(db)
        service = LiveChatService(db)
        await service.setup()
        for index in range(110):
            service.publish('1', UnifiedChatMessage(id=str(index), platform='twitch', kind='command', username='viewer',
                display_name='Viewer', message='!points', timestamp=datetime.now(UTC).isoformat()))
        assert len(service.history('1', 'commands')) == 100
        assert service.history('1', 'commands')[0]['id'] == '10'
        service.clear_chat('1')
        await service.activity_history.flush()
        restored = LiveChatService(db)
        await restored.setup()
        assert restored.history('1', 'commands') == []
