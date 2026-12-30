import asyncio

import asqlite

from loyalty.service import PointsService
from storage.migration_runner import run_migrations


async def test_competing_wagers_stop_at_zero(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "wagers.db"), size=4) as db:
        await run_migrations(db)
        points = PointsService(None, db)
        await points.add_points("c", "a", "alice", 100, earned=False)
        results = await asyncio.gather(*(
            points.settle_wager("c", "a", "alice", 1, 0, game="roulette") for _ in range(200)
        ))
        assert sorted(value for value in results if value is not None) == list(range(100))
        assert await points.get_points("c", "a") == 0
        async with db.acquire() as conn:
            assert (await conn.fetchone("SELECT points_lost FROM gambling_loss_totals"))[0] == 100
