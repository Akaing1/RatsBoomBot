import asqlite
import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot.profiles import RedeemConfig
from bot.services.engagement.redeems import RedeemService


@pytest.mark.asyncio
async def test_reward_icons_use_custom_or_default_images_and_share_cached_lookup(tmp_path, monkeypatch):
    request = AsyncMock(return_value={'data': [
        {'title': 'Choose a Game', 'image': {'url_2x': 'https://example.com/custom.png'}, 'default_image': {'url_2x': 'https://example.com/default.png'}},
        {'title': 'Hydrate', 'image': None, 'default_image': {'url_1x': 'https://example.com/water.png'}},
    ]})
    async with asqlite.create_pool(str(tmp_path / 'icons.db')) as db:
        service = RedeemService(SimpleNamespace(_http=SimpleNamespace(request_json=request)), db, None)
        await service.setup()
        monkeypatch.setattr(service, 'get_redeem_config', lambda channel: None)
        for index, title in enumerate(('Choose a Game', 'Hydrate')):
            await service.record_activity(redemption_id=str(index), broadcaster_id='1', user_id='2', username='viewer',
                                          reward_title=title, user_input=None, stream_id=None)
        result = await service.get_dashboard_activity(broadcaster_id='1')
        icons = {entry['reward_title']: entry['reward_icon_url'] for entry in result['redemptions']}
        assert icons == {'Choose a Game': 'https://example.com/custom.png', 'Hydrate': 'https://example.com/water.png'}
        await service.get_dashboard_activity(broadcaster_id='1')
        request.assert_awaited_once()
        route = request.call_args.args[0]
        assert route.token_for == '1' and route.params['broadcaster_id'] == '1'
        service._reward_icons['1'] = (0, icons)
        request.side_effect = RuntimeError('Unavailable')
        assert await service.reward_icons('1') == icons
        await service.reward_icons('1')
        assert request.await_count == 2


@pytest.mark.asyncio
async def test_checkins_without_configured_titles_skip_reward_icon_lookup(tmp_path, monkeypatch):
    request = AsyncMock()
    async with asqlite.create_pool(str(tmp_path / "checkins.db")) as db:
        service = RedeemService(SimpleNamespace(_http=SimpleNamespace(request_json=request)), db, None)
        await service.setup()
        monkeypatch.setattr(service, "get_redeem_config", lambda channel: None)
        async with db.acquire() as connection:
            await connection.execute("""
                INSERT INTO redeem_claims (broadcaster_id, user_id, username, redeem_type, stream_id)
                VALUES ('1', '2', 'viewer', 'daily', 'stream')
            """)
        result = await service.get_dashboard_activity(broadcaster_id="1")
    assert result["checkins"][0]["username"] == "viewer"
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_dashboard_activity_separates_checkins_and_other_redeems(tmp_path, monkeypatch) -> None:
    database_path = tmp_path / "redeem-activity.db"

    async with asqlite.create_pool(str(database_path)) as database:
        service = RedeemService(bot=None, db=database, points_service=None)
        await service.setup()

        monkeypatch.setattr(
            service,
            "get_redeem_config",
            lambda broadcaster_id: RedeemConfig(
                daily_title="Daily Check-in",
                first_title="FIRST"
            )
        )

        async with database.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO redeem_claims (
                    broadcaster_id,
                    user_id,
                    username,
                    redeem_type,
                    stream_id,
                    redemption_id
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("channel-1", "user-1", "alice", "daily", "stream-1", "daily-1")
            )

        await service.record_activity(
            redemption_id="daily-1",
            broadcaster_id="channel-1",
            user_id="user-1",
            username="alice",
            reward_title="Daily Check-in",
            user_input=None,
            stream_id="stream-1"
        )
        await service.record_activity(
            redemption_id="other-1",
            broadcaster_id="channel-1",
            user_id="user-2",
            username="bob",
            reward_title="Choose a Game",
            user_input="Outer Wilds",
            stream_id="stream-1"
        )
        await service.record_activity(
            redemption_id="offline-1",
            broadcaster_id="channel-1",
            user_id="user-3",
            username="carol",
            reward_title="Hydrate",
            user_input=None,
            stream_id=None
        )
        await service.record_activity(
            redemption_id="other-channel-1",
            broadcaster_id="channel-2",
            user_id="user-4",
            username="dave",
            reward_title="Other channel reward",
            user_input=None,
            stream_id=None
        )

        activity = await service.get_dashboard_activity(broadcaster_id="channel-1")

    assert activity["stream_id"] is None
    assert activity["checkins"] == [
        {
            "username": "alice",
            "type": "daily",
            "redeemed_at": activity["checkins"][0]["redeemed_at"]
        }
    ]
    assert activity["redemptions"] == [
        {
            "id": "offline-1",
            "username": "carol",
            "reward_title": "Hydrate",
            "user_input": None,
            "redeemed_at": activity["redemptions"][0]["redeemed_at"]
        },
        {
            "id": "other-1",
            "username": "bob",
            "reward_title": "Choose a Game",
            "user_input": "Outer Wilds",
            "redeemed_at": activity["redemptions"][1]["redeemed_at"]
        }
    ]


@pytest.mark.asyncio
async def test_duplicate_redemption_activity_is_ignored(tmp_path) -> None:
    database_path = tmp_path / "redeem-activity.db"

    async with asqlite.create_pool(str(database_path)) as database:
        service = RedeemService(bot=None, db=database, points_service=None)
        await service.setup()

        values = {
            "redemption_id": "redeem-1",
            "broadcaster_id": "channel-1",
            "user_id": "user-1",
            "username": "alice",
            "reward_title": "Hydrate",
            "user_input": None,
            "stream_id": "stream-1"
        }

        first_inserted = await service.record_activity(**values)
        second_inserted = await service.record_activity(**values)

        async with database.acquire() as connection:
            row = await connection.fetchone(
                "SELECT COUNT(*) AS count FROM redemption_events WHERE redemption_id = ?",
                ("redeem-1",)
            )

    assert first_inserted is True
    assert second_inserted is False
    assert row["count"] == 1
