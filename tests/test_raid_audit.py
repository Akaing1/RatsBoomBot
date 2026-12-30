import asyncio

import asqlite

from rpg_minigame.config import RaidBossConfig
from rpg_minigame.service import RaidBossService
from storage.migration_runner import run_migrations


async def test_renaming_does_not_change_rewards_or_drop_count(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as db:
        await run_migrations(db)
        config = RaidBossConfig(
            enabled=True, critical_chance=0, max_hp=300, final_hit_reward=0, base_damage_min=100,
            base_damage_max=100, reward_points_per_hp=1, basic_weapon_drop_chance=1,
            top_contributor_unique_drop_chance=0, blessed_unique_drop_chance=0,
        )
        service = RaidBossService(None, db)
        rewards = []
        for channel, name in [("a", "alice"), ("b", "alex")]:
            await service.spawn(channel, "melee", config)
            await service.attack(channel, "1", "one", "alice", config)
            await service.attack(channel, "2", "one", name, config)
            result = await service.attack(channel, "2", "two", "zoe", config)
            assert len(result.drops) == 2
            async with db.acquire() as conn:
                rows = await conn.fetchall(
                    "SELECT user_id, contribution_points FROM raid_boss_reward_summaries "
                    "WHERE broadcaster_id = ? ORDER BY user_id", (channel,)
                )
            rewards.append([tuple(row) for row in rows])
        assert rewards[0] == rewards[1] == [("one", 225), ("two", 150)]


async def test_last_sale_and_equip_are_serialized(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "raid.db")) as db:
        await run_migrations(db)
        service = RaidBossService(None, db)
        config = RaidBossConfig(enabled=True)
        async with db.acquire() as conn:
            await conn.execute("INSERT INTO viewers(broadcaster_id,user_id,username,points) VALUES ('x','one','alice',100000)")
        args = ("x", "one", "alice", "sword")
        assert await service.buy(*args, config) == "purchased"
        await asyncio.gather(service.sell(*args, config), *(service.equip(*args) for _ in range(20)))
        async with db.acquire() as conn:
            row = await conn.fetchone("SELECT equipped_weapon FROM raid_boss_players WHERE user_id='one'")
            if row[0]:
                assert (await service.get_inventory("x", "one"))[0]
            await conn.execute("UPDATE raid_boss_players SET equipped_weapon='basic_sword'")
            await conn.execute("UPDATE raid_boss_inventory SET quantity=0")
        assert (await service._get_player("x", "one"))["equipped_weapon"] is None


def test_pact_and_two_dice_scale_the_damage_range():
    config = RaidBossConfig(base_damage_min=10, base_damage_max=100, ancient_pact_ceiling_bonus=20,
                            lucky_dice_floor_multiplier=2, lucky_dice_ceiling_multiplier=1.5)
    assert RaidBossService.damage_range(config, False, 0) == (10, 100)
    assert RaidBossService.damage_range(config, True, 2) == (40, 270)


def test_favorites_then_developers_then_category_rotation():
    from web.channel.routers.dashboard import rank_raid_channels

    rows = [dict(id=i, dev_priority=i == 3, viewers=i, category=i // 3) for i in range(6)]
    ranked = rank_raid_channels(rows, "viewers_desc", {0}, True)
    assert [row["id"] for row in ranked] == [0, 3, 5, 2, 4, 1]
    assert [row["id"] for row in rows] == list(range(6))


async def test_duplicate_attacks_under_contention(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "attacks.db")) as db:
        await run_migrations(db)
        service = RaidBossService(None, db)
        config = RaidBossConfig(enabled=True, critical_chance=0, max_hp=100000, base_damage_min=100, base_damage_max=100)
        await service.spawn("x", "melee", config)
        attempts = await asyncio.gather(*(
            service.attack("x", "same-stream", str(i % 8), "viewer", config) for i in range(64)
        ))
        assert sum(not result.error for result in attempts) == 8
        async with db.acquire() as conn:
            rows = await conn.fetchall("SELECT user_id, COUNT(*) FROM raid_boss_attacks GROUP BY user_id")
        assert len(rows) == 8 and all(row[1] == 1 for row in rows)


async def test_tied_damage_uses_stable_viewer_ids(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "ties.db")) as db:
        await run_migrations(db)
        service = RaidBossService(None, db)
        config = RaidBossConfig(enabled=True, critical_chance=0, max_hp=300, base_damage_min=100, base_damage_max=100)
        await service.spawn("c", "melee", config)
        await service.attack("c", "s", "2", "alice", config)
        await service.attack("c", "s", "1", "zoe", config)
        assert await service.get_leaderboard("c") == [("zoe", 100), ("alice", 100)]
