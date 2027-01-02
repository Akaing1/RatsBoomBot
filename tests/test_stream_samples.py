import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asqlite
import pytest

from bot.services.channels import broadcaster
from storage import stream_samples as samples
from storage.migrations.core.v111_stream_samples import migrate


NOW = int(datetime(2026, 1, 1, 12, tzinfo=UTC).timestamp())
DAY = datetime.fromtimestamp(NOW, UTC).date()


def live(count, identity="1", owner="31"):
    return SimpleNamespace(id=identity, user=SimpleNamespace(id=owner), viewer_count=count)


@pytest.fixture
async def pool(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "samples.db")) as db:
        async with db.acquire() as conn:
            await conn.execute("BEGIN")
            await migrate(conn)
            await conn.rollback()
            assert not await conn.fetchone("SELECT 1 FROM sqlite_master WHERE name='stream_samples'")
            await migrate(conn)
        yield db


async def test_refresh_only_existing_requests_and_consent(pool, monkeypatch):
    fetch = AsyncMock(return_value=live(44))
    bot = SimpleNamespace(create_partialuser=lambda _: SimpleNamespace(fetch_stream=fetch))
    service = broadcaster.BroadcasterService(bot, ["31"], db=pool)
    clock = SimpleNamespace(seconds=NOW)
    monkeypatch.setattr(broadcaster, "time", SimpleNamespace(time=lambda: clock.seconds))
    await service.refresh_live_statuses()
    monkeypatch.setattr(samples, "ENABLED", True)
    await service.refresh_live_statuses()
    monkeypatch.setattr(samples, "OPTED_IN", frozenset({"31"}))
    assert not (await samples.report(pool, "31", DAY, 7))["count"]
    fetch.side_effect = [live(0), live(100), live(8), None, live(16), OSError(), live(12), live(40, owner="32")]
    for offset in [0, 5, 60, 70, 120, 130, 180, 240]:
        clock.seconds = NOW + offset
        await service.refresh_live_statuses()
    assert fetch.await_count == 10
    assert await samples.report(pool, "31", DAY, 7) == dict(count=4, streams=1, peak=16, mean=9,
                                                            seconds=60, capped=False)
    assert await samples.report(pool, "32", DAY, 7) is None
    monkeypatch.setattr(samples, "OPTED_IN", frozenset())
    assert await samples.report(pool, "31", DAY, 7) is None


async def test_restart_race_gaps_range_and_cap(pool, monkeypatch):
    monkeypatch.setattr(samples, "ENABLED", True)
    monkeypatch.setattr(samples, "OPTED_IN", frozenset({"31", "32"}))
    monkeypatch.setattr(samples, "MAX_ROWS", 3)
    await asyncio.gather(*(samples.StreamSamples().observe(pool, "31", live(4), NOW) for _ in range(8)))
    worker = samples.StreamSamples()
    await worker.observe(pool, "31", live(6), NOW + 60)
    await worker.observe(pool, "31", live(8), NOW + 300)
    await worker.observe(pool, "31", live(40), NOW + 120)
    await worker.observe(pool, "31", live(42, "2"), NOW + 360)
    await worker.observe(pool, "32", live(1000, owner="32"), NOW)
    assert await samples.report(pool, "31", DAY, 30) == dict(count=4, streams=2, peak=42, mean=15,
                                                              seconds=0, capped=False)
    await worker.observe(pool, "31", live(1, "3"), NOW + 86400)
    await worker.observe(pool, "31", live(500, "4"), NOW + 86460)
    assert (await samples.report(pool, "31", DAY, 7))["count"] == 4
    summary = await samples.report(pool, "31", DAY.replace(day=2), 7)
    assert summary["count"] == 5 and summary["capped"] and summary["peak"] == 42
    async with pool.acquire() as conn:
        plan = await conn.fetchall("EXPLAIN QUERY PLAN " + samples.REPORT, ("31", "2025-12-01", "2026-01-01"))
        assert any("SEARCH stream_samples USING PRIMARY KEY (broadcaster_id=? AND day>? AND day<?)" in r[3]
                   for r in plan)


async def test_failed_write_does_not_bridge_coverage_or_break_refresh(pool, monkeypatch):
    monkeypatch.setattr(samples, "ENABLED", True)
    monkeypatch.setattr(samples, "OPTED_IN", frozenset({"31"}))
    worker = samples.StreamSamples()
    await worker.observe(pool, "31", live(4), NOW)
    async with pool.acquire() as conn:
        await conn.execute("""CREATE TRIGGER fail_sample BEFORE INSERT ON stream_samples
                              BEGIN SELECT RAISE(ABORT,'fixture'); END""")
    await worker.observe(pool, "31", live(999), NOW + 60)
    async with pool.acquire() as conn:
        await conn.execute("DROP TRIGGER fail_sample")
    await worker.observe(pool, "31", live(6), NOW + 120)
    assert await samples.report(pool, "31", DAY, 7) == dict(
        count=2, streams=1, peak=6, mean=5, seconds=0, capped=False)


async def test_reporting_day_boundary_does_not_infer_duration(pool, monkeypatch):
    monkeypatch.setattr(samples, "ENABLED", True)
    monkeypatch.setattr(samples, "OPTED_IN", frozenset({"31"}))
    worker = samples.StreamSamples()
    midnight = NOW + 12 * 3600
    await worker.observe(pool, "31", live(7), midnight - 30)
    await worker.observe(pool, "31", live(17), midnight + 30)
    assert (await samples.report(pool, "31", DAY, 7))["peak"] == 7
    assert await samples.report(pool, "31", DAY.replace(day=2), 7) == dict(
        count=2, streams=1, peak=17, mean=12, seconds=0, capped=False)
