from types import SimpleNamespace
from datetime import UTC, datetime, timedelta
from collections import defaultdict
from unittest.mock import AsyncMock

import pytest
from twitchio.models.eventsub_ import ChannelModerate

from bot.component_loader import GLOBAL_COMPONENTS
from bot.services.channels.live_chat import LiveChatService
from bot.shared.events.moderation import ModerationEvents
from config.settings import settings
from bot.shared.pending_raids import remember_raid


class ModerationServiceStub:

    def __init__(self, recorded: bool = True) -> None:
        self.recorded = recorded
        self.observations = []

    async def observe_external_ban(self, **observation) -> bool:
        self.observations.append(observation)
        return self.recorded


class StreamLogServiceStub:

    def __init__(self) -> None:
        self.entries = []

    def write(self, broadcaster_id: str, event_type: str, message: str) -> None:
        self.entries.append((broadcaster_id, event_type, message))


def create_ban_payload(moderator_id: str | None = None):
    return SimpleNamespace(
        action="ban",
        moderator=SimpleNamespace(id=moderator_id or settings.SERYBOT_USER_ID, name="sery_bot"),
        ban=SimpleNamespace(user=SimpleNamespace(id="user-1", name="spammer"), reason="Spam Detected."),
        broadcaster=SimpleNamespace(id="channel-1")
    )


def test_moderation_events_are_registered_globally() -> None:
    assert ModerationEvents in GLOBAL_COMPONENTS


@pytest.mark.asyncio
async def test_serybot_ban_is_recorded_and_written_to_stream_log(caplog) -> None:
    moderation = ModerationServiceStub()
    stream_logs = StreamLogServiceStub()
    bot = SimpleNamespace(services=SimpleNamespace(moderation=moderation, stream_logs=stream_logs))

    await ModerationEvents(bot).event_mod_action(create_ban_payload())

    assert moderation.observations == [{
        "broadcaster_id": "channel-1",
        "user_id": "user-1",
        "username": "spammer",
        "moderator_id": settings.SERYBOT_USER_ID,
        "moderator_name": "sery_bot",
        "reason": "Spam Detected.",
        "source": "serybot",
        "banned_at": None
    }]
    assert stream_logs.entries == [("channel-1", "MODERATION", "Recorded SeryBot account evidence for spammer (user-1) | Reason: Spam Detected.")]
    assert "Observed SeryBot banning spammer" in caplog.text


@pytest.mark.asyncio
async def test_non_serybot_ban_is_ignored() -> None:
    moderation = ModerationServiceStub()
    stream_logs = StreamLogServiceStub()
    bot = SimpleNamespace(services=SimpleNamespace(moderation=moderation, stream_logs=stream_logs))

    await ModerationEvents(bot).event_mod_action(create_ban_payload(moderator_id="different-moderator"))

    assert moderation.observations == []
    assert stream_logs.entries == []


@pytest.mark.asyncio
async def test_native_twitch_raid_and_unraid_update_popup_without_resetting_countdown():
    bot = SimpleNamespace(services=SimpleNamespace(broadcasters=SimpleNamespace(
        get_broadcasters=lambda: {"1": SimpleNamespace(viewer_count=8)})))
    events = ModerationEvents(bot)
    target = SimpleNamespace(id="2", name="target", display_name="Target")
    created = datetime.now(UTC)
    payload = SimpleNamespace(action="raid", broadcaster=SimpleNamespace(id="1"),
                              raid=SimpleNamespace(user=target), timestamp=created)
    await events.event_mod_action(payload)
    pending = bot._dashboard_pending_raids["1"]
    assert pending["target_id"] == "2"
    assert pending["viewer_count"] == 8
    assert pending["expires_at"] == created.timestamp() + 90
    payload.timestamp = created + timedelta(seconds=2)
    await events.event_mod_action(payload)
    assert bot._dashboard_pending_raids["1"] is pending
    # The browser/API path arriving after the event also shares the same timer.
    assert remember_raid(bot, "1", target, created) is pending
    payload.action = "unraid"
    payload.unraid = SimpleNamespace(id="3")
    await events.event_mod_action(payload)
    assert bot._dashboard_pending_raids["1"] is pending
    payload.unraid.id = "2"
    await events.event_mod_action(payload)
    assert not bot._dashboard_pending_raids


@pytest.mark.asyncio
async def test_native_raid_for_unconnected_channel_is_ignored():
    bot = SimpleNamespace(services=SimpleNamespace(broadcasters=SimpleNamespace(get_broadcasters=lambda: {})))
    await ModerationEvents(bot).event_mod_action(SimpleNamespace(action="raid", broadcaster=SimpleNamespace(id="other")))
    assert not hasattr(bot, "_dashboard_pending_raids")


@pytest.mark.asyncio
async def test_shared_chat_raid_does_not_create_a_raid_in_the_wrong_channel():
    bot = SimpleNamespace(services=SimpleNamespace(broadcasters=SimpleNamespace(
        get_broadcasters=lambda: {"1": object()})))
    await ModerationEvents(bot).event_mod_action(SimpleNamespace(
        action="raid", broadcaster=SimpleNamespace(id="1"), source_broadcaster=SimpleNamespace(id="other"),
        raid=SimpleNamespace(user=SimpleNamespace(id="2", name="target"))))
    assert not hasattr(bot, "_dashboard_pending_raids")


@pytest.mark.asyncio
@pytest.mark.parametrize("source_id", [None, "", "1"])
async def test_actual_twitchio_raid_payload_accepts_empty_source_channel(source_id, caplog):
    bot = SimpleNamespace(services=SimpleNamespace(broadcasters=SimpleNamespace(
        get_broadcasters=lambda: {"1": SimpleNamespace(viewer_count=8)})))
    data = defaultdict(lambda: None, action="raid", broadcaster_user_id="1",
                       broadcaster_user_login="sender", broadcaster_user_name="Sender",
                       source_broadcaster_user_id=source_id,
                       moderator_user_id="1", moderator_user_login="sender", moderator_user_name="Sender",
                       raid={"user_id": "2", "user_login": "target", "user_name": "Target", "viewer_count": 8})
    payload = ChannelModerate(data, http=None)
    with caplog.at_level("INFO", logger="RatBoomBot"):
        await ModerationEvents(bot).event_mod_action(payload)
    assert bot._dashboard_pending_raids["1"]["login"] == "target"
    assert "Pending raid recorded" in caplog.text


@pytest.mark.parametrize(("action", "label"), [("vip", "VIP"), ("unvip", "Unvip"), ("mod", "Mod"), ("unmod", "Unmod")])
def test_role_change_targets_reach_dashboard_moderation(action, label):
    live_chat = LiveChatService(None)
    user = {"user_id": "2", "user_login": "viewer", "user_name": "Display Name"}
    data = defaultdict(lambda: None, action=action, broadcaster_user_id="1",
                       broadcaster_user_login="sender", broadcaster_user_name="Sender",
                       moderator_user_id="1", moderator_user_login="sender", moderator_user_name="Sender")
    data[action] = user
    payload = ChannelModerate(data, http=None)
    live_chat.record_mod_action(payload)
    entry, = live_chat.get_moderation_activity("1")["mod_actions"]
    assert entry["action"] == label
    assert entry["target"] == "Display Name (viewer)"
    assert entry["target_login"] == "viewer"


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup_fails", [False, True])
async def test_native_raid_loads_profile_picture_without_losing_raid_on_lookup_failure(lookup_fails):
    target = SimpleNamespace(id="2", name="target", display_name="Target")
    image = "https://static-cdn.jtvnw.net/jtv_user_pictures/target.png"
    full_target = SimpleNamespace(**vars(target), profile_image=SimpleNamespace(url=image))
    bot = SimpleNamespace(services=SimpleNamespace(broadcasters=SimpleNamespace(
        get_broadcasters=lambda: {"1": SimpleNamespace(viewer_count=8)})),
        fetch_user=AsyncMock(return_value=full_target, side_effect=RuntimeError("unavailable") if lookup_fails else None))
    created = datetime.now(UTC)
    pending = remember_raid(bot, "1", target, created)
    payload = SimpleNamespace(action="raid", broadcaster=SimpleNamespace(id="1"),
                              raid=SimpleNamespace(user=target), timestamp=created)
    await ModerationEvents(bot).event_mod_action(payload)
    bot.fetch_user.assert_awaited_once_with(id="2")
    assert bot._dashboard_pending_raids["1"] is pending
    assert pending["created_at"] == created.isoformat()
    assert pending["profile_image_url"] == ("" if lookup_fails else image)
    if not lookup_fails:
        await ModerationEvents(bot).event_mod_action(payload)
        bot.fetch_user.assert_awaited_once()


@pytest.mark.asyncio
async def test_automod_replay_resolution_before_hold_and_channel_isolation():
    live = LiveChatService(None)
    events = ModerationEvents(SimpleNamespace(services=SimpleNamespace(live_chat=live)))
    held = SimpleNamespace(broadcaster=SimpleNamespace(id="1"), user=SimpleNamespace(name="viewer"),
                           held_at=datetime.now(UTC), message_id="abc", text="held")
    await events.event_automod_message_hold(held)
    await events.event_automod_message_update(held)
    await events.event_automod_message_hold(held)
    held.message_id = "def"
    await events.event_automod_message_update(held)
    await events.event_automod_message_hold(held)
    assert live.get_moderation_activity("1")["automod"] == []
    held.broadcaster.id = "2"
    await events.event_automod_message_hold(held)
    await events.event_automod_message_hold(held)
    assert [row["id"] for row in live.get_moderation_activity("2")["automod"]] == ["def"]


@pytest.mark.asyncio
async def test_automod_limits_replay_and_discards_expired_holds(monkeypatch):
    now = datetime.now(UTC)
    clock = SimpleNamespace(now=lambda zone: now)
    monkeypatch.setattr("bot.services.channels.live_chat.datetime", clock)
    live = LiveChatService(None)
    events = ModerationEvents(SimpleNamespace(services=SimpleNamespace(live_chat=live)))
    held = SimpleNamespace(broadcaster=SimpleNamespace(id="1"), user=SimpleNamespace(name="viewer"),
                           held_at=now - timedelta(days=1), text="held")
    for i in range(5000):
        held.message_id = str(i)
        await events.event_automod_message_hold(held)
    assert live.get_moderation_activity("1")["automod"] == []
    held.held_at = now
    for i in range(5000):
        held.message_id = str(i)
        await events.event_automod_message_hold(held)
    assert len(live.get_moderation_activity("1")["automod"]) == live.AUTOMOD_PENDING_LIMIT
    assert "4999" in live.automod_messages["1"]
    for i in range(5000):
        held.message_id = str(i)
        await events.event_automod_message_update(held)
    assert len(live._resolved_automod["1"]) <= live.AUTOMOD_RESOLVED_LIMIT
    await events.event_automod_message_hold(held)
    assert live.get_moderation_activity("1")["automod"] == []
    held.message_id = "pending"
    held.held_at = now + timedelta(days=1)  # clock skew cannot keep a message forever
    await events.event_automod_message_hold(held)
    assert len(live.get_moderation_activity("1")["automod"]) == 1
    now += live.AUTOMOD_RETENTION
    assert live.get_moderation_activity("1")["automod"] == []
    assert not live._resolved_automod
