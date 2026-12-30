import asyncio
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asqlite
import pytest

from bot.profiles import ChannelProfile, RaidBossConfig, RaidBossNames, activate_profile, clear_profiles, get_active_profile
from loyalty.service import PointsService
from bot.services.engagement.raid_boss import RaidBossEvent, RaidBossService
from storage.migration_runner import run_migrations


class FakeRaidChannel:

    def __init__(self, broadcaster_id, messages, announcements):
        self.id = broadcaster_id
        self.messages = messages
        self.announcements = announcements

    async def send_message(self, *, sender, message, reply_to_message_id=None):
        self.messages.append(message)

    async def send_announcement(self, *, moderator, message, color):
        self.announcements.append({"moderator": moderator, "message": message, "color": color})


class FakeRaidBot:

    def __init__(self):
        self.messages = []
        self.announcements = []
        self.user = SimpleNamespace(id="bot-1")
        self.services = SimpleNamespace(stream_logs=SimpleNamespace(active_sessions={}), chat_identity=FakeChatIdentity(self))

    def create_partialuser(self, broadcaster_id):
        return FakeRaidChannel(broadcaster_id, self.messages, self.announcements)


class FakeChatIdentity:

    def __init__(self, bot):
        self.bot = bot

    async def send_message(self, broadcaster, message):
        await broadcaster.send_message(sender=self.bot.user, message=message)

    async def send_announcement(self, broadcaster, message, color):
        await broadcaster.send_announcement(moderator=self.bot.user.id, message=message, color=color)


@pytest.fixture(autouse=True)
def disable_random_critical_hits(monkeypatch):
    monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: 1.0)


def build_config(**overrides) -> RaidBossConfig:
    values = {
        "enabled": True,
        "names": RaidBossNames(melee="Baron Nashor", ranged="Elder Dragon", magic="Atakhan"),
        "max_hp": 1000,
        "reward_pool": 1000,
        "final_hit_reward": 100,
        "base_damage_min": 100,
        "base_damage_max": 100,
        "weapon_cost": 200,
        "potion_cost": 300,
        "tutorial_enabled": False,
        "reward_points_per_hp": 1.0
    }
    values.update(overrides)
    return RaidBossConfig(**values)


def test_default_damage_is_balanced_for_larger_chats() -> None:
    config = RaidBossConfig()

    assert config.max_hp == 150000
    assert config.duration_streams == 5
    assert config.base_damage_min == 390
    assert config.base_damage_max == 430
    assert config.weapon_attack == 40
    assert config.weapon_durability == 15
    assert config.repair_cost == 1500
    assert config.weapon_cost == 5000
    assert config.potion_cost == 1500
    assert config.ancient_pact_cost == 750
    assert config.ancient_pact_ceiling_bonus == 200
    assert config.flag_bearer_cost == 5000
    assert config.flag_bearer_multiplier == 1.30
    assert config.flag_bearer_charges == 10
    assert config.lucky_dice_cost == 1000
    assert config.fools_card_cost == 500
    assert config.all_weapon_multiplier == 1.5
    assert config.refined_weapon_attack == 80
    assert config.masterwork_weapon_attack == 150
    assert config.overclocked_weapon_cost == 100000
    assert config.overclocked_weapon_attack == 150
    assert config.overclocked_weapon_durability == 25
    assert config.overclocked_repair_cost == 2500
    assert config.overdrive_chance == 0.50
    assert config.basic_weapon_drop_chance == 0.05
    assert config.top_contributor_unique_drop_chance == 0.03
    assert config.blessed_unique_drop_chance == 0.01
    assert config.blessed_unique_durability == 35
    assert config.blessed_unique_repair_cost == 5000
    assert config.unique_weapon_attack == 225
    assert config.potion_multiplier == 2.0
    assert config.critical_chance == 0.05
    assert config.critical_multiplier == 1.5


def test_default_mini_boss_balance_is_separate_from_main_bosses() -> None:
    config = RaidBossConfig()

    assert config.mini_duration_streams == 3
    assert config.mini_reward_pool == 25000
    assert config.mini_final_hit_reward == 1000
    assert config.main_boss_chance_after_three_minis == 0.25
    assert config.main_boss_chance_after_four_minis == 0.50
    assert config.main_boss_guaranteed_after_minis == 5


@pytest.mark.asyncio
async def test_scheduled_tutorial_warns_then_spawns_and_starts_reminders(tmp_path, monkeypatch) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        bot = FakeRaidBot()
        service = RaidBossService(bot=bot, db=database)
        await run_migrations(database)
        await service.setup()

        async def skip_deadline(target):
            return None

        monkeypatch.setattr(service, "_sleep_until", skip_deadline)

        scheduled = await service.schedule_spawn("channel-1", build_config(tutorial_enabled=True), "tutorial", "melee")
        spawn_task = service.spawn_tasks["channel-1"]
        await spawn_task
        event = await service.get_active_event("channel-1")

        assert scheduled is True
        assert event is not None
        assert event.boss_tier == "tutorial"
        assert bot.messages[0] == "A dangerous presence is approaching... Prepare for Boss Hunt in 10 minutes!"
        assert bot.announcements[0]["moderator"] == "bot-1"
        assert bot.announcements[0]["color"] == "orange"
        assert "has appeared" in bot.announcements[0]["message"]
        assert "channel-1" in service.reminder_tasks
        await service.stop()


@pytest.mark.asyncio
async def test_scheduled_spawn_restores_original_deadlines_after_restart(tmp_path, monkeypatch) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        await run_migrations(database)
        first_service = RaidBossService(bot=FakeRaidBot(), db=database)
        await first_service.schedule_spawn("channel-1", build_config(), stream_id="stream-1")
        original_schedule = await first_service._get_schedule("channel-1")
        original_task = first_service.spawn_tasks.pop("channel-1")
        original_task.cancel()
        await asyncio.gather(original_task, return_exceptions=True)

        restored = []
        restarted_service = RaidBossService(bot=FakeRaidBot(), db=database)

        async def capture_restore(broadcaster_id, config, boss_tier, boss_type, warning_at, spawn_at, warning_sent):
            restored.append((broadcaster_id, warning_at, spawn_at, warning_sent))

        monkeypatch.setattr(restarted_service, "_spawn_after_warning", capture_restore)
        await restarted_service.restore_session("channel-1", "stream-1", build_config())
        await restarted_service.spawn_tasks["channel-1"]

        assert len(restored) == 1
        assert restored[0][0] == "channel-1"
        assert restored[0][1].isoformat() == str(original_schedule["warning_at"])
        assert restored[0][2].isoformat() == str(original_schedule["spawn_at"])
        assert restored[0][3] is False


@pytest.mark.asyncio
async def test_reminder_deadline_and_chat_count_restore_after_restart(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        await run_migrations(database)
        first_service = RaidBossService(bot=FakeRaidBot(), db=database)
        await first_service.spawn("channel-1", "melee", build_config())
        await first_service.start_reminders("channel-1", "stream-1")

        for _ in range(7):
            await first_service.track_message(SimpleNamespace(broadcaster=SimpleNamespace(id="channel-1")))

        original_schedule = await first_service._get_schedule("channel-1")
        original_task = first_service.reminder_tasks.pop("channel-1")
        original_task.cancel()
        await asyncio.gather(original_task, return_exceptions=True)

        restarted_service = RaidBossService(bot=FakeRaidBot(), db=database)
        await restarted_service.start_reminders("channel-1", "stream-1")
        restored_schedule = await restarted_service._get_schedule("channel-1")

        assert restarted_service.reminder_message_counts["channel-1"] == 7
        assert str(restored_schedule["next_reminder_at"]) == str(original_schedule["next_reminder_at"])
        await restarted_service.stop()


@pytest.mark.asyncio
async def test_scheduled_boss_uses_names_changed_before_spawn(tmp_path, monkeypatch) -> None:
    original = build_config(names=RaidBossNames(melee="Old Name"))
    updated = build_config(names=RaidBossNames(melee="New Name"))
    activate_profile("channel-1", ChannelProfile(channel_name="test", raid_bosses=original))
    try:
        async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
            await run_migrations(database)
            service = RaidBossService(
                bot=FakeRaidBot(), db=database,
                config_provider=lambda broadcaster_id: get_active_profile(broadcaster_id).raid_bosses,
            )
            await service.setup()

            async def change_name_before_spawn(target):
                activate_profile("channel-1", ChannelProfile(channel_name="test", raid_bosses=updated))

            monkeypatch.setattr(service, "_sleep_until", change_name_before_spawn)
            await service.schedule_spawn("channel-1", original, "main", "melee")
            await service.spawn_tasks["channel-1"]
            assert (await service.get_active_event("channel-1")).boss_name == "New Name"
            await service.stop()
    finally:
        clear_profiles()


@pytest.mark.asyncio
async def test_automatic_boss_warns_at_20_minutes_and_spawns_at_30_minutes(tmp_path, monkeypatch) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        bot = FakeRaidBot()
        service = RaidBossService(bot=bot, db=database)
        await run_migrations(database)
        await service.setup()
        async with database.acquire() as connection:
            await connection.execute("INSERT INTO raid_boss_channel_state (broadcaster_id, tutorial_completed) VALUES (?, 1)", ("channel-1",))

        deadlines = []

        async def capture_deadline(target):
            deadlines.append(target)

        async def skip_reminders(broadcaster_id):
            return None

        monkeypatch.setattr(service, "_sleep_until", capture_deadline)
        monkeypatch.setattr(service, "start_reminders", skip_reminders)
        scheduled = await service.schedule_spawn("channel-1", build_config())
        spawn_task = service.spawn_tasks["channel-1"]
        await spawn_task

        assert scheduled is True
        assert len(deadlines) == 2
        assert (deadlines[1] - deadlines[0]).total_seconds() == 10 * 60
        assert "10 minutes" in bot.messages[0]
        assert "has appeared" in bot.announcements[0]["message"]
        await service.stop()


@pytest.mark.asyncio
async def test_active_raid_reminds_after_45_minutes_then_waits_60_minutes(tmp_path, monkeypatch) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        bot = FakeRaidBot()
        service = RaidBossService(bot=bot, db=database)
        await run_migrations(database)
        await service.setup()
        await service.spawn("channel-1", "melee", build_config())
        service.reminder_message_counts["channel-1"] = 20
        service.reminder_activity_events["channel-1"] = asyncio.Event()
        deadlines = []

        async def capture_deadline(target):
            deadlines.append(target)

            if len(deadlines) == 2:
                raise asyncio.CancelledError

        monkeypatch.setattr(service, "_sleep_until", capture_deadline)

        with pytest.raises(asyncio.CancelledError):
            await service._reminder_loop("channel-1")

        assert len(deadlines) == 2
        assert (deadlines[1] - deadlines[0]).total_seconds() == pytest.approx(60 * 60, abs=0.01)
        assert bot.messages == []
        assert len(bot.announcements) == 1
        assert bot.announcements[0]["color"] == "purple"
        assert bot.announcements[0]["message"].startswith("Boss Hunt reminder:")


@pytest.mark.asyncio
async def test_raid_reminder_waits_for_twenty_chat_messages(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        await run_migrations(database)
        service = RaidBossService(bot=None, db=database)
        service.reminder_tasks["channel-1"] = asyncio.current_task()
        service.reminder_message_counts["channel-1"] = 0
        service.reminder_activity_events["channel-1"] = asyncio.Event()
        wait_task = asyncio.create_task(service._wait_for_reminder_activity("channel-1"))

        for _ in range(19):
            await service.track_message(SimpleNamespace(broadcaster=SimpleNamespace(id="channel-1")))

        await asyncio.sleep(0)
        assert wait_task.done() is False

        await service.track_message(SimpleNamespace(broadcaster=SimpleNamespace(id="channel-1")))
        await wait_task

        assert service.reminder_message_counts["channel-1"] == 20


@pytest.mark.asyncio
async def test_raid_announcement_falls_back_to_bot_chat(monkeypatch) -> None:
    bot = FakeRaidBot()
    service = RaidBossService(bot=bot, db=None)

    async def reject_announcement(self, **kwargs):
        raise RuntimeError("Missing announcement authorization")

    monkeypatch.setattr(FakeRaidChannel, "send_announcement", reject_announcement)
    await service.send_announcement("channel-1", "A boss appeared!", "orange")

    assert bot.announcements == []
    assert bot.messages == ["A boss appeared!"]


@pytest.mark.asyncio
async def test_automatic_cycle_waits_for_tutorial_completion(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        await service.setup()

        event = await service.spawn_automatic("channel-1", build_config())

        assert event is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("consecutive_minis", "roll", "expected_tier", "next_count"), (
    (0, 0.0, "mini", 1),
    (2, 0.0, "mini", 3),
    (3, 0.24, "main", 0),
    (3, 0.25, "mini", 4),
    (4, 0.49, "main", 0),
    (4, 0.50, "mini", 5),
    (5, 1.0, "main", 0)
))
async def test_automatic_cycle_uses_main_boss_pity_chances(tmp_path, monkeypatch, consecutive_minis, roll, expected_tier, next_count) -> None:
    monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: roll)
    monkeypatch.setattr("bot.services.engagement.raid_boss.random.choice", lambda values: values[0])

    async with asqlite.create_pool(str(tmp_path / f"raid-{consecutive_minis}-{roll}.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        await service.setup()
        async with database.acquire() as connection:
            await connection.execute("INSERT INTO raid_boss_channel_state (broadcaster_id, tutorial_completed, consecutive_mini_bosses) VALUES (?, 1, ?)", ("channel-1", consecutive_minis))

        event = await service.spawn_automatic("channel-1", build_config())

        async with database.acquire() as connection:
            state = await connection.fetchone("SELECT consecutive_mini_bosses FROM raid_boss_channel_state WHERE broadcaster_id = ?", ("channel-1",))

        assert event is not None
        assert event.boss_tier == expected_tier
        assert state["consecutive_mini_bosses"] == next_count


def test_common_matching_weapon_supports_three_stream_mini_boss_clear() -> None:
    config = RaidBossConfig()
    minimum_matching_damage = config.base_damage_min + round(config.weapon_attack * config.weapon_multiplier)

    assert minimum_matching_damage * 20 * 3 >= 20000
    assert (config.base_damage_max + round(config.weapon_attack * config.weapon_multiplier)) * 50 * config.duration_streams < config.max_hp


def test_damage_multipliers_are_additive() -> None:
    assert RaidBossService.apply_damage_multipliers(100, (2.0, 1.25, 1.5)) == 275


def test_all_weapon_bonus_applies_to_every_boss_type() -> None:
    config = RaidBossConfig()

    for boss_type in ("melee", "ranged", "magic"):
        assert RaidBossService.weapon_bonus_multiplier("all", boss_type, config) == 1.5


@pytest.mark.asyncio
async def test_critical_hit_adds_fifty_percent_damage(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: 0.0)

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        await service.setup()
        config = build_config(max_hp=1000)
        await service.spawn("channel-1", "melee", config)

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)

        assert result.damage == 150
        assert result.critical_hit is True


@pytest.mark.asyncio
async def test_mini_boss_uses_tier_specific_name_balance_and_persisted_tier(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("rpg_minigame.service.random.choices", lambda population, **kwargs: [population[0]])

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        await service.setup()
        config = build_config(
            mini_names=RaidBossNames(melee="Behemoth", ranged="Magitek Gunship", magic="Ahriman"),
            mini_duration_streams=3,
            mini_reward_pool=25000,
            mini_final_hit_reward=1000
        )

        event = await service.spawn("channel-1", "melee", config, "mini")

        assert event is not None
        assert event.boss_name == "Behemoth"
        assert event.boss_tier == "mini"
        assert event.max_hp == 10000
        assert event.stream_limit == 3
        assert event.reward_pool == 10000


@pytest.mark.asyncio
async def test_main_boss_remains_the_default_spawn_tier(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        await service.setup()
        config = build_config(max_hp=150000, duration_streams=5, reward_pool=100000)

        event = await service.spawn("channel-1", "magic", config)

        assert event is not None
        assert event.boss_name == "Atakhan"
        assert event.boss_tier == "main"
        assert event.max_hp == 150000
        assert event.stream_limit == 5
        assert event.reward_pool == 150000


@pytest.mark.asyncio
async def test_attack_is_limited_once_per_viewer_per_stream(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config()
        await service.spawn("channel-1", "melee", config)

        first = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        duplicate = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        next_stream = await service.attack("channel-1", "stream-2", "user-1", "alice", config)

        assert first.damage == 100
        assert duplicate.error == "You already attacked during this stream."
        assert next_stream.damage == 100


@pytest.mark.asyncio
async def test_matching_weapon_and_power_potion_stack(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(max_hp=5000)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)

        assert await service.buy("channel-1", "user-1", "alice", "sword", config) == "purchased"
        assert await service.equip("channel-1", "user-1", "alice", "sword") is True
        assert await service.buy("channel-1", "user-1", "alice", "potion", config, "stream-1") == "purchased"

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        weapons, equipped, durability, potion_attacks = await service.get_inventory("channel-1", "user-1")

        async with database.acquire() as connection:
            saved_attack = await connection.fetchone("SELECT weapon, potion_used, critical_hit FROM raid_boss_attacks WHERE user_id = ?", ("user-1",))

        assert result.damage == 360
        assert result.weapon == "basic_sword"
        assert result.potion_used is True
        assert weapons == [("basic_sword", 1)]
        assert equipped == "basic_sword"
        assert durability == config.weapon_durability - 1
        assert potion_attacks["power"] == 2
        assert saved_attack["weapon"] == "basic_sword"
        assert saved_attack["potion_used"] == 1
        assert saved_attack["critical_hit"] == 0
        assert await points.get_points("channel-1", "user-1") == 1000


@pytest.mark.asyncio
async def test_basic_weapons_can_be_bought_with_case_insensitive_family_names(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(weapon_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)

        assert await service.buy("channel-1", "user-1", "alice", "SwOrD", config) == "purchased"
        assert await service.buy("channel-1", "user-1", "alice", "BOW", config) == "purchased"
        assert await service.buy("channel-1", "user-1", "alice", "ToMe", config) == "purchased"
        weapons, _, _, _ = await service.get_inventory("channel-1", "user-1")
        assert weapons == [("apprentice_tome", 1), ("basic_bow", 1), ("basic_sword", 1)]


@pytest.mark.asyncio
async def test_crafting_consumes_two_weapons_and_fees_then_auto_equips(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(weapon_cost=100, refined_crafting_cost=500, masterwork_crafting_cost=2500)
        await points.add_points("channel-1", "user-1", "alice", 5000)
        await service.buy("channel-1", "user-1", "alice", "sword", config)
        await service.buy("channel-1", "user-1", "alice", "sword", config)
        await service.equip("channel-1", "user-1", "alice", "sword")

        assert await service.craft("channel-1", "user-1", "alice", "sword", config) == "crafted:refined_sword"
        weapons, equipped, _, _ = await service.get_inventory("channel-1", "user-1")

        assert weapons == [("refined_sword", 1)]
        assert equipped == "refined_sword"
        assert await points.get_points("channel-1", "user-1") == 5300  # includes first craft reward


@pytest.mark.asyncio
async def test_equipped_weapon_can_be_unequipped_without_removing_inventory(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(weapon_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.buy("channel-1", "user-1", "alice", "sword", config)
        await service.equip("channel-1", "user-1", "alice", "sword")

        assert await service.unequip("channel-1", "user-1") is True
        weapons, equipped, durability, _ = await service.get_inventory("channel-1", "user-1")
        assert weapons == [("basic_sword", 1)]
        assert equipped is None
        assert durability == 0
        assert await service.unequip("channel-1", "user-1") is False


@pytest.mark.asyncio
async def test_family_crafting_prefers_highest_available_tier_and_is_case_insensitive(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(masterwork_crafting_cost=2500)
        await points.add_points("channel-1", "user-1", "alice", 5000)

        async with database.acquire() as connection:
            await connection.execute("INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES (?, ?, ?, 2, ?)", ("channel-1", "user-1", "refined_sword", config.weapon_durability))
            await connection.execute("INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES (?, ?, ?, 2, ?)", ("channel-1", "user-1", "basic_sword", config.weapon_durability))

        assert await service.craft("channel-1", "user-1", "alice", "SwOrD", config) == "crafted:masterwork_sword"
        weapons, _, _, _ = await service.get_inventory("channel-1", "user-1")
        assert ("masterwork_sword", 1) in weapons
        assert ("refined_sword", 2) not in weapons
        assert ("basic_sword", 2) in weapons


@pytest.mark.asyncio
async def test_tome_crafting_ignores_invisible_unicode_and_refined_alias_equips_result(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(refined_crafting_cost=500)
        await points.add_points("channel-1", "user-1", "alice", 5000)

        async with database.acquire() as connection:
            await connection.execute(
                "INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES (?, ?, ?, 4, ?)",
                ("channel-1", "user-1", "apprentice_tome", config.weapon_durability)
            )

        assert await service.craft("channel-1", "user-1", "alice", "tome\u200b", config) == "crafted:enchanted_tome"
        assert await service.craft("channel-1", "user-1", "alice", "tome\ufe0f", config) == "crafted:enchanted_tome"
        assert await service.equip("channel-1", "user-1", "alice", "refined tome") is True

        weapons, equipped, _, _ = await service.get_inventory("channel-1", "user-1")
        assert weapons == [("enchanted_tome", 2)]
        assert equipped == "enchanted_tome"


@pytest.mark.asyncio
async def test_full_archmage_name_remains_a_crafting_alias(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(masterwork_crafting_cost=2500)
        await points.add_points("channel-1", "user-1", "alice", 5000)

        async with database.acquire() as connection:
            await connection.execute("INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES (?, ?, ?, 2, ?)", ("channel-1", "user-1", "enchanted_tome", config.weapon_durability))

        assert await service.craft("channel-1", "user-1", "alice", "Archmage's Grimoire", config) == "crafted:archmage_grimoire"


@pytest.mark.asyncio
async def test_second_wind_allows_exactly_one_extra_attack_and_consumes_charge(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, second_wind_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        await service.buy("channel-1", "user-1", "alice", "second wind", config, "stream-1")

        first = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        second = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        third = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        _, _, _, consumables = await service.get_inventory("channel-1", "user-1")

        assert first.damage == 100
        assert second.damage == 100
        assert third.error == "You already attacked during this stream."
        assert consumables["second_wind"] == 0


@pytest.mark.asyncio
async def test_berserk_takes_priority_preserves_power_and_cannot_crit(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: 0.0)

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, weapon_cost=100, potion_cost=100, berserk_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        await service.buy("channel-1", "user-1", "alice", "sword", config)
        await service.equip("channel-1", "user-1", "alice", "sword")
        await service.buy("channel-1", "user-1", "alice", "potion", config, "stream-1")
        await service.buy("channel-1", "user-1", "alice", "berserk", config, "stream-1")

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        _, _, _, consumables = await service.get_inventory("channel-1", "user-1")

        assert result.damage == 900
        assert result.buff_used == "berserk"
        assert result.potion_used is False
        assert result.critical_hit is False
        assert result.shattered_weapon == "basic_sword"
        assert consumables["power"] == config.potion_attacks


@pytest.mark.asyncio
@pytest.mark.parametrize("copies", [1, 3])
async def test_berserk_shatter_keeps_equipped_weapon_for_repair(tmp_path, copies, monkeypatch) -> None:
    monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: 0.05)
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, weapon_cost=100, berserk_cost=100,
                              repair_cost=150)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        for _ in range(copies):
            await service.buy("channel-1", "user-1", "alice", "sword", config)
        await service.equip("channel-1", "user-1", "alice", "sword")
        await service.buy("channel-1", "user-1", "alice", "berserk", config, "stream-1")

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        assert result.shattered_weapon == "basic_sword"
        items, equipped, durability, _ = await service.get_inventory("channel-1", "user-1")
        assert items == [("basic_sword", copies)]
        assert equipped == "basic_sword"
        assert durability == 0

        broken = await service.attack("channel-1", "stream-2", "user-1", "alice", config)
        assert broken.broken_weapon == "basic_sword"
        assert broken.weapon is None
        assert await service.repair("channel-1", "user-1", "basic_sword", config) == 150
        repaired = await service.attack("channel-1", "stream-3", "user-1", "alice", config)
        assert repaired.weapon == "basic_sword"


@pytest.mark.asyncio
async def test_power_blessing_and_critical_damage_are_additive(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: 0.0)

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, potion_cost=100, blessing_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        await service.buy("channel-1", "user-1", "alice", "potion", config, "stream-1")
        await service.buy("channel-1", "user-1", "alice", "blessing", config, "stream-1")

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)

        assert result.damage == 275
        assert result.potion_used is True
        assert result.blessing_active is True
        assert result.critical_hit is True


@pytest.mark.asyncio
async def test_blessing_is_one_purchase_per_stream_and_buffs_subsequent_attacks(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, blessing_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await points.add_points("channel-1", "user-2", "bob", 1000)
        await service.spawn("channel-1", "melee", config)

        assert await service.buy("channel-1", "user-1", "alice", "blessing", config, "stream-1") == "purchased"
        assert await service.buy("channel-1", "user-2", "bob", "blessing", config, "stream-1") == "out_of_stock:alice"
        result = await service.attack("channel-1", "stream-1", "user-2", "bob", config)

        assert result.damage == 125
        assert result.blessing_active is True
        assert await points.get_points("channel-1", "user-2") == 1000


@pytest.mark.asyncio
@pytest.mark.parametrize("item_id", ("potion", "second_wind", "berserk", "blessing"))
async def test_buffs_require_an_active_stream_to_purchase(tmp_path, item_id) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=FakeRaidBot(), db=database)
        await run_migrations(database)
        await service.setup()
        config = build_config(potion_cost=100, second_wind_cost=100, berserk_cost=100, blessing_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)

        assert await service.buy("channel-1", "user-1", "alice", item_id, config) == "stream_required"
        assert await points.get_points("channel-1", "user-1") == 1000


@pytest.mark.asyncio
async def test_weapon_durability_disables_bonus_until_repaired(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(max_hp=5000, weapon_cost=200, weapon_durability=1, repair_cost=150)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        await service.buy("channel-1", "user-1", "alice", "sword", config)
        await service.equip("channel-1", "user-1", "alice", "sword")

        armed = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        broken = await service.attack("channel-1", "stream-2", "user-1", "alice", config)
        repair = await service.repair("channel-1", "user-1", "sword", config)
        repaired = await service.attack("channel-1", "stream-3", "user-1", "alice", config)

        assert armed.damage == 180
        assert armed.weapon == "basic_sword"
        assert broken.damage == 100
        assert broken.weapon is None
        assert broken.broken_weapon == "basic_sword"
        assert repair == 150
        assert repaired.damage == 180
        assert await points.get_points("channel-1", "user-1") == 1650  # includes first repair reward


@pytest.mark.asyncio
async def test_dashboard_metrics_summarize_latest_encounter(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: 0.0)

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(max_hp=5000, weapon_cost=200, potion_cost=300)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config, "main")
        await service.register_stream("channel-1", "stream-1")
        await service.buy("channel-1", "user-1", "alice", "sword", config)
        await service.equip("channel-1", "user-1", "alice", "sword")
        await service.buy("channel-1", "user-1", "alice", "potion", config, "stream-1")
        await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        await service.attack("channel-1", "stream-1", "user-2", "bob", config)

        metrics = await service.get_dashboard_metrics("channel-1")

        assert metrics is not None
        assert metrics["boss_name"] == "Baron Nashor"
        assert metrics["boss_tier"] == "main"
        assert metrics["streams_used"] == 1
        assert metrics["unique_attackers"] == 2
        assert metrics["total_attacks"] == 2
        assert metrics["total_damage"] == 600
        assert metrics["average_damage"] == 300.0
        assert metrics["weapon_attacks"] == 1
        assert metrics["potion_attacks"] == 1
        assert metrics["critical_hits"] == 2


@pytest.mark.asyncio
async def test_concluded_encounter_pays_for_damage_with_raid_rank(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()

        quarter_config = build_config(base_damage_min=100, base_damage_max=100)
        await service.spawn("channel-1", "melee", quarter_config)
        await service.attack("channel-1", "stream-1", "user-1", "alice", quarter_config)
        quarter_pool = await service.resolve("channel-1", defeated=False)

        half_config = build_config(base_damage_min=800, base_damage_max=800)
        await service.spawn("channel-1", "ranged", half_config)
        await service.attack("channel-1", "stream-2", "user-2", "bob", half_config)
        half_pool = await service.resolve("channel-1", defeated=False)

        assert quarter_pool == 150
        assert half_pool == 1200
        assert await points.get_points("channel-1", "user-1") == 150
        assert await points.get_points("channel-1", "user-2") == 1200


@pytest.mark.asyncio
async def test_final_hit_uses_rank_multiplier_and_finisher_reward(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database, points=points)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(max_hp=100)
        await service.spawn("channel-1", "magic", config)

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)

        assert result.defeated is True
        assert result.reward == 150
        assert await points.get_points("channel-1", "user-1") == 750
        assert await service.get_active_event("channel-1") is None



@pytest.mark.asyncio
async def test_successful_raid_uses_equal_base_shares_and_rank_bonuses(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(max_hp=1000, final_hit_reward=0)
        await service.spawn("channel-1", "melee", config)

        result = None

        for index in range(10):
            result = await service.attack("channel-1", "stream-1", f"user-{index}", f"viewer{index}", config)

        assert result is not None
        assert result.reward == 1145
        assert await points.get_points("channel-1", "user-0") == 650
        assert await points.get_points("channel-1", "user-1") == 650
        assert await points.get_points("channel-1", "user-2") == 625
        assert await points.get_points("channel-1", "user-3") == 610
        assert await points.get_points("channel-1", "user-5") == 600


@pytest.mark.asyncio
async def test_first_encounter_gives_every_participant_a_random_starter_weapon(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(tutorial_enabled=True, tutorial_name="Striking Dummy", tutorial_hp=10000, tutorial_duration_streams=2, base_damage_min=5000, base_damage_max=5000)

        event = await service.spawn("channel-1", "melee", config, "tutorial")
        await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        result = await service.attack("channel-1", "stream-1", "user-2", "bob", config)
        alice_weapons, _, _, _ = await service.get_inventory("channel-1", "user-1")
        bob_weapons, _, _, _ = await service.get_inventory("channel-1", "user-2")

        assert event is not None
        assert event.boss_tier == "tutorial"
        assert event.boss_name == "Striking Dummy"
        assert event.max_hp == 10000
        assert event.stream_limit == 2
        assert event.reward_pool == 10000
        assert {username for username, _ in result.drops} == {"alice", "bob"}
        assert len(alice_weapons) == 1
        assert len(bob_weapons) == 1
        assert {weapon for weapon, _ in alice_weapons + bob_weapons} <= {"basic_sword", "basic_bow", "apprentice_tome"}
        assert await service.has_completed_tutorial("channel-1") is True
        assert await service.spawn("channel-1", "melee", config, "tutorial") is None


@pytest.mark.asyncio
async def test_tutorial_reward_rerolls_an_owned_starter_weapon(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("bot.services.engagement.raid_boss.random.choice", lambda choices: choices[0])

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(tutorial_enabled=True, tutorial_hp=100, base_damage_min=100, base_damage_max=100)
        async with database.acquire() as connection:
            await connection.execute("INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES (?, ?, ?, 1, 15)", ("channel-1", "user-1", "basic_sword"))

        await service.spawn("channel-1", "melee", config, "tutorial")
        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        weapons, _, _, _ = await service.get_inventory("channel-1", "user-1")

        assert result.drops == (("alice", "basic_bow"),)
        assert weapons == [("basic_bow", 1), ("basic_sword", 1)]


@pytest.mark.asyncio
async def test_latest_loot_persists_points_final_hit_bonus_and_items(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("bot.services.engagement.raid_boss.random.choice", lambda choices: choices[0])

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(tutorial_enabled=True, tutorial_hp=100, base_damage_min=100, base_damage_max=100)
        await service.spawn("channel-1", "melee", config, "tutorial")
        await service.attack("channel-1", "stream-1", "user-1", "alice", config)

        restarted_service = RaidBossService(bot=None, db=database)
        await restarted_service.setup()
        loot = await restarted_service.get_latest_loot("channel-1", "user-1")

        assert loot == {
            "boss_name": "Training Dummy",
            "contribution_points": 150,
            "final_hit_points": 1000,
            "bonus_points": 0,
            "total_points": 1150,
            "items": ("basic_sword",)
        }


@pytest.mark.asyncio
async def test_latest_loot_includes_tutorial_collection_points(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(tutorial_enabled=True, tutorial_hp=100, base_damage_min=100, base_damage_max=100, tutorial_complete_collection_points=5000)
        async with database.acquire() as connection:
            for weapon in ("basic_sword", "basic_bow", "apprentice_tome"):
                await connection.execute("INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES (?, ?, ?, 1, 15)", ("channel-1", "user-1", weapon))

        await service.spawn("channel-1", "melee", config, "tutorial")
        await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        loot = await service.get_latest_loot("channel-1", "user-1")

        assert loot is not None
        assert loot["contribution_points"] == 150
        assert loot["final_hit_points"] == 1000
        assert loot["bonus_points"] == 5000
        assert loot["total_points"] == 6150
        assert loot["items"] == ()


@pytest.mark.asyncio
async def test_tutorial_rewards_five_thousand_points_when_all_starter_weapons_are_owned(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database, points=points)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(tutorial_enabled=True, tutorial_hp=100, base_damage_min=100, base_damage_max=100, tutorial_complete_collection_points=5000)
        async with database.acquire() as connection:
            for weapon in ("basic_sword", "basic_bow", "apprentice_tome"):
                await connection.execute("INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES (?, ?, ?, 1, 15)", ("channel-1", "user-1", weapon))

        await service.spawn("channel-1", "melee", config, "tutorial")
        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)

        assert result.drops == (("alice", "5000_points"),)
        assert await points.get_points("channel-1", "user-1") == 6650


@pytest.mark.asyncio
async def test_previous_pilot_does_not_prevent_manual_tutorial_spawn(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(tutorial_enabled=True)
        await service.spawn("channel-1", "magic", config, "mini")
        await service.resolve("channel-1", defeated=False)

        tutorial = await service.spawn("channel-1", "magic", config, "tutorial")

        assert tutorial is not None
        assert tutorial.boss_tier == "tutorial"
        assert tutorial.max_hp == config.tutorial_hp


@pytest.mark.asyncio
async def test_top_contributor_gets_separate_unique_drop_roll(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(max_hp=200, top_contributor_unique_drop_chance=1.1)
        await service.spawn("channel-1", "ranged", config)
        await service.attack("channel-1", "stream-1", "user-1", "alice", config)

        result = await service.attack("channel-1", "stream-1", "user-2", "bob", config)
        weapons, _, _, _ = await service.get_inventory("channel-1", "user-1")

        assert result.drops == (("alice", "mythical_longbow"),)
        assert weapons == [("mythical_longbow", 1)]


@pytest.mark.asyncio
async def test_top_ten_percent_each_receive_an_independent_unique_drop_roll(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(max_hp=2000, top_contributor_unique_drop_chance=1.1, top_contributor_percent=0.10)
        await service.spawn("channel-1", "melee", config)

        result = None

        for index in range(20):
            result = await service.attack("channel-1", "stream-1", f"user-{index:02d}", f"viewer{index:02d}", config)

        assert result is not None
        assert result.drops == (("viewer00", "mythical_blade"), ("viewer01", "mythical_blade"))


@pytest.mark.asyncio
async def test_boss_expires_after_configured_number_of_unique_streams(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        await service.setup()
        config = build_config(duration_streams=2)
        await service.spawn("channel-1", "melee", config)
        await service.attack("channel-1", "stream-1", "user-1", "alice", config)

        first_stream, first_reward = await service.register_stream("channel-1", "stream-1")
        duplicate_stream, duplicate_reward = await service.register_stream("channel-1", "stream-1")
        second_stream, second_reward = await service.register_stream("channel-1", "stream-2")
        expired_event, failed_reward = await service.register_stream("channel-1", "stream-3")

        assert first_stream is not None
        assert first_stream.streams_used == 1
        assert duplicate_stream is not None
        assert duplicate_stream.streams_used == 1
        assert second_stream is not None
        assert second_stream.streams_used == 2
        assert first_reward == duplicate_reward == second_reward == 0
        assert expired_event is None
        assert failed_reward == 150
        assert await points.get_points("channel-1", "user-1") == 150
        assert await service.get_active_event("channel-1") is None


@pytest.mark.asyncio
async def test_tutorial_remains_active_past_configured_stream_limit(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        await service.setup()
        config = build_config(tutorial_enabled=True, tutorial_duration_streams=1)
        spawned = await service.spawn("channel-1", "melee", config, "tutorial")

        results = [await service.register_stream("channel-1", f"stream-{number}") for number in range(1, 5)]
        active = await service.get_active_event("channel-1")

        assert spawned is not None
        assert all(event is not None and reward == 0 for event, reward in results)
        assert active is not None
        assert active.boss_tier == "tutorial"
        assert active.streams_used == 4


def test_tutorial_spawn_message_explains_unlimited_duration() -> None:
    event = RaidBossEvent(1, "Striking Dummy", "melee", "tutorial", 10000, 10000, 10000, "active", 1, 0)

    assert RaidBossService._spawn_message(event) == "Striking Dummy [Tutorial Boss / Melee] has appeared with 10,000 HP and will remain until defeated! Everyone gets one !raid attack per stream."



@pytest.mark.asyncio
async def test_get_contributors_returns_every_attacker_ranked_by_total_damage(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        await service.setup()
        config = build_config(max_hp=1000)

        await service.spawn("channel-1", "melee", config)
        await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        await service.attack("channel-1", "stream-2", "user-1", "alice", config)
        await service.attack("channel-1", "stream-1", "user-2", "bob", config)
        await service.attack("channel-1", "stream-1", "user-3", "charlie", config)

        contributors = await service.get_contributors("channel-1")

        assert contributors == [("alice", 200), ("bob", 100), ("charlie", 100)]



@pytest.mark.asyncio
async def test_get_recent_events_uses_production_raid_schema(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid-history.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        await service.setup()

        async with database.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO raid_boss_events (
                    broadcaster_id, boss_name, boss_type, boss_tier, max_hp, current_hp,
                    reward_pool, final_hit_reward, status, spawned_at, stream_limit
                )
                VALUES ('channel-1', 'Training Dummy', 'melee', 'tutorial', 10000, 0, 5000, 500, 'defeated', '2026-08-30T12:00:00+00:00', 2)
                """
            )

        events = await service.get_recent_events("channel-1")

        assert events == [{
            "boss_name": "Training Dummy",
            "boss_type": "melee",
            "boss_tier": "tutorial",
            "status": "defeated",
            "max_hp": 10000,
            "current_hp": 0,
            "reward_pool": 5000,
            "spawned_at": "2026-08-30T12:00:00+00:00",
            "unique_attackers": 0,
            "total_damage": 0,
            "contributors": []
        }]


@pytest.mark.asyncio
async def test_lucky_dice_expands_next_base_damage_roll(tmp_path, monkeypatch) -> None:
    ranges = []

    def capture_roll(minimum, maximum):
        ranges.append((minimum, maximum))
        return maximum

    monkeypatch.setattr("bot.services.engagement.raid_boss.random.randint", capture_roll)

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, lucky_dice_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        await service.buy("channel-1", "user-1", "alice", "lucky dice", config, "stream-1")

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        _, _, _, consumables = await service.get_inventory("channel-1", "user-1")

        assert ranges == [(50, 200)]
        assert result.damage == 200
        assert result.lucky_dice_used is True
        assert consumables["lucky_dice"] == 0


@pytest.mark.asyncio
async def test_fools_card_applies_point_roll_on_next_successful_attack(tmp_path, monkeypatch) -> None:
    rolls = iter((100, 1500))
    monkeypatch.setattr("bot.services.engagement.raid_boss.random.randint", lambda minimum, maximum: next(rolls))

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        stats = SimpleNamespace(record_points_earned=AsyncMock())
        service = RaidBossService(bot=None, db=database, points=points, chatter_stats=stats)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, fools_card_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        await service.buy("channel-1", "user-1", "alice", "fool", config, "stream-1")

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        _, _, _, consumables = await service.get_inventory("channel-1", "user-1")

        assert result.fools_card_points == 1500
        assert await points.get_points("channel-1", "user-1") == 2400
        assert consumables["fools_card"] == 0
        assert result.damage == 100
        assert result.current_hp == 4900
        stats.record_points_earned.assert_awaited_once()
        assert stats.record_points_earned.await_args.args[:3] == ("channel-1", "user-1", 1500)


@pytest.mark.asyncio
async def test_ancient_pact_increases_stream_base_damage_ceiling(tmp_path, monkeypatch) -> None:
    ranges = []

    def capture_roll(minimum, maximum):
        ranges.append((minimum, maximum))
        return maximum

    monkeypatch.setattr("bot.services.engagement.raid_boss.random.randint", capture_roll)

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, ancient_pact_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await points.add_points("channel-1", "user-2", "bob", 1000)
        await service.spawn("channel-1", "melee", config)
        assert await service.buy("channel-1", "user-1", "alice", "pact", config, "stream-1") == "purchased"

        result = await service.attack("channel-1", "stream-1", "user-2", "bob", config)

        assert ranges == [(100, 300)]
        assert result.damage == 300
        assert result.ancient_pact_active is True


@pytest.mark.asyncio
async def test_same_chatter_cannot_claim_blessing_and_ancient_pact(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(blessing_cost=100, ancient_pact_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)

        assert await service.buy("channel-1", "user-1", "alice", "blessing", config, "stream-1") == "purchased"
        assert await service.buy("channel-1", "user-1", "alice", "pact", config, "stream-1") == "global_buff_limit"
        assert await points.get_points("channel-1", "user-1") == 1400


@pytest.mark.asyncio
async def test_flag_bearer_sacrifices_attack_and_receives_bonus_credit(tmp_path, monkeypatch) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, weapon_cost=100, flag_bearer_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        await service.buy("channel-1", "user-1", "alice", "sword", config)
        await service.equip("channel-1", "user-1", "alice", "sword")
        await service.buy("channel-1", "user-1", "alice", "flag", config, "stream-1")
        monkeypatch.setattr("bot.services.engagement.raid_boss.random.choice", lambda values: values[0])

        activated = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        empowered = await service.attack("channel-1", "stream-1", "user-2", "bob", config)
        contributors = await service.get_contributors("channel-1")
        _, _, durability, _ = await service.get_inventory("channel-1", "user-1")

        async with database.acquire() as connection:
            flag = await connection.fetchone("SELECT charges_remaining FROM raid_boss_flag_bearers WHERE event_id = 1")

        assert activated.damage == 0
        assert activated.flag_bearer_activated is True
        assert empowered.damage == 130
        assert empowered.flag_bearer_bonus_damage == 30
        assert empowered.flag_bearer_username == "alice"
        assert contributors == [("bob", 100), ("alice", 30)]
        assert durability == config.weapon_durability - 1
        assert flag["charges_remaining"] == 9


@pytest.mark.asyncio
@pytest.mark.parametrize("buy_after_activation", [False, True])
async def test_flag_bearer_blocks_second_wind_berserk_combo(tmp_path, buy_after_activation) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, weapon_cost=100, flag_bearer_cost=100,
                              second_wind_cost=100, berserk_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        assert await service.buy("channel-1", "user-1", "alice", "sword", config) == "purchased"
        await service.equip("channel-1", "user-1", "alice", "sword")
        if not buy_after_activation:
            assert await service.buy("channel-1", "user-1", "alice", {"second_wind": 1, "berserk": 1}, config, "stream-1") == "purchased"
        assert await service.buy("channel-1", "user-1", "alice", "flag", config, "stream-1") == "purchased"
        activated = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        assert activated.flag_bearer_activated and activated.damage == 0
        if buy_after_activation:
            assert await service.buy("channel-1", "user-1", "alice", {"second_wind": 1, "berserk": 1}, config, "stream-1") == "purchased"

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        assert result.error and "cannot grant another attack" in result.error
        assert result.damage == 0
        _, _, durability, consumables = await service.get_inventory("channel-1", "user-1")
        assert consumables["second_wind"] == 1
        assert consumables["berserk"] == 1
        assert durability == config.weapon_durability
        async with database.acquire() as connection:
            attacks = await connection.fetchone("SELECT COUNT(*) AS count FROM raid_boss_attacks WHERE user_id = 'user-1'")
        assert attacks["count"] == 1
        assert (await service.get_active_event("channel-1")).current_hp == activated.current_hp

        # The restriction is not a permanent ban on the player's saved buffs.
        next_stream = await service.attack("channel-1", "stream-2", "user-1", "alice", config)
        assert not next_stream.error and next_stream.damage > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("weapon_durability", [None, 0, 1])
async def test_flag_bearer_works_without_usable_weapon(tmp_path, weapon_durability) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, flag_bearer_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        await service.buy("channel-1", "user-1", "alice", "flag", config, "stream-1")
        if weapon_durability is not None:
            async with database.acquire() as connection:
                await connection.execute(
                    "INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES (?, ?, ?, 1, ?)",
                    ("channel-1", "user-1", "basic_sword", weapon_durability)
                )

        activated = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        assert activated.flag_bearer_activated is True
        assert activated.damage == 0

        results = [
            await service.attack("channel-1", "stream-1", f"attacker-{index}", f"fighter-{index}", config)
            for index in range(config.flag_bearer_charges + 1)
        ]

        async with database.acquire() as connection:
            flag = await connection.fetchone("SELECT charges_remaining FROM raid_boss_flag_bearers WHERE event_id = 1")

            inventory = await connection.fetchone(
                "SELECT durability FROM raid_boss_inventory WHERE broadcaster_id = ? AND user_id = ? AND item_id = ?",
                ("channel-1", "user-1", "basic_sword")
            )

        for result in results[:-1]:
            assert result.damage == 130
            assert result.flag_bearer_bonus_damage == 30
            assert result.flag_bearer_username == "alice"
        assert results[-1].damage == 100
        assert results[-1].flag_bearer_bonus_damage == 0
        assert flag["charges_remaining"] == 0
        assert ("alice", 30 * config.flag_bearer_charges) in await service.get_contributors("channel-1")
        if weapon_durability is None:
            assert inventory is None
        else:
            assert inventory["durability"] == 0


@pytest.mark.asyncio
async def test_reserved_flag_bearer_blocks_same_chatters_other_global_buff(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(flag_bearer_cost=100, blessing_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)

        assert await service.buy("channel-1", "user-1", "alice", "flag", config, "stream-1") == "purchased"
        assert await service.buy("channel-1", "user-1", "alice", "blessing", config, "stream-1") == "global_buff_limit"
        assert await points.get_points("channel-1", "user-1") == 1400

@pytest.mark.asyncio
async def test_overclocked_weapon_purchase_and_repair_use_tier_values(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(overclocked_weapon_cost=1000, overclocked_repair_cost=250)
        await points.add_points("channel-1", "user-1", "alice", 2000)

        assert await service.buy("channel-1", "user-1", "alice", "overclocked sword", config) == "purchased"
        assert await service.equip("channel-1", "user-1", "alice", "overclocked sword") is True

        async with database.acquire() as connection:
            item = await connection.fetchone("SELECT durability FROM raid_boss_inventory WHERE broadcaster_id = ? AND user_id = ? AND item_id = ?", ("channel-1", "user-1", "overclocked_sword"))
            await connection.execute("UPDATE raid_boss_inventory SET durability = 1 WHERE broadcaster_id = ? AND user_id = ? AND item_id = ?", ("channel-1", "user-1", "overclocked_sword"))

        assert item["durability"] == 25
        assert await service.repair("channel-1", "user-1", "overclocked sword", config) == 240
        assert await points.get_points("channel-1", "user-1") == 1760  # includes first repair reward


@pytest.mark.asyncio
async def test_overdrive_consumes_an_owned_charge_only_once_per_stream(tmp_path, monkeypatch) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=10000, overclocked_weapon_cost=100, potion_cost=100, second_wind_cost=100, overdrive_chance=1.0)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        await service.buy("channel-1", "user-1", "alice", "overclocked sword", config)
        await service.equip("channel-1", "user-1", "alice", "overclocked sword")
        await service.buy("channel-1", "user-1", "alice", "potion", config, "stream-1")
        await service.buy("channel-1", "user-1", "alice", "second wind", config, "stream-1")
        rolls = iter((0.0, 1.0, 1.0))
        monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: next(rolls))
        monkeypatch.setattr("bot.services.engagement.raid_boss.random.choice", lambda values: values[0])

        first = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        second = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        _, _, _, consumables = await service.get_inventory("channel-1", "user-1")

        assert first.overdrive_attempted is True
        assert first.overdrive_consumable == "potion"
        assert first.damage == 1200
        assert second.overdrive_attempted is False
        assert consumables["power"] == 0

async def equip_blessed_weapon(service, database, broadcaster_id: str, user_id: str, username: str, weapon: str, config) -> None:
    async with database.acquire() as connection:
        await service._ensure_player(connection, broadcaster_id, user_id, username)
        await connection.execute("INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES (?, ?, ?, 1, ?)", ("", user_id, weapon, config.blessed_unique_durability))

    assert await service.equip(broadcaster_id, user_id, username, weapon) is True


@pytest.mark.asyncio
async def test_heavens_judgement_uses_all_bonus_and_slayer_above_half_hp(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        config = build_config(max_hp=1000)
        await service.spawn("channel-1", "melee", config)
        await equip_blessed_weapon(service, database, "channel-1", "user-1", "alice", "heavens_judgement", config)

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)

        assert result.damage == 600
        assert result.weapon_passive == "Slayer of the Mighty"


@pytest.mark.asyncio
async def test_fools_dagger_adds_crit_chance_and_damage_based_points(tmp_path, monkeypatch) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database, points=points)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=1000)
        await service.spawn("channel-1", "melee", config)
        await equip_blessed_weapon(service, database, "channel-1", "user-1", "alice", "fools_dagger", config)
        monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: 0.50)
        monkeypatch.setattr("bot.services.engagement.raid_boss.random.uniform", lambda minimum, maximum: minimum)

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)

        assert result.critical_hit is True
        assert result.damage == 330
        assert result.weapon_passive_points == 33
        assert await points.get_points("channel-1", "user-1") == 33


@pytest.mark.asyncio
async def test_obsidian_brutalizer_stacks_across_streams_for_one_encounter(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        config = build_config(max_hp=5000)
        await service.spawn("channel-1", "melee", config)
        await equip_blessed_weapon(service, database, "channel-1", "user-1", "alice", "obsidian_brutalizer", config)

        first = await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        second = await service.attack("channel-1", "stream-2", "user-1", "alice", config)

        assert first.damage == 325
        assert second.damage == 362
        assert second.weapon_passive == "Blunt Force"


@pytest.mark.asyncio
@pytest.mark.parametrize(("roll", "expected"), [(1.0, 200), (0.0, 300)])
async def test_forgotten_daggers_add_boss_max_hp_damage(tmp_path, monkeypatch, roll, expected) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        config = build_config(max_hp=10000)
        await service.spawn("channel-1", "ranged", config)
        await equip_blessed_weapon(service, database, "channel-1", "user-1", "alice", "forgotten_daggers", config)
        monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: roll)

        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)

        assert result.damage == expected
        assert result.weapon_passive_damage == 25


@pytest.mark.asyncio
async def test_yggdrasil_chatter_bonus_is_capped_then_doubled_against_magic(tmp_path, monkeypatch) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        config = build_config(max_hp=5000)
        await service.spawn("channel-1", "magic", config)
        await equip_blessed_weapon(service, database, "channel-1", "user-1", "alice", "branch_of_yggdrasil", config)

        async def large_chat(broadcaster_id):
            return 500

        monkeypatch.setattr(service, "_live_chatter_count", large_chat)
        result = await service.attack("channel-1", "stream-1", "user-1", "alice", config)

        assert result.weapon_passive_damage == 600
        assert result.damage == 850

@pytest.mark.asyncio
async def test_blessed_unique_drop_is_a_separate_main_boss_roll(tmp_path, monkeypatch) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        config = build_config(max_hp=1000, top_contributor_unique_drop_chance=0.03, blessed_unique_drop_chance=0.01)
        event = await service.spawn("channel-1", "melee", config, "main")

        async with database.acquire() as connection:
            await connection.execute("INSERT INTO raid_boss_attacks (event_id, broadcaster_id, stream_id, user_id, username, damage, attack_number, attacked_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)", (event.id, "channel-1", "stream-1", "user-1", "alice", 1000, "2026-09-07T00:00:00+00:00"))

        rolls = iter((0.50, 0.0, 1.0))
        monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: next(rolls))
        monkeypatch.setattr("bot.services.engagement.raid_boss.random.choice", lambda values: values[0])
        drops = await service._award_victory_drops("channel-1", event, config)
        weapons, _, _, _ = await service.get_inventory("channel-1", "user-1")

        assert drops == (("alice", "heavens_judgement"),)
        assert weapons == [("heavens_judgement", 1)]

        async with database.acquire() as connection:
            item = await connection.fetchone("SELECT durability FROM raid_boss_inventory WHERE broadcaster_id = ? AND user_id = ? AND item_id = ?", ("", "user-1", "heavens_judgement"))

        assert item["durability"] == 35



@pytest.mark.asyncio
async def test_every_participant_gets_an_independent_basic_weapon_drop_roll(tmp_path, monkeypatch) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        config = build_config(top_contributor_unique_drop_chance=0.0, basic_weapon_drop_chance=0.05)
        event = await service.spawn("channel-1", "melee", config, "mini")

        async with database.acquire() as connection:
            for index, username in enumerate(("alice", "bob", "carol"), start=1):
                await connection.execute(
                    "INSERT INTO raid_boss_attacks (event_id, broadcaster_id, stream_id, user_id, username, damage, attack_number, attacked_at) VALUES (?, ?, ?, ?, ?, 100, 1, ?)",
                    (event.id, "channel-1", "stream-1", f"user-{index}", username, "2026-09-08T00:00:00+00:00")
                )

            await connection.execute(
                "INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES ('channel-1', 'user-1', 'basic_sword', 1, 1)"
            )

        rolls = iter((1.0, 0.0, 1.0, 0.0))
        monkeypatch.setattr("bot.services.engagement.raid_boss.random.random", lambda: next(rolls))
        monkeypatch.setattr("bot.services.engagement.raid_boss.random.choice", lambda values: values[0])

        drops = await service._award_victory_drops("channel-1", event, config)
        alice_weapons, _, _, _ = await service.get_inventory("channel-1", "user-1")
        bob_weapons, _, _, _ = await service.get_inventory("channel-1", "user-2")
        carol_weapons, _, _, _ = await service.get_inventory("channel-1", "user-3")

        assert drops == (("alice", "basic_sword"), ("carol", "basic_sword"))
        assert alice_weapons == [("basic_sword", 2)]
        assert bob_weapons == []
        assert carol_weapons == [("basic_sword", 1)]


def test_weapon_sale_values_are_half_of_each_tiers_total_value() -> None:
    config = build_config(
        weapon_cost=5000,
        refined_crafting_cost=5000,
        masterwork_crafting_cost=25000,
        overclocked_weapon_cost=100000
    )

    assert RaidBossService.weapon_sale_value("basic_sword", config) == 2500
    assert RaidBossService.weapon_sale_value("refined_sword", config) == 7500
    assert RaidBossService.weapon_sale_value("masterwork_sword", config) == 27500
    assert RaidBossService.weapon_sale_value("overclocked_sword", config) == 50000
    assert RaidBossService.weapon_sale_value("mythical_blade", config) is None
    assert RaidBossService.weapon_sale_value("heavens_judgement", config) is None


@pytest.mark.asyncio
async def test_selling_removes_worn_copy_and_equips_full_spare(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(weapon_cost=5000)

        async with database.acquire() as connection:
            await connection.execute(
                "INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES ('channel-1', 'user-1', 'basic_sword', 2, 1)"
            )

        await service.equip("channel-1", "user-1", "alice", "basic_sword")
        sold = await service.sell("channel-1", "user-1", "alice", "basic_sword", config)
        blocked = await service.sell("channel-1", "user-1", "alice", "basic_sword", config)
        weapons, equipped, durability, _ = await service.get_inventory("channel-1", "user-1")

        assert sold == "sold:basic_sword:2500:2500"
        assert blocked == "equipped"
        assert weapons == [("basic_sword", 1)]
        assert durability == config.weapon_durability
        assert equipped == "basic_sword"
        assert await points.get_points("channel-1", "user-1") == 2500


@pytest.mark.asyncio
@pytest.mark.parametrize(("item_id", "alias", "inventory_key"), [
    ("potion", "power potion", "power"),
    ("second_wind", "second wind", "second_wind"),
    ("berserk", "berserk", "berserk"),
    ("lucky_dice", "dice", "lucky_dice"),
    ("fools_card", "fool", "fools_card"),
])
async def test_sell_personal_consumable_from_chat(tmp_path, item_id, alias, inventory_key):
    from twitchio.ext.commands.view import StringView
    from bot.shared.commands.raid_boss import RaidBossCommands

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(potion_attacks=2, potion_cost=301, second_wind_cost=301,
                              berserk_cost=301, lucky_dice_cost=301, fools_card_cost=301, critical_chance=0)
        await points.add_points("c", "u", "alice", 301)
        assert await service.buy("c", "u", "alice", item_id, config, "live") == "purchased"
        assert await points.get_points("c", "u") == 0
        if item_id == "berserk":
            await service.spawn("c", "melee", config)
            blocked = await service.attack("c", "live", "u", "alice", config)
            assert blocked.error and "durability" in blocked.error

        command = RaidBossCommands(SimpleNamespace(services=SimpleNamespace(raid_bosses=service)))
        command.get_context = lambda ctx: ("c", config)

        async def sell(text):
            ctx = SimpleNamespace(chatter=SimpleNamespace(id="u", name="alice"), reply=AsyncMock(),
                                  _view=StringView(text))
            _, kwargs = await command.sell._parse_arguments(ctx)
            await command.sell.callback(command, ctx, **kwargs)
            ctx.reply.assert_awaited_once()
            return ctx.reply.call_args.args[0]

        assert "for 150 points" in await sell(alias)
        assert await points.get_points("c", "u") == 150
        assert (await service.get_inventory("c", "u"))[3][inventory_key] == 0
        assert "not have enough unused charges" in await sell(alias)
        for buff in ("blessing", "pact", "flag"):
            assert "cannot be sold" in await sell(buff)
        assert await points.get_points("c", "u") == 150

        if item_id == "berserk":
            normal = await service.attack("c", "live", "u", "alice", config)
            assert not normal.error and normal.damage == 100 and normal.buff_used != "berserk"


@pytest.mark.asyncio
async def test_sell_potion_requires_full_purchase_of_unused_charges(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, potion_attacks=2, potion_cost=300)
        await points.add_points("c", "u", "alice", 1000)
        await service.spawn("c", "melee", config)
        assert await service.buy("c", "u", "alice", "potion", config, "live") == "purchased"
        assert (await service.attack("c", "live", "u", "alice", config)).potion_used
        assert await service.sell("c", "u", "alice", "potion", config) == "not_owned"
        assert await points.get_points("c", "u") == 700
        assert (await service.get_inventory("c", "u"))[3]["power"] == 1


@pytest.mark.asyncio
async def test_selling_waits_for_an_existing_database_writer(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(weapon_cost=5000)
        writer_ready = asyncio.Event()
        release_writer = asyncio.Event()

        async with database.acquire() as connection:
            await connection.execute("INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES ('channel-1', 'user-1', 'basic_sword', 4, 15)")
            await connection.execute("INSERT INTO viewers (broadcaster_id, user_id, username, points, messages) VALUES ('channel-1', 'writer', 'writer', 0, 0)")

        async def hold_writer() -> None:
            async with database.acquire() as connection:
                await connection.execute("BEGIN IMMEDIATE")
                await connection.execute("UPDATE viewers SET points = points + 1 WHERE broadcaster_id = 'channel-1' AND user_id = 'writer'")
                writer_ready.set()
                await release_writer.wait()
                await connection.commit()

        writer = asyncio.create_task(hold_writer())
        await writer_ready.wait()
        sale = asyncio.create_task(service.sell("channel-1", "user-1", "alice", "basic_sword", config))
        await asyncio.sleep(0.05)

        assert not sale.done()
        release_writer.set()
        await writer
        assert await sale == "sold:basic_sword:2500:2500"

        weapons, _, _, _ = await service.get_inventory("channel-1", "user-1")
        assert weapons == [("basic_sword", 3)]
        assert await points.get_points("channel-1", "user-1") == 2500


@pytest.mark.asyncio
async def test_mythical_and_blessed_unique_weapons_cannot_be_sold(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        service = RaidBossService(bot=None, db=database)
        await run_migrations(database)
        config = build_config()

        assert await service.sell("channel-1", "user-1", "alice", "mythical_blade", config) == "unsellable"
        assert await service.sell("channel-1", "user-1", "alice", "heavens_judgement", config) == "unsellable"


@pytest.mark.asyncio
async def test_disabled_raids_block_background_work_and_preserve_active_boss(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        await run_migrations(database)
        bot = FakeRaidBot()
        enabled = {"channel-1": True, "channel-2": True}
        service = RaidBossService(bot, database, enabled_provider=lambda channel: enabled[channel])
        config = build_config(duration_streams=1)
        event = await service.spawn("channel-1", "melee", config)
        await service.register_stream("channel-1", "stream-1")
        enabled["channel-1"] = False

        assert not await service.schedule_spawn("channel-1", config)
        assert await service.spawn("channel-1", "magic", config) is None
        assert await service.spawn_automatic("channel-1", config) is None
        await service.start_reminders("channel-1", "stream-2")
        await service.restore_session("channel-1", "stream-2", config)
        await service._send_message("channel-1", "warning")
        await service.send_announcement("channel-1", "reminder", "purple")
        paused, reward = await service.register_stream("channel-1", "stream-2")
        assert paused.id == event.id
        assert paused.status == "active"
        assert paused.streams_used == 1
        assert reward == 0
        assert not service.spawn_tasks
        assert not service.reminder_tasks
        assert not bot.messages
        assert not bot.announcements

        assert await service.spawn("channel-2", "magic", config) is not None
        await service.send_announcement("channel-2", "enabled channel", "orange")
        assert bot.announcements[0]["message"] == "enabled channel"
        enabled["channel-1"] = True
        await service.start_reminders("channel-1", "stream-1")
        assert "channel-1" in service.reminder_tasks
        await service.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("disable_at", ["warning", "spawn"])
async def test_scheduled_spawn_rechecks_toggle_after_each_wait(tmp_path, monkeypatch, disable_at) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        await run_migrations(database)
        bot = FakeRaidBot()
        enabled = True
        service = RaidBossService(bot, database, enabled_provider=lambda channel: enabled)
        config = build_config(tutorial_enabled=True)
        waits = 0

        async def disable_during_wait(target):
            nonlocal enabled, waits
            waits += 1
            if waits == (1 if disable_at == "warning" else 2):
                enabled = False

        monkeypatch.setattr(service, "_sleep_until", disable_during_wait)
        # Automatic scheduling waits both before its warning and before spawning.
        assert await service.schedule_spawn("channel-1", config)
        await service.spawn_tasks["channel-1"]
        assert await service.get_active_event("channel-1") is None
        assert len(bot.messages) == (0 if disable_at == "warning" else 1)
        assert not bot.announcements
        assert not service.spawn_tasks
        assert not service.reminder_tasks
        await service.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("disable_at", ["deadline", "activity"])
async def test_reminders_recheck_toggle_after_deadline_and_activity(tmp_path, monkeypatch, disable_at) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        await run_migrations(database)
        bot = FakeRaidBot()
        enabled = True
        service = RaidBossService(bot, database, enabled_provider=lambda channel: enabled)
        await service.spawn("channel-1", "melee", build_config())

        async def deadline(target):
            nonlocal enabled
            if disable_at == "deadline":
                enabled = False

        async def activity(channel):
            nonlocal enabled
            enabled = False

        monkeypatch.setattr(service, "_sleep_until", deadline)
        monkeypatch.setattr(service, "_wait_for_reminder_activity", activity)
        await service.start_reminders("channel-1", "stream-1")
        await service.reminder_tasks["channel-1"]
        assert not bot.announcements
        assert not bot.messages
        assert not service.reminder_tasks
        assert not service.reminder_message_counts
        assert (await service.get_active_event("channel-1")).status == "active"
        await service.stop()


@pytest.mark.asyncio
async def test_chat_activity_cancels_existing_tasks_when_raids_disabled(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        await run_migrations(database)
        enabled = True
        service = RaidBossService(FakeRaidBot(), database, enabled_provider=lambda channel: enabled)
        await service.schedule_spawn("channel-1", build_config())
        task = service.spawn_tasks["channel-1"]
        enabled = False
        await service.track_message(SimpleNamespace(broadcaster=SimpleNamespace(id="channel-1")))
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
        assert not service.spawn_tasks
        assert await service._get_schedule("channel-1") is None
        await service.stop()


@pytest.mark.asyncio
async def test_disabled_stream_online_skips_raid_progress_and_announcements(monkeypatch) -> None:
    from unittest.mock import AsyncMock, Mock
    from bot.shared.events.streams import StreamEvents

    monkeypatch.setattr("bot.shared.events.streams.get_active_profile", lambda channel: ChannelProfile(channel_name="test"))
    raids = SimpleNamespace(
        cancel_announcements=AsyncMock(), get_active_event=AsyncMock(),
        register_stream=AsyncMock(), start_reminders=AsyncMock(),
        schedule_spawn=AsyncMock(), send_announcement=AsyncMock(),
    )
    services = SimpleNamespace(
        raid_bosses=raids, features=SimpleNamespace(is_enabled=lambda *args: False),
        stream_logs=SimpleNamespace(start_session=AsyncMock()),
        live_chat=SimpleNamespace(start_youtube_for_twitch_stream=Mock()),
        passive_points=SimpleNamespace(start_for_stream=AsyncMock()),
    )
    component = StreamEvents(SimpleNamespace(services=services))
    await component.event_stream_online(SimpleNamespace(broadcaster=SimpleNamespace(id="channel-1", name="test"), id="stream-2"))
    raids.cancel_announcements.assert_awaited_once_with("channel-1")
    for method in (raids.get_active_event, raids.register_stream, raids.start_reminders, raids.schedule_spawn, raids.send_announcement):
        method.assert_not_awaited()
    services.stream_logs.start_session.assert_awaited_once()
    services.passive_points.start_for_stream.assert_awaited_once_with("channel-1", "stream-2")


@pytest.mark.asyncio
@pytest.mark.parametrize("activated", [False, True])
async def test_flag_bearer_expires_between_streams(tmp_path, activated) -> None:
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, flag_bearer_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        await service.register_stream("channel-1", "stream-1")
        assert await service.buy("channel-1", "user-1", "alice", "flag", config, "stream-1") == "purchased"
        if activated:
            await service.attack("channel-1", "stream-1", "user-1", "alice", config)
            empowered = await service.attack("channel-1", "stream-1", "user-2", "bob", config)
            assert empowered.flag_bearer_bonus_damage == 30

        # A restart during the same stream must retain the flag.
        service = RaidBossService(bot=None, db=database)
        await service.register_stream("channel-1", "stream-1")
        async with database.acquire() as connection:
            assert await connection.fetchone("SELECT 1 FROM raid_boss_flag_bearers WHERE event_id = 1") is not None

        # Even if offline/startup cleanup was missed, another stream cannot use it.
        result = await service.attack("channel-1", "stream-2", "user-1", "alice", config)
        assert result.damage == 100
        assert result.flag_bearer_activated is False
        result = await service.attack("channel-1", "stream-2", "user-2", "bob", config)
        assert result.flag_bearer_bonus_damage == 0

        await service.register_stream("channel-1", "stream-2")
        async with database.acquire() as connection:
            assert await connection.fetchone("SELECT 1 FROM raid_boss_flag_bearers WHERE event_id = 1") is None
        assert await service.buy("channel-1", "user-1", "alice", "flag", config, "stream-2") == "purchased"


@pytest.mark.asyncio
async def test_offline_event_expires_flag_and_keeps_earned_contributions(tmp_path) -> None:
    from bot.shared.events.streams import StreamEvents

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        points = PointsService(bot=None, db=database)
        service = RaidBossService(bot=None, db=database)
        await points.setup()
        await run_migrations(database)
        config = build_config(max_hp=5000, flag_bearer_cost=100)
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await service.spawn("channel-1", "melee", config)
        await service.buy("channel-1", "user-1", "alice", "flag", config, "stream-1")
        await service.attack("channel-1", "stream-1", "user-1", "alice", config)
        await service.attack("channel-1", "stream-1", "user-2", "bob", config)
        services = SimpleNamespace(
            raid_bosses=service,
            passive_points=SimpleNamespace(stop_for_stream=AsyncMock()),
            live_chat=SimpleNamespace(stop_youtube_for_twitch_stream=AsyncMock(), clear_pinned_message=AsyncMock()),
            stream_logs=SimpleNamespace(end_session=AsyncMock()),
        )
        await StreamEvents(SimpleNamespace(services=services)).event_stream_offline(
            SimpleNamespace(broadcaster=SimpleNamespace(id="channel-1", name="test"))
        )
        async with database.acquire() as connection:
            assert await connection.fetchone("SELECT 1 FROM raid_boss_flag_bearers") is None
        assert ("alice", 30) in await service.get_contributors("channel-1")
        assert await service.get_active_event("channel-1") is not None


@pytest.mark.asyncio
async def test_completed_mimic_history_and_personal_finale(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "shared.db")) as database:
        await run_migrations(database)
        service = RaidBossService(bot=None, db=database)
        async with database.acquire() as conn:
            await conn.execute("""
                INSERT INTO raid_boss_events (
                    broadcaster_id, boss_name, boss_type, boss_tier, max_hp, current_hp,
                    reward_pool, final_hit_reward, status, spawned_at, stream_limit
                ) VALUES ('holiday-2026','Mistletoe Mimic','magic','mimic',500000,0,0,0,'defeated','2026-12-07',0)
            """)
            for channel in ("a", "b"):
                await conn.execute("INSERT INTO mimic_channels SELECT ?, id FROM raid_boss_events", (channel,))
                await conn.execute("INSERT INTO mistletoe_2026_contributions VALUES (?, 'u', 250000)", (channel,))
                await conn.execute("""
                    INSERT INTO raid_boss_attacks (
                        event_id,broadcaster_id,stream_id,user_id,username,damage,attack_number,
                        potion_used,critical_hit,blessing_active,weapon_shattered,attacked_at
                    ) SELECT id, ?, ?, 'u','alice',250000,1,0,0,0,0,'2026-12-08' FROM raid_boss_events
                """, (channel, channel))
        assert await service.get_recent_events("other") == []
        assert await service.get_latest_loot("other", "u") is None
        for channel in ("a", "b"):
            event, = await service.get_recent_events(channel)
            assert event["unique_attackers"] == 1
            assert event["contributors"] == [("alice", 500000)]
            loot = await service.get_latest_loot(channel, "u")
            assert loot["total_points"] == 120000
            assert loot["global_pet_tickets"] == 3
            assert loot["guaranteed_mythicals"] == 1
            assert loot == await service.get_latest_loot(channel, "u", mimic_only=True)
            assert (await service.get_latest_loot(channel, "visitor"))["total_points"] == 0


@pytest.mark.asyncio
async def test_bulk_buy_chat_and_atomic_balance(tmp_path, monkeypatch):
    from twitchio.ext.commands.view import StringView
    from bot.shared.commands.raid_boss import RaidBossCommands

    async with asqlite.create_pool(str(tmp_path / "bulk.db")) as db:
        await run_migrations(db)
        points = PointsService(bot=None, db=db)
        service = RaidBossService(bot=None, db=db)
        config = build_config(lucky_dice_cost=100, fools_card_cost=50, second_wind_cost=75, berserk_cost=125)
        await points.add_points("c", "u", "alice", 1400)
        command = RaidBossCommands(SimpleNamespace(services=SimpleNamespace(raid_bosses=service)))
        command.get_context = lambda ctx: ("c", config)
        command.get_stream_id = AsyncMock(return_value="live")
        profile = SimpleNamespace(points=SimpleNamespace(display_name="Petals"))
        monkeypatch.setattr("bot.shared.commands.raid_boss.get_active_profile", lambda _: profile)

        async def buy(item):
            ctx = SimpleNamespace(chatter=SimpleNamespace(id="u", name="alice"), reply=AsyncMock(),
                                  _view=StringView(item))
            _, kwargs = await command.buy._parse_arguments(ctx)
            await command.buy.callback(command, ctx, **kwargs)
            ctx.reply.assert_awaited_once()
            return ctx.reply.call_args.args[0]

        for invalid in ("0", "-1", "1.5", "100", "lots", "9" * 200):
            assert "quantity" in await buy("fool, dice " + invalid)
        for invalid in ("dice -", "dice nope fool", "fool sword", "fool 2 -1", "dice 3 4", "dice 99 dice", "dice,", ",dice", "dice,,fool", "dice, sword", "dice, blessing",
                        "dice, unknown", "dice 99, lucky 1", "fool, berserk -"):
            assert "quantity" in await buy(invalid)
        assert "cannot afford this order. It costs 1,450 Petals" in await buy("dice 14 fool")
        command.get_stream_id.return_value = None
        assert "live" in await buy("fool, dice")
        command.get_stream_id.return_value = "live"
        for invalid in (0, -1, True, 1.5, 100):
            assert await service.buy("c", "u", "alice", {"lucky_dice": invalid}, config, "live") == "invalid_quantity"
        assert await service.buy("c", "u", "alice", {"berserk": 1, "blessing": 1}, config, "live") is None
        assert await points.get_points("c", "u") == 1400
        async with db.acquire() as connection:
            await connection.execute("""CREATE TRIGGER fail_dice BEFORE UPDATE OF lucky_dice_charges ON raid_boss_players
                                        BEGIN SELECT RAISE(ABORT, 'inventory unavailable'); END""")
            await connection.commit()
        with pytest.raises(sqlite3.IntegrityError, match="inventory unavailable"):
            await buy("fool, dice 2")
        assert await points.get_points("c", "u") == 1400
        async with db.acquire() as connection:
            assert not await connection.fetchone("SELECT * FROM raid_boss_players WHERE user_id='u'")
            await connection.execute("DROP TRIGGER fail_dice")
            await connection.commit()

        message = await buy("Fool's Card berserk second wind lucky dice 2 dice")
        assert "3 × Lucky Dice" in message and "550 Petals" in message
        assert "100 Petals" in await buy("fool 2")
        assert "acquired" in await buy("dice")
        assert await points.get_points("c", "u") == 650
        results = await asyncio.gather(buy("dice 6, fool"), buy("dice 6, fool"))
        assert sum(result.startswith("Bought") and "650 Petals" in result for result in results) == 1
        assert sum("cannot afford" in result for result in results) == 1
        assert await points.get_points("c", "u") == 500  # Tier one consumables achievement
        inventory = (await service.get_inventory("c", "u"))[-1]
        assert (inventory["lucky_dice"], inventory["fools_card"]) == (10, 4)
        assert (inventory["berserk"], inventory["second_wind"]) == (1, 1)
        async with db.acquire() as connection:
            row = await connection.fetchone("SELECT purchases FROM raid_purchase_totals WHERE category='consumables'")
            assert row["purchases"] == 16


def test_cart_registered_aliases_and_longest_match():
    from bot.shared.commands.raid_boss import parse_consumables, purchase_names
    from rpg_minigame.config import RaidItemNames
    from rpg_minigame.service import ITEM_ALIASES, CONSUMABLE_COLUMNS
    names = purchase_names(build_config())
    assert all(len(matches) == 1 for matches in names.values())
    for alias, key in ITEM_ALIASES.items():
        if key in CONSUMABLE_COLUMNS:
            assert parse_consumables(alias.replace("_", " "), names) == {key: 1}
    assert parse_consumables("power potion second wind, fool’s card lucky dice 3", names) == {
        "potion": 1, "second_wind": 1, "fools_card": 1, "lucky_dice": 3,
    }
    names = purchase_names(build_config(item_names=RaidItemNames(berserk="Lucky Dice Fire")))
    assert parse_consumables("Lucky Dice Fire dice", names) == {"berserk": 1, "lucky_dice": 1}
    names = purchase_names(build_config(item_names=RaidItemNames(berserk="Lucky Dice")))
    with pytest.raises(ValueError):
        parse_consumables("fool lucky dice", names)


@pytest.mark.asyncio
async def test_raid_group_dispatch(monkeypatch):
    from twitchio.ext.commands import Context
    from twitchio.ext.commands.view import StringView
    from bot.shared.commands.raid_boss import RaidBossCommands

    class Chat(SimpleNamespace):
        subcommand_trigger = Context.subcommand_trigger

    service = SimpleNamespace(get_active_event=AsyncMock(return_value=None))
    bot = SimpleNamespace(services=SimpleNamespace(raid_bosses=service),
                          global_guard=AsyncMock(return_value=True), before_invoke=AsyncMock())
    component = RaidBossCommands(bot)
    component.get_context = lambda ctx: ("c", build_config())
    group = component.raid
    monkeypatch.setattr(group, "_injected", component)

    async def dispatch(text):
        ctx = Chat(bot=bot, _view=StringView(text), _invoked_with="raid", send=AsyncMock(), reply=AsyncMock())
        await group._invoke(ctx)
        return ctx

    for text in ("", "   "):
        ctx = await dispatch(text)
        ctx.send.assert_awaited_once_with("There is no active boss right now.")
        ctx.reply.assert_not_awaited()
    for text in ("typo", "   bad command", "attak now"):
        ctx = await dispatch(text)
        ctx.reply.assert_awaited_once_with("Invalid raid command. Use !raid help for available commands.")
        ctx.send.assert_not_awaited()
    assert service.get_active_event.await_count == 2
    expected = set("loot attack shop help buy craft equip sell inventory unequip repair leaderboard spawn nextstream end".split())
    assert expected <= group._commands.keys()
    for name, subcommand in group._commands.items():
        invoke = AsyncMock()
        with monkeypatch.context() as patch:
            patch.setattr(type(subcommand), "invoke", invoke)
            ctx = await dispatch(f"{name} second wind")
            invoke.assert_awaited_once_with(context=ctx)
            assert ctx._invoked_subcommand is subcommand
            assert ctx._view.read_rest().strip() == "second wind"
            ctx.reply.assert_not_awaited()


@pytest.mark.asyncio
async def test_exhausted_flag_buyer_keeps_points_and_stock(tmp_path, monkeypatch):
    from bot.shared.commands.raid_boss import RaidBossCommands
    from twitchio.ext.commands.view import StringView

    async with asqlite.create_pool(str(tmp_path / "flag.db")) as db:
        await run_migrations(db)
        service = RaidBossService(None, db)
        config = build_config(max_hp=50000, critical_chance=0)
        points = PointsService(None, db)
        for user in ("alice", "bob"):
            await points.add_points("c", user, user, 50000)
        await service.spawn("c", "melee", config)
        assert await service.buy("c", "alice", "alice", "second wind", config, "s") == "purchased"
        for _ in range(2):
            assert not (await service.attack("c", "s", "alice", "alice", config)).error
        before = await points.get_points("c", "alice")
        command = RaidBossCommands(SimpleNamespace(services=SimpleNamespace(raid_bosses=service)))
        command.get_context = lambda ctx: ("c", config)
        command.get_stream_id = AsyncMock(return_value="s")
        profile = SimpleNamespace(points=SimpleNamespace(display_name="Petals"))
        monkeypatch.setattr("bot.shared.commands.raid_boss.get_active_profile", lambda _: profile)
        ctx = SimpleNamespace(chatter=SimpleNamespace(id="alice", name="alice"), reply=AsyncMock(),
                              _view=StringView("flag"))
        _, kwargs = await command.buy._parse_arguments(ctx)
        await command.buy.callback(command, ctx, **kwargs)
        assert "no attacks left" in ctx.reply.call_args.args[0]
        assert await points.get_points("c", "alice") == before
        assert await service.buy("c", "bob", "bob", "flag", config, "s") == "purchased"


@pytest.mark.asyncio
async def test_flag_purchase_waits_for_last_attack(tmp_path, monkeypatch):
    async with asqlite.create_pool(str(tmp_path / "race.db")) as db:
        await run_migrations(db)
        service = RaidBossService(None, db)
        config = build_config(max_hp=50000, critical_chance=0)
        points = PointsService(None, db)
        await points.add_points("c", "u", "alice", 50000)
        await service.spawn("c", "melee", config)
        assert await service.buy("c", "u", "alice", "second wind", config, "s") == "purchased"
        assert not (await service.attack("c", "s", "u", "alice", config)).error
        attack = service._attack
        started, resume = asyncio.Event(), asyncio.Event()

        async def delayed(*args):
            started.set()
            await resume.wait()
            return await attack(*args)

        monkeypatch.setattr(service, "_attack", delayed)
        final = asyncio.create_task(service.attack("c", "s", "u", "alice", config))
        await asyncio.wait_for(started.wait(), 5)
        purchase = asyncio.create_task(service.buy("c", "u", "alice", "flag", config, "s"))
        await asyncio.sleep(0)
        resume.set()
        result, status = await asyncio.wait_for(asyncio.gather(final, purchase), 10)
        assert not result.error and not result.flag_bearer_activated
        assert status == "flag_attacks_exhausted"


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True], ids=["sqlite-failure", "cancel"])
async def test_winning_hit_and_drops_rollback_and_retry_once(tmp_path, monkeypatch, cancel):
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        await run_migrations(database)
        service = RaidBossService(bot=None, db=database)
        await service.setup()
        config = build_config(tutorial_enabled=True, tutorial_hp=10000, base_damage_min=5000, base_damage_max=5000)
        event = await service.spawn("channel", "melee", config, "tutorial")
        await service.attack("channel", "stream", "a", "alice", config)

        if cancel:
            add_weapon = service._add_weapon_copy

            async def interrupt(connection, channel, user, *args):
                if user == "b":
                    raise asyncio.CancelledError
                await add_weapon(connection, channel, user, *args)

            monkeypatch.setattr(service, "_add_weapon_copy", interrupt)
        else:
            async with database.acquire() as conn:
                await conn.execute("""
                    CREATE TRIGGER fail_second_drop BEFORE INSERT ON raid_boss_inventory
                    WHEN NEW.user_id='b' BEGIN SELECT RAISE(ABORT, 'second drop'); END
                """)

        with pytest.raises(asyncio.CancelledError if cancel else sqlite3.IntegrityError):
            await service.attack("channel", "stream", "b", "bob", config)

        assert not await service.has_completed_tutorial("channel")
        async with database.acquire() as conn:
            row = await conn.fetchone("SELECT status, current_hp, rewards_paid FROM raid_boss_events WHERE id=?", (event.id,))
            assert tuple(row) == ("active", 5000, 0)
            assert [r["user_id"] for r in await conn.fetchall("SELECT user_id FROM raid_boss_attacks")] == ["a"]
            for table in ("raid_boss_inventory", "raid_boss_reward_items", "raid_boss_reward_summaries"):
                assert not await conn.fetchall(f"SELECT 1 FROM {table}")
            assert not await conn.fetchall("SELECT 1 FROM viewers WHERE points > 0")
            await conn.execute("DROP TRIGGER IF EXISTS fail_second_drop")

        # Fresh services share SQLite but not an in-process attack lock.
        results = await asyncio.wait_for(asyncio.gather(*(
            RaidBossService(bot=None, db=database).attack("channel", "stream", user, user, config)
            for user in ("b", "c")
        )), timeout=10)
        winner, = [result for result in results if result.defeated]
        assert len(winner.drops) == 2
        assert await service.has_completed_tutorial("channel")
        assert await service.resolve("channel", defeated=True) == 0
        async with database.acquire() as conn:
            assert len(await conn.fetchall("SELECT * FROM raid_boss_attacks")) == 2
            assert len(await conn.fetchall("SELECT * FROM raid_boss_reward_items")) == 2
            assert (await conn.fetchone("SELECT SUM(quantity) FROM raid_boss_inventory"))[0] == 2
            total = await conn.fetchone("SELECT SUM(points) FROM viewers")
            bonus = await conn.fetchone("SELECT final_hit_reward FROM raid_boss_events")
            achievements = await conn.fetchone("SELECT SUM(points) FROM channel_achievement_rewards")
            assert total[0] == winner.reward + bonus[0] + achievements[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("settle", [True, False], ids=["resolution", "second-hit"])
async def test_intervening_attack_uses_committed_hp(tmp_path, monkeypatch, settle):
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        await run_migrations(database)
        first = RaidBossService(bot=None, db=database)
        delayed = RaidBossService(bot=None, db=database)
        config = build_config(base_damage_min=600, base_damage_max=600)
        await first.spawn("channel", "melee", config)
        original = delayed.get_active_event

        async def read_before_hit(channel):
            snapshot = await original(channel)
            hit = await first.attack(channel, "stream", "a", "alice", config)
            assert hit.damage == 600
            return snapshot

        monkeypatch.setattr(delayed, "get_active_event", read_before_hit)
        if settle:
            assert await delayed.resolve("channel", defeated=False) == 900
        else:
            stale = await delayed.attack("channel", "stream", "b", "bob", config)
            assert stale.error and stale.damage == 0 and stale.current_hp == 400
            async with database.acquire() as conn:
                assert [tuple(r) for r in await conn.fetchall("SELECT user_id,damage FROM raid_boss_attacks")] == [("a", 600)]
            monkeypatch.setattr(delayed, "get_active_event", original)
            retry = await delayed.attack("channel", "stream", "b", "bob", config)
            assert retry.defeated and retry.damage == 400
            async with database.acquire() as conn:
                assert (await conn.fetchone("SELECT SUM(damage) FROM raid_boss_attacks"))[0] == 1000


@pytest.mark.asyncio
@pytest.mark.parametrize("dashboard", [True, False])
@pytest.mark.parametrize("replace_boss", [True, False])
async def test_manual_end_announces_only_committed_encounter(tmp_path, monkeypatch, dashboard, replace_boss):
    from starlette.requests import Request
    from bot.shared.commands.raid_boss import RaidBossCommands
    from web.channel.routers import dashboard as router
    from web.admin.auth import CSRF_SESSION_KEY
    from web.channel.auth import CHANNEL_USER_ID_KEY

    async with asqlite.create_pool(str(tmp_path / "raid.db")) as database:
        await run_migrations(database)
        service = RaidBossService(bot=None, db=database)
        other = RaidBossService(bot=None, db=database)
        config = build_config(base_damage_min=600, base_damage_max=600)
        await service.spawn("channel", "melee", config)
        original = service.get_active_event

        async def interleave(channel):
            snapshot = await original(channel)
            monkeypatch.setattr(service, "get_active_event", original)
            if replace_boss:
                await other.resolve(channel, defeated=False)
                await other.spawn(channel, "magic", config)
            else:
                await other.attack(channel, "stream", "a", "alice", config)
            return snapshot

        monkeypatch.setattr(service, "get_active_event", interleave)
        send = AsyncMock()
        bot = SimpleNamespace(create_partialuser=str, services=SimpleNamespace(
            broadcasters=SimpleNamespace(get_broadcasters=lambda: {"channel": object()}),
            features=SimpleNamespace(is_enabled=lambda *_: True),
            raid_bosses=service, chat_identity=SimpleNamespace(send_message=send),
        ))
        if dashboard:
            monkeypatch.setattr(router, "get_bot", lambda: bot)
            monkeypatch.setattr(router, "get_active_profile", lambda _: SimpleNamespace(raid_bosses=config))
            request = Request({"type": "http", "method": "POST", "path": "/channel/boss-hunt/action",
                               "headers": [], "query_string": b"",
                               "session": {CHANNEL_USER_ID_KEY: "channel", CSRF_SESSION_KEY: "csrf"}})
            response = await router.channel_boss_hunt_action(request, "end", "csrf")
            assert response.headers["location"].endswith("result=no-encounter" if replace_boss else "result=ended")
        else:
            command = RaidBossCommands(bot)
            monkeypatch.setattr(command, "get_context", lambda _: ("channel", config))
            ctx = SimpleNamespace(chatter=SimpleNamespace(moderator=True), send=send, reply=AsyncMock())
            await command.end_boss.callback(command, ctx)
        if replace_boss:
            send.assert_not_awaited()
            assert (await original("channel")).boss_type == "magic"
        else:
            send.assert_awaited_once()
            message = send.await_args.args[-1]
            assert "Baron Nashor" in message and "600 damage" in message and "900 points" in message
