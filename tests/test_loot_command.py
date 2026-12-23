from types import SimpleNamespace

import pytest

from bot.profiles import ChannelProfile, FeatureDefaults, RaidBossConfig, activate_profile, clear_profiles
from bot.services.engagement.raid_boss import RaidAttackResult, RaidBossEvent
from bot.shared.commands.raid_boss import RaidBossCommands


class FakeLootService:

    async def get_latest_loot(self, broadcaster_id, user_id):
        return {
            "boss_name": "Striking Dummy",
            "contribution_points": 100,
            "final_hit_points": 1000,
            "bonus_points": 5000,
            "total_points": 6100,
            "items": ()
        }


class FakeContext:

    def __init__(self):
        self.broadcaster = SimpleNamespace(id="channel-1")
        self.chatter = SimpleNamespace(id="user-1", name="alice")
        self.replies = []

    async def reply(self, message):
        self.replies.append(message)

    async def send(self, message):
        self.replies.append(message)


@pytest.fixture(autouse=True)
def reset_profiles():
    clear_profiles()
    yield
    clear_profiles()


@pytest.mark.asyncio
async def test_loot_command_shows_latest_personal_raid_rewards() -> None:
    features = SimpleNamespace(is_enabled=lambda broadcaster_id, feature: True)
    bot = SimpleNamespace(services=SimpleNamespace(features=features, raid_bosses=FakeLootService()))
    profile = ChannelProfile(channel_name="channel", features=FeatureDefaults(points=True, raid_bosses=True), raid_bosses=RaidBossConfig(enabled=True))
    activate_profile("channel-1", profile)
    command = RaidBossCommands(bot)
    context = FakeContext()

    await command.loot.callback(command, context)

    assert context.replies == ["Your loot from Striking Dummy: 6,100 points | 1,000 final-hit bonus | 5,000 bonus loot points."]


@pytest.mark.asyncio
async def test_defeated_raid_uses_green_announcement() -> None:
    event = RaidBossEvent(1, "Striking Dummy", "melee", "tutorial", 10000, 100, 5000, "active", 2, 1)
    announcements = []

    class FakeCompletedRaidService:

        async def get_active_event(self, broadcaster_id):
            return event

        async def register_stream(self, broadcaster_id, stream_id):
            return event, 0

        async def attack(self, *args):
            return RaidAttackResult(100, 0, "Striking Dummy", None, False, True, reward=5000)

        async def send_announcement(self, broadcaster_id, message, color):
            announcements.append((broadcaster_id, message, color))

    features = SimpleNamespace(is_enabled=lambda broadcaster_id, feature: True)
    stream_logs = SimpleNamespace(active_sessions={"channel-1": SimpleNamespace(stream_id="stream-1")})
    bot = SimpleNamespace(services=SimpleNamespace(features=features, raid_bosses=FakeCompletedRaidService(), stream_logs=stream_logs))
    profile = ChannelProfile(channel_name="channel", features=FeatureDefaults(points=True, raid_bosses=True), raid_bosses=RaidBossConfig(enabled=True))
    activate_profile("channel-1", profile)
    command = RaidBossCommands(bot)
    context = FakeContext()

    await command.attack.callback(command, context)

    assert announcements == [("channel-1", "@alice dealt the final 100 damage and defeated Striking Dummy! 5,000 contribution points have been awarded by raid rank!", "green")]


@pytest.mark.asyncio
async def test_cleared_main_raid_uses_main_boss_wording() -> None:
    event = RaidBossEvent(1, "Magitek Gunship", "ranged", "main", 150000, 100, 150000, "active", 3, 1)
    announcements = []

    class FakeCompletedRaidService:

        async def get_active_event(self, broadcaster_id):
            return event

        async def register_stream(self, broadcaster_id, stream_id):
            return event, 0

        async def attack(self, *args):
            return RaidAttackResult(100, 0, "Magitek Gunship", None, False, True, reward=150000, boss_tier="main")

        async def send_announcement(self, broadcaster_id, message, color):
            announcements.append((broadcaster_id, message, color))

    features = SimpleNamespace(is_enabled=lambda broadcaster_id, feature: True)
    stream_logs = SimpleNamespace(active_sessions={"channel-1": SimpleNamespace(stream_id="stream-1")})
    bot = SimpleNamespace(services=SimpleNamespace(features=features, raid_bosses=FakeCompletedRaidService(), stream_logs=stream_logs))
    profile = ChannelProfile(channel_name="channel", features=FeatureDefaults(points=True, raid_bosses=True), raid_bosses=RaidBossConfig(enabled=True))
    activate_profile("channel-1", profile)
    command = RaidBossCommands(bot)
    context = FakeContext()

    await command.attack.callback(command, context)

    assert announcements == [("channel-1", "@alice dealt the final 100 damage and cleared the encounter with Magitek Gunship! 150,000 contribution points have been awarded by raid rank!", "green")]


@pytest.mark.asyncio
async def test_attack_after_completed_raid_reports_no_active_boss_without_zero_payout() -> None:
    class FakeCompletedRaidService:

        async def get_active_event(self, broadcaster_id):
            return None

        async def register_stream(self, broadcaster_id, stream_id):
            raise AssertionError("A completed raid must not be registered again.")

    features = SimpleNamespace(is_enabled=lambda broadcaster_id, feature: True)
    stream_logs = SimpleNamespace(active_sessions={"channel-1": SimpleNamespace(stream_id="stream-1")})
    bot = SimpleNamespace(services=SimpleNamespace(features=features, raid_bosses=FakeCompletedRaidService(), stream_logs=stream_logs))
    profile = ChannelProfile(channel_name="channel", features=FeatureDefaults(points=True, raid_bosses=True), raid_bosses=RaidBossConfig(enabled=True))
    activate_profile("channel-1", profile)
    command = RaidBossCommands(bot)
    context = FakeContext()

    await command.attack.callback(command, context)

    assert context.replies == ["There is no active boss."]


@pytest.mark.asyncio
async def test_sell_command_reports_item_value_and_new_balance() -> None:
    class FakeSellService:

        async def sell(self, broadcaster_id, user_id, username, weapon, config):
            return "sold:basic_sword:2500:7500"

    features = SimpleNamespace(is_enabled=lambda broadcaster_id, feature: True)
    bot = SimpleNamespace(services=SimpleNamespace(features=features, raid_bosses=FakeSellService()))
    profile = ChannelProfile(channel_name="channel", features=FeatureDefaults(points=True, raid_bosses=True), raid_bosses=RaidBossConfig(enabled=True))
    activate_profile("channel-1", profile)
    command = RaidBossCommands(bot)
    context = FakeContext()

    await command.sell.callback(command, context, weapon="basic sword")

    item_name = profile.raid_bosses.weapon_names.display("basic_sword")
    assert context.replies == [f"You sold {item_name} for 2,500 points. New balance: 7,500 points."]


@pytest.mark.asyncio
async def test_mimic_loot_reports_global_and_channel_rewards():
    class MimicService:
        async def get_latest_loot(self, broadcaster_id, user_id, *, mimic_only):
            assert mimic_only
            return dict(boss_name="Mistletoe Mimic", rank=12, total_points=100000,
                        global_pet_tickets=2, guaranteed_mythicals=1)

    features = SimpleNamespace(is_enabled=lambda broadcaster_id, feature: True)
    bot = SimpleNamespace(services=SimpleNamespace(features=features, raid_bosses=MimicService()))
    activate_profile("channel-1", ChannelProfile(channel_name="channel", features=FeatureDefaults(points=True, raid_bosses=True), raid_bosses=RaidBossConfig(enabled=True)))
    command = RaidBossCommands(bot)
    context = FakeContext()
    await command.loot.callback(command, context, encounter="mimic")
    assert "100,000 finale points here" in context.replies[0]
    assert "2 global pet tickets" in context.replies[0]
    assert "!raid inventory" in context.replies[0]
