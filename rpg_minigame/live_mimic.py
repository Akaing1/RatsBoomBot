"""Runtime lifecycle for the shared 2026 holiday encounter."""

import asyncio
import logging
import random
from datetime import UTC, datetime

from rpg_minigame import mistletoe
from rpg_minigame.config import RaidBossConfig
from storage.transactions import immediate_transaction

LOGGER = logging.getLogger("RatBoomBot")


class LiveMimic:
    def start_holiday_clock(self):
        if self.holiday_clock is None or self.holiday_clock.done():
            self.holiday_clock = asyncio.create_task(self._holiday_clock(), name="mistletoe-mimic")

    async def _holiday_clock(self):
        while True:
            now = datetime.now(UTC)
            if now < mistletoe.START:
                await asyncio.sleep((mistletoe.START - now).total_seconds())
                continue
            try:
                if now >= mistletoe.END:
                    async with self._shared_inventory_lock, self.db.acquire() as connection, immediate_transaction(connection):
                        await connection.execute("DELETE FROM snowball_state_2026")
                        event = await connection.fetchone("SELECT * FROM raid_boss_events WHERE boss_tier='mimic' AND status='active'")
                        if event:
                            await self.settle_mimic(connection, event["id"], event["current_hp"])
                    if event:
                        await self.announce_mimic("The Mistletoe Mimic escaped! Finale points and participation tickets have been delivered.")
                    return
                for channel in list(self.bot.services.stream_logs.active_sessions):
                    if self.is_enabled(channel):
                        await self.join_mimic(str(channel))
            except Exception:
                LOGGER.exception("Holiday encounter synchronization failed")
            await asyncio.sleep(15)

    async def announce_mimic(self, message):
        async with self.db.acquire() as connection:
            channels = await connection.fetchall("SELECT broadcaster_id FROM mimic_channels")
        for row in channels:
            channel = row["broadcaster_id"]
            if self._active_stream_id(channel):
                await self.send_announcement(channel, message, "purple")

    async def join_mimic(self, channel):
        async with self._shared_inventory_lock:
            async with self.db.acquire() as connection:
                event = await connection.fetchone("SELECT id,status FROM raid_boss_events WHERE boss_tier='mimic'")
                joined = await connection.fetchone("SELECT 1 FROM mimic_channels WHERE broadcaster_id=?", (channel,))
            if joined or (event and event["status"] != "active"):
                return
            await self.resolve(channel, defeated=True, takeover=True)
            await self.cancel_announcements(channel)
            async with self.db.acquire() as connection, immediate_transaction(connection):
                if not event:
                    await connection.execute("""
                        INSERT INTO raid_boss_events(broadcaster_id,boss_name,boss_type,boss_tier,max_hp,current_hp,
                            reward_pool,final_hit_reward,stream_limit,spawned_at)
                        VALUES ('holiday-2026','Mistletoe Mimic','magic','mimic',?,?,0,0,0,?)
                    """, (mistletoe.MAX_HP, mistletoe.MAX_HP, mistletoe.START.isoformat()))
                await connection.execute("INSERT INTO mimic_channels SELECT ?,id FROM raid_boss_events WHERE boss_tier='mimic'", (channel,))
            await self.send_announcement(channel, "The presents have teeth! The Mistletoe Mimic has swallowed the local hunt. Your attack is refreshed! Use !raid attack against the shared 500,000 HP boss. Chat to receive two Power Potion uses and a Second Wind!", "purple")
            await self.start_reminders(channel)

    async def gift_mimic_supplies(self, channel, user, name):
        async with self.db.acquire() as connection, immediate_transaction(connection):
            claimed = await connection.fetchone("""
                INSERT OR IGNORE INTO mimic_gifts SELECT mimic_channels.broadcaster_id,? FROM mimic_channels
                JOIN raid_boss_events ON id=event_id WHERE mimic_channels.broadcaster_id=? AND status='active'
                RETURNING user_id
            """, (user, channel))
            if claimed:
                await self._ensure_player(connection, channel, user, name)
                await connection.execute("""
                    UPDATE raid_boss_players SET potion_attacks_remaining=potion_attacks_remaining+2,
                    second_wind_charges=second_wind_charges+1 WHERE broadcaster_id=? AND user_id=?
                """, (channel, user))

    async def mimic_hit(self, connection, channel, user, damage):
        if damage:
            await connection.execute("""
                INSERT INTO mistletoe_2026_contributions VALUES (?,?,?)
                ON CONFLICT(broadcaster_id,user_id) DO UPDATE SET damage=damage+excluded.damage
            """, (channel, user, damage))

    async def pay_mimic_channels(self, connection, event_id, points):
        for row in await connection.fetchall("""
            SELECT broadcaster_id,user_id,MAX(username) AS username FROM raid_boss_contributions
            WHERE event_id=? GROUP BY broadcaster_id,user_id
        """, (event_id,)):
            await self._add_points(connection, row["broadcaster_id"], row["user_id"], row["username"], points)

    async def settle_mimic(self, connection, event_id, hp):
        from rpg_minigame.service import BLESSED_UNIQUE_WEAPON_TYPES
        settled = await connection.fetchone("""
            UPDATE raid_boss_events SET rewards_paid=1,status=? WHERE id=? AND rewards_paid=0 RETURNING id
        """, ("defeated" if hp == 0 else "failed", event_id))
        if not settled:
            return
        ranks = await connection.fetchall("""
            SELECT user_id,SUM(damage) AS total,MIN(broadcaster_id) AS source
            FROM mistletoe_2026_contributions GROUP BY user_id ORDER BY total DESC,user_id
        """)
        for rank, row in enumerate(ranks, 1):
            user = row["user_id"]
            reward = mistletoe.finale_reward(hp, rank)
            channels = await connection.fetchall("""
                SELECT broadcaster_id,MAX(username) AS name FROM raid_boss_contributions
                WHERE event_id=? AND user_id=? GROUP BY broadcaster_id
            """, (event_id, user))
            for entry in channels:
                await self._add_points(connection, entry["broadcaster_id"], user, entry["name"], reward.points_per_participating_channel)
            for _ in range(reward.global_pet_tickets):
                await connection.execute("INSERT INTO pet_summon_tickets(user_id,broadcaster_id) VALUES (?,?)", (user,row["source"]))
            if reward.guaranteed_mythicals:
                pool = sorted(BLESSED_UNIQUE_WEAPON_TYPES)
                weapon = random.choice(pool)
                config = RaidBossConfig()
                await self._add_weapon_copy(connection, "", user, weapon, self.weapon_max_durability(weapon, config))
                if random.random() < reward.extra_unowned_mythical_chance:
                    owned = await connection.fetchall("SELECT item_id FROM raid_boss_inventory WHERE broadcaster_id='' AND user_id=? AND quantity>0", (user,))
                    missing = sorted(set(pool) - {item["item_id"] for item in owned})
                    if missing:
                        weapon = random.choice(missing)
                        await self._add_weapon_copy(connection, "", user, weapon, self.weapon_max_durability(weapon, config))
