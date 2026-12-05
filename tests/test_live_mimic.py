import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from datetime import UTC, datetime, timedelta

import asqlite

from rpg_minigame import mistletoe
from rpg_minigame.config import RaidBossConfig
from rpg_minigame.service import RaidBossService
from storage.migration_runner import run_migrations
from storage.transactions import immediate_transaction


class LiveMimicTest(unittest.IsolatedAsyncioTestCase):
    async def test_cross_channel_takeover_and_settlement(self):
        with tempfile.TemporaryDirectory() as directory:
            async with asqlite.create_pool(str(Path(directory) / "bot.db")) as db:
                await run_migrations(db)
                game = RaidBossService(None, db)
                game.start_reminders = AsyncMock()
                config = RaidBossConfig(base_damage_min=100, base_damage_max=100, critical_chance=0)
                await game.spawn("A", "magic", config)
                await game.attack("A", "streamA", "viewer", "rat", config)
                for channel in ("A","B","A"):
                    await game.join_mimic(channel)
                a = await game.get_active_event("A")
                self.assertEqual(a.id, (await game.get_active_event("B")).id)
                with patch.object(mistletoe, "END", datetime.now(UTC) + timedelta(days=1)):
                    result = await game.attack("A", "streamA", "viewer", "rat", config)
                    self.assertGreater(result.damage, 0)
                    async with db.acquire() as conn:
                        await conn.execute("UPDATE raid_boss_events SET current_hp=1 WHERE id=?", (a.id,))
                    result = await game.attack("B", "streamB", "viewer", "rat", config)
                    self.assertTrue(result.defeated)
                async with db.acquire() as conn, immediate_transaction(conn):
                    await game.settle_mimic(conn, a.id, 0)
                    rows = await conn.fetchall("SELECT broadcaster_id,points FROM viewers WHERE user_id='viewer' ORDER BY broadcaster_id")
                    self.assertEqual(rows[1]["points"], 130000)
                    self.assertGreater(rows[0]["points"], rows[1]["points"])
                    self.assertEqual((await conn.fetchone("SELECT COUNT(*) n FROM pet_summon_tickets"))["n"], 3)
                    self.assertEqual((await conn.fetchone("SELECT COUNT(*) n FROM mimic_gifts"))["n"], 2)
                    self.assertIsNotNone(await conn.fetchone("SELECT 1 FROM raid_boss_inventory WHERE broadcaster_id=''"))
