from datetime import datetime, timezone

import asqlite
import pytest

from loyalty.service import PointsService
from storage.migration_runner import run_migrations
from storage.recap import yearly_recap


@pytest.mark.asyncio
async def test_year_boundaries_activity_and_unlocks(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "year.db")) as db:
        await run_migrations(db)
        async with db.acquire() as c:
            await c.execute("""
                INSERT INTO recap_daily (user_id, day, broadcaster_id, messages, points_received) VALUES
                ('u','2026-12-31','a',100,0), ('u','2027-01-01','b',2,0),
                ('u','2027-01-01','a',6,0), ('u','2027-01-02','b',1,0),
                ('u','2027-01-03','c',0,40), ('u','2027-12-31','b',1,0),
                ('u','2028-01-01','a',100,0), ('other','2027-01-01','a',200,0)
            """)
            await c.execute("""
                INSERT INTO achievement_unlocks(user_id,achievement_id,tier,unlocked_at) VALUES
                ('u','explorer',1,NULL), ('u','explorer',2,'2027-01-01 00:00:00'),
                ('u','explorer',3,'2027-12-31 23:59:59'), ('u','explorer',4,'2028-01-01 00:00:00')
            """)
            r = await yearly_recap(c, "u", 2027)
            assert (r["active_days"], r["longest_streak"], r["messages"]) == (3, 2, 10)
            assert r["community_days"] == {"a": 1, "b": 3}
            assert r["home_channel"] == "b" and r["points_received"] == 40
            assert (r["achievements"], r["tiers_unlocked"], r["tiers_by_level"]) == (1, 2, {2: 1, 3: 1})
            assert (await yearly_recap(c, "unknown", 2027))["home_channel"] is None


@pytest.mark.asyncio
async def test_presence_gifts_and_wagers(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "activity.db")) as db:
        await run_migrations(db)
        points = PointsService(None, db)
        await points.setup()
        await points.add_points("a", "u", "viewer", 100, earned=False)
        assert await points.transfer_points("a", "u", "v", "friend", 40) == 60
        assert await points.transfer_points("a", "u", "v", "friend", 80) is None
        for payout in (30, 20, 0):
            await points.settle_wager("a", "u", "viewer", 10, payout, game="gamble")
        await points.settle_wager("a", "u", "viewer", 10, 20)  # roulette
        async with db.acquire() as c:
            await c.execute("""
                INSERT INTO passive_point_payouts (broadcaster_id,stream_id,interval_started_at,user_id,points)
                VALUES ('a','s',unixepoch('now','start of year')+120,'u',15),
                       ('a','s',unixepoch('now','start of year')+240,'u',15),
                       ('a','t',unixepoch('now','start of year')+360,'u',15)
            """)
            await c.execute("""
                INSERT INTO redeem_claims (broadcaster_id,user_id,username,redeem_type,stream_id)
                VALUES ('a','u','viewer','daily','s'), ('a','u','viewer','first','s')
            """)
            year = datetime.now(timezone.utc).year
            r = await yearly_recap(c, "u", year)
            assert (r["watch_minutes"], r["streams"], r["check_ins"]) == (6, 2, 1)
            assert (r["gambling_won"], r["gambling_lost"], r["gambling_net"], r["biggest_win"]) == (40, 10, 30, 20)
            assert (r["wager_wins"], r["wager_losses"]) == (3, 1)
            assert (r["wins"], r["losses"], r["points_given"]) == (2, 1, 40)
            assert (await yearly_recap(c, "v", year))["points_received"] == 40


@pytest.mark.asyncio
async def test_boss_credit(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "boss.db")) as db:
        await run_migrations(db)
        async with db.acquire() as c:
            for tier in ("mini", "tutorial", "mimic"):
                event = await c.fetchone("""
                    INSERT INTO raid_boss_events (broadcaster_id,boss_name,boss_type,boss_tier,max_hp,
                        current_hp,reward_pool,final_hit_reward,spawned_at,stream_limit)
                    VALUES ('a','boss','magic',?,1000,0,1000,10,CURRENT_TIMESTAMP,3) RETURNING id
                """, (tier,))
                for stream, damage in (("s", 400), ("t", 500), ("x", 0)):
                    await c.execute("""
                        INSERT INTO raid_boss_attacks(event_id,broadcaster_id,stream_id,user_id,username,
                            damage,attack_number,attacked_at,critical_hit) VALUES (?,'a',?,'u','viewer',?,1,CURRENT_TIMESTAMP,?)
                    """, (event["id"], stream, damage, int(stream == "s")))
                await c.execute("""
                    INSERT INTO raid_boss_bonus_contributions(event_id, stream_id, attacker_user_id,
                        attack_number, broadcaster_id, user_id, username, damage)
                    VALUES (?, 's', 'u', 1, 'a', 'v', 'bearer', 100)
                """, (event["id"],))
                await c.execute("""
                    INSERT INTO raid_boss_reward_summaries(event_id,broadcaster_id,user_id,username,contribution_points)
                    VALUES (?, 'a','u','viewer',100)
                """, (event["id"],))
                await c.execute("UPDATE raid_boss_reward_summaries SET final_hit_points=10 WHERE event_id=?", (event["id"],))
                await c.execute("UPDATE raid_boss_events SET status='defeated', final_hitter_id='u'")
            year = datetime.now(timezone.utc).year
            r = await yearly_recap(c, "u", year)
            assert (r["boss_damage"], r["boss_attacks"], r["biggest_hit"]) == (900, 2, 500)
            assert (r["bosses_defeated"], r["final_hits"]) == (1, 1)
            assert (r["boss_rewards"], r["critical_hits"]) == (110, 1)
            assert {tuple(row) for row in await c.fetchall(
                "SELECT kind, subject, amount FROM recap_counts WHERE user_id='u'")} == {
                ("boss_rank","1",1), ("boss_type","magic",2)}
            v = await yearly_recap(c, "v", year)
            assert (v["boss_damage"], v["boss_attacks"], v["bosses_defeated"]) == (100, 0, 1)


@pytest.mark.asyncio
async def test_overlapping_channels_and_unique_daily_claims(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "overlap.db")) as db:
        await run_migrations(db)
        async with db.acquire() as c:
            for channel, seconds in (("a", 0), ("a", 120), ("b", 120), ("b", 240), ("b", 600)):
                await c.execute("""
                    INSERT INTO passive_point_payouts(broadcaster_id,stream_id,interval_started_at,user_id,points)
                    VALUES(?,'s',unixepoch('now','start of year')+?,'u',15)
                """, (channel, seconds))
            await c.execute("""
                INSERT INTO recap_categories VALUES('a','s',unixepoch('now','start of year'),'Music')
            """)
            await c.execute("""
                INSERT INTO redeem_claims (broadcaster_id,user_id,username,redeem_type,stream_id)
                VALUES ('a','u','viewer','daily','s'), ('b','u','viewer','daily','s')
            """)
            year = datetime.now(timezone.utc).year
            r = await yearly_recap(c, "u", year)
            assert (r["watch_minutes"], r["longest_session_minutes"]) == (8, 6)
            assert (r["check_ins"], r["check_in_days"]) == (2, 1)
            assert r["channel_attendance"]["a"]["watch_minutes"] == 4
            assert r["channel_attendance"]["b"]["watch_minutes"] == 6
            assert r["category_channel_minutes"] == {"Music": 2}
            assert (await yearly_recap(c, "u", year - 1))["watch_minutes"] == 0


@pytest.mark.asyncio
async def test_all_in_duels_and_gift_recipients(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "bets.db")) as db:
        await run_migrations(db)
        points = PointsService(None, db)
        await points.add_points("a", "u", "viewer", 100, earned=False)
        assert await points.settle_wager("a", "u", "viewer", 100, 200, color="red") == 200
        assert await points.settle_wager("a", "u", "viewer", 200, 0, game="gamble") == 0
        assert await points.settle_wager("a", "u", "viewer", 300, 0, color="black") is None
        await points.add_points("a", "u", "viewer", 50, earned=False)
        for _ in range(12):
            await points.settle_wager("a", "u", "viewer", 1, 0, game="roulette")
        await points.add_points("a", "v", "friend", 5, earned=False)
        await points.transfer_points("a", "u", "v", "friend", 5, duel=True)
        await points.transfer_points("a", "u", "v", "friend", 7)
        async with db.acquire() as c:
            r = await yearly_recap(c, "u", datetime.now(timezone.utc).year)
            assert (r["all_ins"], r["zero_balances"], r["wagered"], r["biggest_bet"]) == (2, 1, 312, 200)
            assert (r["points_given"], r["peak_balance"]) == (7, 200)
            assert [tuple(row) for row in await c.fetchall(
                "SELECT win_record, loss_record FROM recap_wagers")] == [(1, 13), (1, 13)]
            items = {tuple(row) for row in await c.fetchall("SELECT user_id,kind,subject,amount FROM recap_counts")}
            assert items == {("u","duel_loss","v",1), ("v","duel_win","u",1), ("u","gift","v",7),
                             ("u","roulette","red",1), ("u","recovery","peak",50)}


@pytest.mark.asyncio
async def test_chat_and_pet_dimensions(tmp_path):
    from types import SimpleNamespace as NS
    from bot.services.channels.live_chat import ChatSegment, LiveChatService
    from bot.services.channels.chatter_stats import ChatterStatsService
    from pets.service import PetService

    async with asqlite.create_pool(str(tmp_path / "extras.db")) as db:
        await run_migrations(db)
        live = LiveChatService(db)
        live.seventv_global_emotes["wave"] = ChatSegment("emote", "wave", "url", "7tv")
        stats = ChatterStatsService(NS(bot_id="bot", services=NS(
            chat_identity=NS(is_custom_bot=lambda uid: False), live_chat=live)), db, None)
        msg = NS(broadcaster=NS(id="a"), chatter=NS(id="u", name="viewer"), fragments=[
            NS(type="mention", text="@someone", mention=NS(id="v")),
            NS(type="text", text=" arbitrary words wave wave "),
            NS(type="emote", text="Kappa", emote=NS(id="25"))])
        await stats.track_message(msg)
        await stats.record_command(msg, "raid attack")
        pets = PetService(db)
        await pets.grant_bat("u")
        async with db.acquire() as c:
            for window in (120, 120, 240):
                await pets.award_watch_xp("u", window, c)
            assert (await c.fetchone("SELECT pet_xp FROM recap_daily WHERE broadcaster_id=''"))[0] == 20
            items = {tuple(row) for row in await c.fetchall("SELECT kind,subject,amount FROM recap_counts")}
            assert len(items) == 6
            assert {("mention","v",1), ("7tv_emote","wave",2), ("twitch_emote","Kappa",1),
                    ("pet_minutes","dungeon_bat",4), ("command","raid attack",1)} <= items
