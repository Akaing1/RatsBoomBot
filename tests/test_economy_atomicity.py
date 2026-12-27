import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import asqlite
import pytest

from bot.profiles import PointsConfig, RedeemConfig
from bot.services.engagement.redeems import RedeemService
from bot.shared.commands.points import PointsCommands
from bot.shared.events.redeems import RedeemEvents
from loyalty.service import PointsService
from pets import PetService
from pets.passives import GAMBLE_LOSS_REFUND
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
@pytest.mark.parametrize("initial,replacement,roll,balance,refund", [
    ("Little Rat", None, .52, 910, 10),
    ("Little Rat", "Silly Bat", .52, 910, 10),
    ("Silly Bat", "Little Rat", .52, 1100, 0),
    ("Silly Bat", "Little Rat", .56, 900, 0),
])
async def test_refund_matches_settlement(points, monkeypatch, surface, initial, replacement, roll, balance, refund):
    pets = points.pets = PetService(points.db)
    await pets.grant_rat("b", GAMBLE_LOSS_REFUND)
    await pets.grant_bat("b")
    await pets.equip("b", initial)
    original = points.settle_wager

    async def swap_before_settlement(*args, **kwargs):
        if replacement:
            await pets.equip("b", replacement)
        return await original(*args, **kwargs)

    monkeypatch.setattr(points, "settle_wager", swap_before_settlement)
    monkeypatch.setattr(pets, "gamble_benefits", AsyncMock(wraps=pets.gamble_benefits))
    monkeypatch.setattr("random.random", lambda: roll)
    commands, ctx = chat(points)
    if surface == "chat":
        await commands.points_gamble.callback(commands, ctx, "100")
        if refund:
            assert "refunded 10 points" in ctx.send.await_args.args[0]
        else:
            ctx.send.assert_not_awaited()
    else:
        profile = {"identity": {"login": "bob", "user_id": "b"}, "channel": {"login": "garden", "id": "c"}}
        context = (points.db, commands.bot.services, profile, PointsConfig(), "token")
        monkeypatch.setattr(routers, "gamble_context", AsyncMock(return_value=context))
        monkeypatch.setattr(routers, "validate_csrf_token", lambda *_: None)
        monkeypatch.setattr(routers, "claim_viewer_action", AsyncMock(return_value=True))
        req = NS(session={})
        await routers.viewer_gamble(req, "garden", "100", "token")
        result = req.session[routers.GAMBLE_RESULT_KEY]
        assert (result["refund"], result["balance"], result["won"]) == (refund, balance, balance > 1000)
    pets.gamble_benefits.assert_awaited_once_with("b")
    assert await points.get_points("c", "b") == balance
    assert (await pets.get_equipped_pet("b")).display_name == (replacement or initial)
    async with points.db.acquire() as conn:
        totals = await conn.fetchone("SELECT winnings, losses FROM viewer_gambling_totals WHERE user_id='b'")
        assert (totals["winnings"], totals["losses"]) == (max(balance - 1000, 0), max(1000 - balance, 0))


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


@pytest.mark.parametrize("action", ["accept", "decline"])
@pytest.mark.parametrize("prior", [True, False])
async def test_duel_response_does_not_consume_new_offer_during_tracking(points, monkeypatch, action, prior):
    features = NS(is_enabled=lambda *_: True, is_global_group_enabled=lambda *_: True)
    commands = PointsCommands(NS(services=NS(points=points, features=features)))
    config = PointsConfig()
    monkeypatch.setattr(commands.handler, "get_config", lambda _: config)
    ctx = NS(broadcaster=NS(id="c"), chatter=NS(id="b", name="bob"), reply=AsyncMock())
    await points.add_points("c", "x", "xena", 1000, earned=False)
    if prior:
        points.create_duel("c", "a", "alice", "b", "bob", 10, 60)
    started, resume = asyncio.Event(), asyncio.Event()

    async def pause_tracking(ctx):
        started.set()
        await resume.wait()

    monkeypatch.setattr(points, "track_message", pause_tracking)
    command = getattr(commands, f"points_duel_{action}")
    task = asyncio.create_task(command.callback(commands, ctx))
    await asyncio.wait_for(started.wait(), 5)
    points.create_duel("c", "x", "xena", "b", "bob", 900, 60)
    replacement = points.get_duel_for_user("c", "b")
    resume.set()
    await task
    assert points.get_duel_for_user("c", "b") is replacement
    ctx.reply.assert_awaited_once_with(config.messages.duel_missing)
    assert [await points.get_points("c", user) for user in ("a", "b", "x")] == [1000] * 3


@pytest.mark.parametrize("title", ["daily", "first", "second"])
async def test_redemption_event_retries_failure_but_never_pays_twice_across_streams(points, monkeypatch, title):
    service = RedeemService(None, points.db, points)
    await service.setup()
    service.get_redeem_config = lambda _: RedeemConfig(
        daily_title="daily", first_title="first", second_title="second",
        daily_amount=75, first_amount=75, second_amount=75, daily_double_chance=0,
    )
    services = NS(redeems=service, stream_logs=Mock(), live_chat=Mock(), chat_identity=NS(send_message=AsyncMock()))
    services.stream_logs.get_active_session.side_effect = [NS(stream_id=s) for s in ("s1", "s1", "s2", "s2")]
    events = RedeemEvents(NS(services=services, create_partialuser=Mock()))
    monkeypatch.setattr("bot.shared.events.redeems.automatic_shoutout", AsyncMock())
    payload = NS(broadcaster_id="c", user_id="a", user_name="alice", reward_title=title, id="receipt")
    points.chatter_stats = NS(record_points_earned=AsyncMock(side_effect=OSError("after credit")))
    with pytest.raises(OSError):
        await events.handle_channel_point_redemption(payload)
    points.chatter_stats = None
    await events.handle_channel_point_redemption(payload)
    await events.handle_channel_point_redemption(payload)
    assert await points.get_points("c", "a") == 1075
    assert services.chat_identity.send_message.await_count == 1
    async with points.db.acquire() as conn:
        assert len(await conn.fetchall("SELECT 1 FROM redemption_events")) == 1
        assert [row["stream_id"] for row in await conn.fetchall("SELECT stream_id FROM redeem_claims")] == ["s1"]
    payload.id = "new-receipt"
    await events.handle_channel_point_redemption(payload)
    assert await points.get_points("c", "a") == 1150


async def test_concurrent_receipt_replays_preserve_legacy_claims_and_no_id_per_stream(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "claims.db"), size=4) as db:
        await run_migrations(db)
        async with db.acquire() as conn:
            await conn.execute("""
                INSERT INTO redeem_claims (broadcaster_id,user_id,username,redeem_type,stream_id,redemption_id)
                VALUES ('c','a','alice','daily','s1','old'), ('c','a','alice','daily','s2','old')
            """)
        points = PointsService(None, db)
        service = RedeemService(None, db, points)
        await service.setup()
        service.get_redeem_config = lambda _: RedeemConfig(daily_title="daily", daily_amount=75, daily_double_chance=0)

        async def claim(stream, receipt):
            return await service.handle_redemption(
                broadcaster_id="c", user_id="a", username="alice", reward_title="daily",
                stream_id=stream, redemption_id=receipt,
            )

        await claim("s3", "old")
        assert await points.get_points("c", "a") == 0
        await asyncio.gather(*(claim(f"stream-{i}", "new") for i in range(32)))
        assert await points.get_points("c", "a") == 75
        for stream, receipt in (("s3", None), ("s3", ""), ("s4", ""), ("s5", None)):
            await claim(stream, receipt)
        assert await points.get_points("c", "a") == 300
        assert await service.get_claim_count(broadcaster_id="c", user_id="a", redeem_type="daily") == 6
