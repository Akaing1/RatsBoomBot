from types import SimpleNamespace

import asqlite
import pytest
from twitchio.assets import Asset

from bot.services.channels.chatter_stats import ChatterStatsService
from loyalty.service import PointsService
from bot.shared.commands.stats import StatsCommands
from storage.migrations import MIGRATIONS
from storage.migration_runner import run_migrations
from web.shared.common import templates


class FakeBroadcasters:

    def __init__(self):
        self.items = {
            "channel-1": SimpleNamespace(id="channel-1", login="testchannel", display_name="TestChannel", profile_image_url="https://example.com/channel.png")
        }

    def get_broadcasters(self):
        return self.items


class FakeChatIdentity:

    @staticmethod
    def is_custom_bot(user_id: str) -> bool:
        return False


async def seed_identity(database) -> None:
    async with database.acquire() as connection:
        await connection.execute("INSERT INTO chatter_identities (user_id, login, display_name) VALUES ('user-1', 'alice', 'Alice')")
        await connection.execute("INSERT INTO chatter_channel_observations (broadcaster_id, user_id) VALUES ('channel-1', 'user-1')")


@pytest.mark.asyncio
async def test_chatter_profile_migration_seeds_existing_activity(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "upgrade.db")) as database:
        async with database.acquire() as connection:
            for migration in MIGRATIONS[:12]:
                await migration.run(connection)

            await connection.execute("INSERT INTO chatter_identities (user_id, login, display_name) VALUES ('user-1', 'alice', 'Alice')")
            await connection.execute("INSERT INTO chatter_channel_observations (broadcaster_id, user_id) VALUES ('channel-1', 'user-1')")
            await connection.execute("INSERT INTO viewers (broadcaster_id, user_id, username, points, messages) VALUES ('channel-1', 'user-1', 'alice', 725, 18)")
            await MIGRATIONS[12].run(connection)
            row = await connection.fetchone("SELECT messages_sent, lifetime_points_earned FROM chatter_channel_stats WHERE broadcaster_id = 'channel-1' AND user_id = 'user-1'")

        assert int(row["messages_sent"]) == 18
        assert int(row["lifetime_points_earned"]) == 725


@pytest.mark.asyncio
async def test_chatter_stats_count_every_message_and_only_bot_earned_points(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "stats.db")) as database:
        await run_migrations(database)
        await seed_identity(database)
        bot = SimpleNamespace(bot_id="main-bot")
        service = ChatterStatsService(bot, database, FakeBroadcasters())
        bot.services = SimpleNamespace(chat_identity=FakeChatIdentity())
        payload = SimpleNamespace(broadcaster=SimpleNamespace(id="channel-1"), chatter=SimpleNamespace(id="user-1", name="alice"))

        await service.track_message(payload)
        await service.track_message(payload)

        points = PointsService(bot=None, db=database, chatter_stats=service)
        await points.add_points("channel-1", "user-1", "alice", 100)
        await points.add_points("channel-1", "user-1", "alice", 50, earned=False)

        async with database.acquire() as connection:
            row = await connection.fetchone("SELECT messages_sent, lifetime_points_earned FROM chatter_channel_stats WHERE broadcaster_id = 'channel-1' AND user_id = 'user-1'")

        assert int(row["messages_sent"]) == 2
        assert int(row["lifetime_points_earned"]) == 100


@pytest.mark.asyncio
async def test_channel_message_achievement_counts_only_while_live(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "live-messages.db")) as database:
        await run_migrations(database)
        await seed_identity(database)
        stream_logs = SimpleNamespace(active=False)
        stream_logs.is_active = lambda broadcaster_id: stream_logs.active
        bot = SimpleNamespace(bot_id="main-bot")
        bot.services = SimpleNamespace(chat_identity=FakeChatIdentity(), stream_logs=stream_logs)
        service = ChatterStatsService(bot, database, FakeBroadcasters())
        payload = SimpleNamespace(
            broadcaster=SimpleNamespace(id="channel-1"),
            chatter=SimpleNamespace(id="user-1", name="alice")
        )

        await service.track_message(payload)
        stream_logs.active = True
        await service.track_message(payload)

        async with database.acquire() as connection:
            total = await connection.fetchone(
                "SELECT messages_sent FROM chatter_channel_stats WHERE broadcaster_id='channel-1' AND user_id='user-1'"
            )
            live = await connection.fetchone(
                "SELECT messages FROM channel_live_messages WHERE broadcaster_id='channel-1' AND user_id='user-1'"
            )

        assert int(total["messages_sent"]) == 2
        assert int(live["messages"]) == 1


@pytest.mark.asyncio
async def test_chatter_profiles_aggregate_global_and_channel_activity(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "stats.db")) as database:
        await run_migrations(database)
        await seed_identity(database)

        async with database.acquire() as connection:
            await connection.execute("INSERT INTO chatter_channel_stats (broadcaster_id, user_id, messages_sent, lifetime_points_earned) VALUES ('channel-1', 'user-1', 42, 900)")
            await connection.execute("INSERT INTO viewers (broadcaster_id, user_id, username, points, messages) VALUES ('channel-1', 'user-1', 'alice', 350, 20)")
            await connection.execute("INSERT INTO redeem_claims (broadcaster_id, user_id, username, redeem_type, stream_id) VALUES ('channel-1', 'user-1', 'alice', 'daily', 'stream-1')")
            await connection.execute("INSERT INTO imported_redeem_totals (broadcaster_id, user_id, username, redeem_type, claim_count) VALUES ('channel-1', 'user-1', 'alice', 'daily', 3)")
            await connection.execute("INSERT INTO imported_redeem_totals (broadcaster_id, user_id, username, redeem_type, claim_count) VALUES ('channel-1', 'user-1', 'alice', 'first', 2)")
            await connection.execute("INSERT INTO raid_boss_events (id, broadcaster_id, boss_name, boss_type, boss_tier, max_hp, current_hp, reward_pool, final_hit_reward, status, spawned_at, stream_limit, final_hitter_id, final_hitter_name) VALUES (1, 'channel-1', 'Test Boss', 'melee', 'main', 1000, 0, 500, 100, 'defeated', '2026-09-01T00:00:00+00:00', 3, 'user-1', 'alice')")
            await connection.execute("INSERT INTO raid_boss_attacks (event_id, broadcaster_id, stream_id, user_id, username, damage, attacked_at) VALUES (1, 'channel-1', 'stream-1', 'user-1', 'alice', 275, '2026-09-01T00:01:00+00:00')")
            await connection.execute("INSERT INTO raid_boss_attacks (event_id, broadcaster_id, stream_id, user_id, username, damage, attacked_at) VALUES (1, 'channel-1', 'stream-1', 'user-2', 'bob', 500, '2026-09-01T00:02:00+00:00')")
            await connection.execute("INSERT INTO raid_boss_players (broadcaster_id, user_id, username, equipped_weapon, potion_attacks_remaining, second_wind_charges, berserk_charges, lucky_dice_charges, fools_card_charges) VALUES ('channel-1', 'user-1', 'alice', 'sword', 2, 1, 0, 3, 1)")
            await connection.execute("INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES ('channel-1', 'user-1', 'sword', 1, 12)")
            await connection.execute("INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability) VALUES ('channel-1', 'user-1', 'basic_bow', 2, 15)")
            await connection.execute("INSERT INTO raid_boss_reward_summaries (event_id, broadcaster_id, user_id, username, contribution_points, final_hit_points) VALUES (1, 'channel-1', 'user-1', 'alice', 140, 100)")

        service = ChatterStatsService(SimpleNamespace(bot_id="main-bot"), database, FakeBroadcasters())
        global_profile = await service.get_global_profile("alice")
        channel_profile = await service.get_channel_profile("alice", "testchannel")

        assert global_profile["messages_sent"] == 42
        assert global_profile["damage_dealt"] == 275
        assert global_profile["highest_contribution"] == 275
        assert global_profile["bosses_defeated"] == 1
        assert global_profile["daily_check_ins"] == 4
        assert global_profile["favorite_channel"]["display_name"] == "TestChannel"
        assert global_profile["raid_reward_points"] == 240
        assert global_profile["level"]["total_xp"] == 200
        assert global_profile["level"]["level"] == 1
        assert global_profile["top_contributor_finishes"] == 0
        assert global_profile["recent_raids"][0]["boss_name"] == "Test Boss"
        assert global_profile["recent_raids"][0]["placement"] == 2
        assert global_profile["recent_raids"][0]["participant_count"] == 2
        assert global_profile["recent_raids"][0]["top_contributor"] is False
        assert channel_profile["current_points"] == 350
        assert channel_profile["daily_check_ins"] == 4
        assert channel_profile["firsts"] == 2
        assert channel_profile["raid_reward_points"] == 240
        assert channel_profile["top_contributor_finishes"] == 0
        assert channel_profile["recent_raids"][0]["reward_points"] == 240
        assert channel_profile["recent_raids"][0]["placement"] == 2
        assert channel_profile["recent_raids"][0]["participant_count"] == 2
        assert channel_profile["inventory"][0]["equipped"] == 1
        assert channel_profile["inventory"][1]["item_id"] == "basic_bow"
        assert channel_profile["inventory"][1]["quantity"] == 2
        assert channel_profile["inventory"][1]["broadcaster_id"] == "channel-1"
        assert channel_profile["consumables"] == [
            {"item_id": "power_potion", "display_name": "Power Potion", "quantity": 2},
            {"item_id": "second_wind", "display_name": "Second Wind", "quantity": 1},
            {"item_id": "lucky_dice", "display_name": "Lucky Dice", "quantity": 3},
            {"item_id": "fools_card", "display_name": "The Fool's Card", "quantity": 1}
        ]


@pytest.mark.asyncio
async def test_gamble_win_rate_is_recorded_per_channel_and_aggregated_globally(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "gamble-rate.db")) as database:
        await run_migrations(database)
        await seed_identity(database)
        async with database.acquire() as connection:
            await connection.execute(
                "INSERT INTO chatter_channel_observations (broadcaster_id, user_id) VALUES ('channel-2', 'user-1')"
            )
        broadcasters = FakeBroadcasters()
        broadcasters.items["channel-2"] = SimpleNamespace(
            id="channel-2", login="secondchannel", display_name="SecondChannel", profile_image_url=None
        )
        stats = ChatterStatsService(SimpleNamespace(bot_id="main-bot"), database, broadcasters)
        points = PointsService(bot=None, db=database, chatter_stats=stats)
        await points.setup()
        await points.add_points("channel-1", "user-1", "alice", 1000)
        await points.add_points("channel-2", "user-1", "alice", 1000)

        initial = await stats.get_channel_profile("alice", "testchannel")
        assert initial["gamble_win_rate"] is None
        assert initial["gamble_total"] == 0

        for payout in (20, 20, 0):
            await points.settle_wager("channel-1", "user-1", "alice", bet=10, payout=payout, game="gamble")
        await points.settle_wager("channel-2", "user-1", "alice", bet=10, payout=0, game="gamble")
        await points.settle_wager("channel-1", "user-1", "alice", bet=10, payout=20, game="roulette")
        assert await points.settle_wager("channel-1", "user-1", "alice", bet=5000, payout=0, game="gamble") is None

        first = await stats.get_channel_profile("alice", "testchannel")
        second = await stats.get_channel_profile("alice", "secondchannel")
        global_profile = await stats.get_global_profile("alice")

        assert (first["gamble_wins"], first["gamble_total"]) == (2, 3)
        assert first["gamble_win_rate"] == pytest.approx(66.6667)
        assert (second["gamble_wins"], second["gamble_total"], second["gamble_win_rate"]) == (0, 1, 0)
        assert (global_profile["gamble_wins"], global_profile["gamble_total"], global_profile["gamble_win_rate"]) == (2, 4, 50)


@pytest.mark.asyncio
async def test_global_profile_refreshes_and_caches_twitch_profile_image(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "profile-image.db")) as database:
        await run_migrations(database)
        await seed_identity(database)
        calls = []

        async def fetch_user(*, id):
            calls.append(id)
            return SimpleNamespace(profile_image=Asset("https://example.com/alice.png", http=None))

        bot = SimpleNamespace(bot_id="main-bot", fetch_user=fetch_user)
        service = ChatterStatsService(bot, database, FakeBroadcasters())
        first = await service.get_global_profile("alice")
        second = await service.get_global_profile("alice")

        assert first["identity"]["profile_image_url"] == "https://example.com/alice.png"
        assert second["identity"]["profile_image_url"] == "https://example.com/alice.png"
        assert calls == ["user-1"]

        async with database.acquire() as connection:
            saved = await connection.fetchone("SELECT profile_image_url,profile_image_updated_at FROM chatter_identities WHERE user_id='user-1'")

        assert saved["profile_image_url"] == "https://example.com/alice.png"
        assert saved["profile_image_updated_at"] is not None


@pytest.mark.asyncio
async def test_stats_and_me_link_to_channel_and_global_profiles(monkeypatch) -> None:
    replies = []
    identity = {"login": "alice", "display_name": "Alice"}
    services = SimpleNamespace(
        features=SimpleNamespace(is_global_command_enabled=lambda broadcaster_id, command: True),
        chatter_stats=SimpleNamespace(resolve_identity=lambda value: None),
        broadcasters=FakeBroadcasters(),
    )

    async def resolve_identity(value: str):
        assert value == "user-1"
        return identity

    services.chatter_stats.resolve_identity = resolve_identity
    bot = SimpleNamespace(services=services)
    context = SimpleNamespace(chatter=SimpleNamespace(id="user-1", name="alice"), broadcaster=SimpleNamespace(id="channel-1"), reply=lambda message: None)

    async def reply(message: str) -> None:
        replies.append(message)

    context.reply = reply
    monkeypatch.setattr("bot.shared.commands.stats.settings.PUBLIC_BASE_URL", "https://ratsboombot.com")
    component = StatsCommands(bot)

    await component.stats.callback(component, context)
    await component.me.callback(component, context)

    assert replies == [
        "Your stats in TestChannel: https://ratsboombot.com/chatters/alice/channels/testchannel",
        "Your RatsBoomBot profile: https://ratsboombot.com/chatters/alice",
    ]


def test_chatter_profile_templates_compile() -> None:
    for template_name in ("public/chatter_profile.html", "public/chatter_channel_profile.html", "public/chatter_not_found.html"):
        assert templates.env.get_template(template_name) is not None


@pytest.mark.asyncio
async def test_disconnected_channel_hidden_without_losing_history(tmp_path) -> None:
    async with asqlite.create_pool(str(tmp_path / "disconnected.db")) as database:
        await run_migrations(database)
        await seed_identity(database)
        async with database.acquire() as connection:
            await connection.execute("INSERT INTO chatter_channel_stats (broadcaster_id, user_id, messages_sent) VALUES ('channel-1', 'user-1', 76)")
        broadcasters = FakeBroadcasters()
        service = ChatterStatsService(SimpleNamespace(bot_id="main-bot"), database, broadcasters)
        connected = await service.get_global_profile("alice")
        assert len(connected["channels"]) == 1
        saved = broadcasters.items.pop("channel-1")
        disconnected = await service.get_global_profile("alice")
        assert disconnected["channels"] == []
        assert disconnected["favorite_channel"] is None
        assert disconnected["messages_sent"] == connected["messages_sent"] == 76
        broadcasters.items["channel-1"] = saved
        reconnected = await service.get_global_profile("alice")
        assert reconnected["channels"] == connected["channels"]


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["me", "stats"])
@pytest.mark.parametrize("target", ["bob", "@BoB", "  @bob  "])
async def test_profile_commands_accept_other_chatters(monkeypatch, command, target) -> None:
    from unittest.mock import AsyncMock

    resolver = AsyncMock(return_value={"login": "bob", "display_name": "Bob"})
    bot = SimpleNamespace(services=SimpleNamespace(
        features=SimpleNamespace(is_global_command_enabled=lambda *args: True),
        chatter_stats=SimpleNamespace(resolve_identity=resolver),
        broadcasters=FakeBroadcasters(),
    ))
    ctx = SimpleNamespace(chatter=SimpleNamespace(id="user-1", name="alice"),
                          broadcaster=SimpleNamespace(id="channel-1"), reply=AsyncMock())
    monkeypatch.setattr("bot.shared.commands.stats.settings.PUBLIC_BASE_URL", "https://ratsboombot.com/")
    component = StatsCommands(bot)

    await getattr(component, command).callback(component, ctx, target=target)

    resolver.assert_awaited_once_with(target.strip().removeprefix("@").strip())
    expected = ("bob's RatsBoomBot profile: https://ratsboombot.com/chatters/bob" if command == "me"
                else "bob's stats in TestChannel: https://ratsboombot.com/chatters/bob/channels/testchannel")
    ctx.reply.assert_awaited_once_with(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["me", "stats"])
@pytest.mark.parametrize("target", ["unknown", "@", " "])
async def test_profile_commands_do_not_link_to_caller_for_unknown_targets(command, target) -> None:
    from unittest.mock import AsyncMock

    bot = SimpleNamespace(services=SimpleNamespace(
        features=SimpleNamespace(is_global_command_enabled=lambda *args: True),
        chatter_stats=SimpleNamespace(resolve_identity=AsyncMock(return_value=None)),
        broadcasters=FakeBroadcasters(),
    ))
    ctx = SimpleNamespace(chatter=SimpleNamespace(id="user-1", name="alice"),
                          broadcaster=SimpleNamespace(id="channel-1"), reply=AsyncMock())
    component = StatsCommands(bot)

    await getattr(component, command).callback(component, ctx, target=target)

    ctx.reply.assert_awaited_once_with("I can't find a RatsBoomBot profile for that chatter yet.")


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["me", "stats"])
async def test_targeted_profile_commands_respect_feature_toggle(command) -> None:
    from unittest.mock import AsyncMock

    resolver = AsyncMock()
    bot = SimpleNamespace(services=SimpleNamespace(
        features=SimpleNamespace(is_global_command_enabled=lambda *args: False),
        chatter_stats=SimpleNamespace(resolve_identity=resolver),
    ))
    ctx = SimpleNamespace(chatter=SimpleNamespace(id="user-1", name="alice"),
                          broadcaster=SimpleNamespace(id="channel-1"), reply=AsyncMock())
    component = StatsCommands(bot)

    await getattr(component, command).callback(component, ctx, target="@bob")

    resolver.assert_not_awaited()
    ctx.reply.assert_not_awaited()


def test_recent_raids_limit_applies_to_distinct_participating_finished_events():
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE raid_boss_events(id INTEGER PRIMARY KEY, broadcaster_id, boss_name, boss_tier, status, spawned_at);
            CREATE TABLE raid_boss_contributions(event_id, user_id, damage);
            CREATE TABLE raid_boss_reward_summaries(event_id, user_id, contribution_points, final_hit_points, bonus_points);
            INSERT INTO raid_boss_reward_summaries VALUES(7,'alice',10,20,30);
        """)
        for event in range(1, 11):
            channel = "b" if event == 8 else "a"
            status = "active" if event == 9 else "failed" if event == 7 else "defeated"
            db.execute("INSERT INTO raid_boss_events VALUES (?,?,'Boss','main',?,'now')", (event, channel, status))
            db.execute("INSERT INTO raid_boss_contributions VALUES (?, 'bob', 5)", (event,))
            if event != 10:
                db.executemany("INSERT INTO raid_boss_contributions VALUES (?, 'alice', ?)", [(event, 2), (event, 3)])
        recent = ChatterStatsService._recent_raids_query
        all_rows = db.execute(recent(), ("alice", "alice", "alice")).fetchall()
        rows = db.execute(recent(channel=True), ("alice", "a", "alice", "alice")).fetchall()
        assert [row["id"] for row in all_rows] == [8, 7, 6, 5, 4]
        assert [row["id"] for row in rows] == [7, 6, 5, 4, 3]
        assert rows[0]["reward_points"] == 60
        assert all(row["placement"] == 1 and row["participant_count"] == 2 and row["damage"] == 5 for row in rows)


@pytest.mark.asyncio
async def test_top_finishes_count_all_completed_events_and_scope_shared_damage(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "finishes.db")) as db:
        await run_migrations(db)
        await seed_identity(db)
        async with db.acquire() as conn:
            await conn.executemany("""
                INSERT INTO raid_boss_events
                  (id, broadcaster_id, boss_name, boss_type, max_hp, current_hp, reward_pool,
                   final_hit_reward, status, spawned_at, stream_limit)
                VALUES (?, ?, 'Boss', 'melee', 1000, 0, 500, 100, ?, '2026-09-01', 3)
            """, [
                (1, "channel-2", "defeated"), (2, "channel-1", "failed"),
                (3, "channel-1", "active"), (4, "channel-1", "defeated"),
                (5, "channel-1", "defeated"), (6, "channel-1", "failed"),
                *((event, "channel-1", "defeated") for event in range(7, 12)),
            ])
            await conn.executemany("""
                INSERT INTO raid_boss_attacks
                    (event_id, broadcaster_id, stream_id, user_id, username, damage, attacked_at)
                VALUES (?, ?, ?, ?, 'player', ?, '2026-09-01')
            """, [
                # Imported contributions belong to channel-1 despite the different host.
                (1, "channel-1", "s", "user-1", 20), (1, "channel-1", "s", "other", 60),
                (2, "channel-2", "s", "other", 26),
                (3, "channel-1", "s", "user-1", 500),
                (4, "channel-1", "s", "user-1", 20), (4, "channel-2", "t", "user-1", 30),
                (4, "channel-1", "s", "other", 40),
                (5, "channel-2", "s", "user-1", 0), (5, "channel-1", "s", "other", 0),
                (6, "channel-1", "s", "other", 10),
                *((event, "channel-1", "s", "user-1", 1) for event in range(7, 12)),
            ])
            await conn.executemany("""
                INSERT INTO raid_boss_bonus_contributions
                VALUES (?, 's', 'other', 1, 'channel-1', 'user-1', 'old-name', ?)
            """, [(1, 40), (2, 25)])

        service = ChatterStatsService(None, db, FakeBroadcasters())
        overall = await service.get_global_profile("alice")
        local = await service.get_channel_profile("alice", "testchannel")
        # Five recent wins plus the older tie, cross-channel lead, and zero tie.
        assert overall["top_contributor_finishes"] == 8
        # Channel-1 counts the older tie and the bonus-only win, but neither 4 nor 5.
        assert local["top_contributor_finishes"] == 7
        assert len(overall["recent_raids"]) == len(local["recent_raids"]) == 5
