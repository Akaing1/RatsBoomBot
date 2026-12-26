import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import asqlite
import pytest

from bot.profiles import PointsConfig, RedeemConfig
from bot.services.engagement.redeems import RedeemService
from bot.shared.commands.points import PointsCommands
from loyalty.service import PointsService
from storage import recap_events
from storage.migration_runner import run_migrations
from web.viewer import routers


@pytest.fixture
async def points(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "points.db"), size=1) as db:
        await run_migrations(db)
        service = PointsService(None, db)
        for user in ("a", "b"):
            await service.add_points("c", user, user, 1000, earned=False)
        yield service


@pytest.mark.parametrize("stage", ["debit", "recap", "transfer", "reward"])
async def test_cancellation_and_pool_reuse(points, monkeypatch, stage):
    reached = asyncio.Event()

    async def block(*args):
        reached.set()
        await asyncio.Event().wait()

    if stage == "reward":
        points.chatter_stats = NS(record_points_earned=block)
        operation = points.add_points_once("c", "a", "alice", 100, source="test", event_id="e")
    elif stage == "transfer":
        monkeypatch.setattr(recap_events, "count", block)
        operation = points.transfer_points("c", "a", "b", "bob", 100)
    else:
        original = recap_events.wager

        async def interrupt(*args):
            if stage == "recap":
                await original(*args)
            await block()

        monkeypatch.setattr(recap_events, "wager", interrupt)
        operation = points.settle_wager("c", "a", "alice", 100, 0, game="gamble")
    task = asyncio.create_task(operation)
    await asyncio.wait_for(reached.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await points.add_points("c", "b", "bob", 1, earned=False)
    assert await points.get_points("c", "a") == 1000
    assert await points.get_points("c", "b") == 1001
    async with points.db.acquire() as conn:
        for table in ("recap_wagers", "viewer_gamble_outcomes", "gambling_loss_totals", "point_reward_events"):
            assert not await conn.fetchone(f"SELECT 1 FROM {table}")


@pytest.mark.parametrize("title", ["daily", "first", "second"])
async def test_claim_failure_and_retry(points, title):
    service = RedeemService(None, points.db, points)
    await service.setup()
    service.get_redeem_config = lambda _: RedeemConfig(
        daily_title="daily", first_title="first", second_title="second",
        daily_amount=75, first_amount=75, second_amount=75, daily_double_chance=0,
    )
    args = dict(broadcaster_id="c", user_id="a", username="alice", reward_title=title,
                stream_id="stream", redemption_id="receipt")
    points.chatter_stats = NS(record_points_earned=AsyncMock(side_effect=OSError("after credit")))
    with pytest.raises(OSError):
        await service.handle_redemption(**args)
    assert await points.get_points("c", "a") == 1000
    async with points.db.acquire() as conn:
        assert not await conn.fetchone("SELECT * FROM redeem_claims")
        assert not await conn.fetchone("SELECT 1 FROM recap_daily WHERE check_ins > 0")
    points.chatter_stats = None
    await asyncio.gather(*(service.handle_redemption(**args) for _ in range(32)))
    assert await points.get_points("c", "a") == 1075
    assert await service.get_claim_count(broadcaster_id="c", user_id="a", redeem_type=title) == 1


def chat(points):
    commands = PointsCommands(NS(services=NS(points=points, pets=points.pets)))
    commands.handler.get_context = AsyncMock(return_value=("c", PointsConfig()))
    ctx = NS(broadcaster=NS(id="c"), chatter=NS(id="b", name="bob"), reply=AsyncMock(), send=AsyncMock())
    return commands, ctx


async def test_accept_once_and_recheck_both_balances(points, monkeypatch):
    commands, ctx = chat(points)
    monkeypatch.setattr("bot.shared.commands.points.random.choice", lambda _: True)
    points.create_duel("c", "a", "alice", "b", "bob", 100, 60)
    await asyncio.gather(*(commands.points_duel_accept.callback(commands, ctx) for _ in range(32)))
    assert await points.get_points("c", "a") == 1100
    assert await points.get_points("c", "b") == 900
    assert await points.transfer_points("c", "a", "b", "bob", 950, duel=True) is None
    assert await points.get_points("c", "a") == 1100
    points.create_duel("c", "a", "alice", "z", "zed", 100, -1)
    points.create_duel("c", "a", "alice", "b", "bob", 100, 60)
    points.prune_expired()
    assert len(points.pending_duels) == 1


@pytest.mark.parametrize("surface", ["chat", "web"])
async def test_refund_matches_settlement(points, monkeypatch, surface):
    points.pets = NS(gamble_win_chance=AsyncMock(return_value=0), gamble_loss_refund=AsyncMock(side_effect=[10, 0]))
    commands, ctx = chat(points)
    if surface == "chat":
        await commands.handler.gamble(ctx, "100", "points")
        assert "refunded 10 points" in ctx.send.await_args.args[0]
    else:
        profile = {"identity": {"login": "bob", "user_id": "b"}, "channel": {"login": "garden", "id": "c"}}
        context = (points.db, commands.bot.services, profile, PointsConfig(), "token")
        monkeypatch.setattr(routers, "gamble_context", AsyncMock(return_value=context))
        monkeypatch.setattr(routers, "validate_csrf_token", lambda *_: None)
        monkeypatch.setattr(routers, "claim_viewer_action", AsyncMock(return_value=True))
        req = NS(session={})
        await routers.viewer_gamble(req, "garden", "100", "token")
        assert req.session[routers.GAMBLE_RESULT_KEY]["refund"] == 10
    points.pets.gamble_loss_refund.assert_awaited_once()
    assert await points.get_points("c", "b") == 910


async def test_old_accept_cannot_remove_replacement(points, monkeypatch):
    commands, ctx = chat(points)
    original = points.transfer_points

    async def replace_then_settle(*args, **kwargs):
        points.create_duel("c", "a", "alice", "b", "bob", 75, 60)
        return await original(*args, **kwargs)

    monkeypatch.setattr(points, "transfer_points", replace_then_settle)
    points.create_duel("c", "a", "alice", "b", "bob", 100, 60)
    await commands.points_duel_accept.callback(commands, ctx)
    assert points.get_duel_for_user("c", "b").amount == 75
    await commands.points_duel_decline.callback(commands, ctx)
    assert points.get_duel_for_user("c", "b") is None


async def test_cancel_while_begin_is_pending():
    from storage.transactions import immediate_transaction

    conn = NS(execute=AsyncMock(side_effect=asyncio.CancelledError), rollback=AsyncMock())
    with pytest.raises(asyncio.CancelledError):
        async with immediate_transaction(conn):
            pytest.fail("body must not run")
    conn.rollback.assert_awaited_once()


async def test_message_state_retains_only_active_keys(points, monkeypatch):
    points.bot = NS(services=NS(features=NS(is_enabled=lambda *_: True)))
    profile = NS(points=PointsConfig(message_cooldown_seconds=120))
    monkeypatch.setattr("loyalty.service.get_active_profile", lambda _: profile)
    payload = NS(broadcaster=NS(id="c"), chatter=NS(id="a", name="alice"))
    await asyncio.gather(*(points.track_message(payload) for _ in range(10)))
    assert await points.get_points("c", "a") == 1025
    assert not points.message_locks
    key = points._user_key("c", "a")
    stamp = points.cooldowns[key]
    points.cooldowns.update({str(i): stamp - 200 for i in range(5000)})
    points.prune_expired(stamp + 90)
    assert points.cooldowns == {key: stamp}
    points.prune_expired(stamp + 121)
    assert not points.cooldowns
