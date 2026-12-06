import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import HTTPException
import pytest
from starlette.requests import Request

from bot.profiles import ChannelProfile, FeatureName, RaidMessages
from bot.services.channels.live_chat import LiveChatService
from bot.shared.events.raids import RaidEvents
from web.admin.auth import CSRF_SESSION_KEY
from web.channel.auth import CHANNEL_USER_ID_KEY
from web.channel.routers import dashboard
from web.shared.live_chat import stream_chat_events


def request(user="1"):
    return Request({"type": "http", "session": {CHANNEL_USER_ID_KEY: user, CSRF_SESSION_KEY: "valid"} if user else {}})


@pytest.fixture
def runtime(monkeypatch):
    broadcaster = SimpleNamespace(start_raid=AsyncMock(return_value=SimpleNamespace(created_at=datetime.now(UTC))), cancel_raid=AsyncMock())
    bot = SimpleNamespace(services=SimpleNamespace(broadcasters=SimpleNamespace(get_broadcasters=lambda: {"1": SimpleNamespace(id="1")})),
        create_partialuser=lambda id_: broadcaster,
        fetch_user=AsyncMock(return_value=SimpleNamespace(id="2", name="target", display_name="Target",
            profile_image=SimpleNamespace(url="https://static-cdn.jtvnw.net/jtv_user_pictures/target.png"))))
    bot.services.features = SimpleNamespace(is_enabled=Mock(return_value=True))
    bot.services.chat_identity = SimpleNamespace(send_message=AsyncMock())
    monkeypatch.setattr(dashboard, "get_active_profile", lambda _: ChannelProfile(channel_name="streamer",
        raid_messages=RaidMessages(outgoing="Raid @{target_name}!", outgoing_subscriber="Sub raid @{target_name}!")))
    monkeypatch.setattr(dashboard, "get_bot", lambda: bot)
    return bot, broadcaster


@pytest.mark.asyncio
async def test_start_is_authenticated_csrf_protected_and_uses_connected_broadcaster(runtime):
    bot, broadcaster = runtime
    assert (await dashboard.channel_raid_action(request(None), action="start", target_id="2", csrf_token="valid")).status_code == 401
    with pytest.raises(HTTPException) as error:
        await dashboard.channel_raid_action(request(), action="start", target_id="2", csrf_token="invalid")
    assert error.value.status_code == 403
    response = await dashboard.channel_raid_action(request(), action="start", target_id="2", csrf_token="valid")
    assert response.status_code == 200
    raid = json.loads(response.body)["raid"]
    assert raid["target_id"] == "2" and raid["login"] == "target"
    assert raid["profile_image_url"] == "https://static-cdn.jtvnw.net/jtv_user_pictures/target.png"
    broadcaster.start_raid.assert_awaited_once_with("2")
    assert json.loads((await dashboard.channel_pending_raid(request())).body)["raid"] == raid
    assert json.loads((await dashboard.channel_pending_raid(request("missing"))).body).get("raid") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["1", "invalid", "", "../2"])
async def test_invalid_or_self_target_cannot_start_a_raid(runtime, target):
    _, broadcaster = runtime
    response = await dashboard.channel_raid_action(request(), action="start", target_id=target, csrf_token="valid")
    assert response.status_code == 400
    broadcaster.start_raid.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_target_and_duplicate_clicks_are_safe(runtime):
    bot, broadcaster = runtime
    bot.fetch_user.return_value = None
    assert (await dashboard.channel_raid_action(request(), action="start", target_id="2", csrf_token="valid")).status_code == 404
    broadcaster.start_raid.assert_not_awaited()
    bot.fetch_user.return_value = SimpleNamespace(id="2", name="target", display_name="Target")
    responses = await asyncio.gather(*(dashboard.channel_raid_action(request(), action="start", target_id="2", csrf_token="valid") for _ in range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    broadcaster.start_raid.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_clears_pending_state_after_twitch_accepts(runtime):
    _, broadcaster = runtime
    await dashboard.channel_raid_action(request(), action="start", target_id="2", csrf_token="valid")
    response = await dashboard.channel_raid_action(request(), action="cancel", csrf_token="valid")
    assert response.status_code == 200 and json.loads(response.body)["raid"] is None
    broadcaster.cancel_raid.assert_awaited_once()
    assert json.loads((await dashboard.channel_pending_raid(request())).body)["raid"] is None


@pytest.mark.asyncio
async def test_twitch_failure_does_not_create_a_pending_banner(runtime):
    bot, broadcaster = runtime
    class PermissionFailure(Exception):
        status = 403
    broadcaster.start_raid.side_effect = PermissionFailure("not allowed")
    response = await dashboard.channel_raid_action(request(), action="start", target_id="2", csrf_token="valid")
    assert response.status_code == 403
    assert "Reconnect Twitch" in json.loads(response.body)["detail"]
    assert bot._dashboard_pending_raids == {}


@pytest.mark.asyncio
async def test_cancel_failure_retains_pending_status(runtime):
    bot, broadcaster = runtime
    await dashboard.channel_raid_action(request(), action="start", target_id="2", csrf_token="valid")
    broadcaster.cancel_raid.side_effect = RuntimeError("failed")
    response = await dashboard.channel_raid_action(request(), action="cancel", csrf_token="valid")
    assert response.status_code == 502
    assert bot._dashboard_pending_raids["1"]["target_id"] == "2"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream_count", [0, 42, None])
async def test_raid_count_refreshes_stream_viewers_then_uses_confirmation(runtime, stream_count):
    bot, broadcaster = runtime
    own = SimpleNamespace(id="1", viewer_count=stream_count)
    bot.services.broadcasters.get_broadcasters = lambda: {"1": own}
    response = await dashboard.channel_raid_action(request(), action="start", target_id="2", csrf_token="valid")
    assert json.loads(response.body)["raid"]["viewer_count"] == stream_count
    own.viewer_count = 51
    response = await dashboard.channel_pending_raid(request())
    assert json.loads(response.body)["raid"]["viewer_count"] == 51
    await RaidEvents(bot).handle_raid(SimpleNamespace(
        from_broadcaster=SimpleNamespace(id="1", name="sender"),
        to_broadcaster=SimpleNamespace(id="2", name="target"), viewer_count=5))
    own.viewer_count = 999
    response = await dashboard.channel_pending_raid(request())
    raid = json.loads(response.body)["raid"]
    assert raid["completed"] is True
    assert raid["viewer_count"] == 5
    broadcaster.start_raid.assert_awaited_once()
    bot.fetch_user.assert_awaited_once()


@pytest.mark.parametrize("count, expected", [(0, 0), (1, 1), (42, 42), (None, None), (-1, None), (True, None), ("42", None)])
def test_raid_viewer_count_does_not_guess_unknown_counts(runtime, count, expected):
    bot, _ = runtime
    bot.services.broadcasters.get_broadcasters = lambda: {"1": SimpleNamespace(id="1", viewer_count=count)}
    assert dashboard.raid_viewer_count(bot, "1") == expected


@pytest.mark.asyncio
async def test_slash_raid_and_unraid_share_dashboard_state(runtime):
    bot, broadcaster = runtime
    target = bot.fetch_user.return_value
    bot.services.chatters = SimpleNamespace(resolve=AsyncMock(return_value=target))
    await dashboard.execute_twitch_slash_command(bot, "1", "/raid target")
    assert bot._dashboard_pending_raids["1"]["login"] == "target"
    response = await dashboard.channel_pending_raid(request())
    assert json.loads(response.body)["raid"]["target_id"] == "2"
    broadcaster.cancel_raid.side_effect = RuntimeError("failed")
    with pytest.raises(RuntimeError):
        await dashboard.execute_twitch_slash_command(bot, "1", "/unraid")
    assert "1" in bot._dashboard_pending_raids
    broadcaster.cancel_raid.side_effect = None
    await dashboard.execute_twitch_slash_command(bot, "1", "/unraid")
    assert not bot._dashboard_pending_raids


@pytest.mark.asyncio
async def test_slash_raid_failure_does_not_show_popup(runtime):
    bot, broadcaster = runtime
    bot.services.chatters = SimpleNamespace(resolve=AsyncMock(return_value=bot.fetch_user.return_value))
    broadcaster.start_raid.side_effect = RuntimeError("failed")
    with pytest.raises(RuntimeError):
        await dashboard.execute_twitch_slash_command(bot, "1", "/raid target")
    assert not bot._dashboard_pending_raids


@pytest.mark.asyncio
async def test_browser_sends_startraid_messages_once(runtime):
    bot, broadcaster = runtime
    responses = await asyncio.gather(*(dashboard.channel_raid_action(request(), action="start", target_id="2", csrf_token="valid") for _ in range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert [c.args[1] for c in bot.services.chat_identity.send_message.await_args_list] == ["Raid @target!", "Sub raid @target!"]


@pytest.mark.asyncio
async def test_browser_starts_raid_with_default_message(runtime, monkeypatch):
    bot, broadcaster = runtime
    monkeypatch.setattr(dashboard, "get_active_profile", lambda _: ChannelProfile(channel_name="streamer"))
    response = await dashboard.channel_raid_action(request(), action="start", target_id="2", csrf_token="valid")
    assert response.status_code == 200
    broadcaster.start_raid.assert_awaited_once_with("2")
    bot.services.chat_identity.send_message.assert_awaited_once_with(broadcaster, "streamer raid!")


@pytest.mark.asyncio
@pytest.mark.parametrize(("enabled", "outgoing", "shows_notice"), [
    (True, " ", True),
    (True, "Custom raid message", False),
    (False, "", False),
])
async def test_completed_raid_prompts_streamer_and_moderator_dashboards(runtime, monkeypatch, enabled, outgoing, shows_notice):
    bot, _ = runtime
    live_chat = bot.services.live_chat = LiveChatService(None)
    bot.services.features.is_enabled.return_value = enabled
    profile = ChannelProfile(channel_name="streamer", raid_messages=RaidMessages(
        outgoing=outgoing, outgoing_subscriber="Custom subscriber message"))
    monkeypatch.setattr("bot.shared.events.raids.get_active_profile", lambda _: profile)

    owner_request = request()
    moderator_request = request("3")
    moderator_request.state.channel_access = {"broadcaster_id": "1", "user_id": "3", "permission": "edit"}
    super_request = request("4")
    super_request.state.channel_access = {"broadcaster_id": "1", "user_id": "4", "permission": "super"}
    for chat_request in (owner_request, moderator_request, super_request):
        chat_request.is_disconnected = AsyncMock(return_value=False)
    owner = (await dashboard.channel_chat_stream(owner_request)).body_iterator
    moderator = (await dashboard.channel_chat_stream(moderator_request)).body_iterator
    super_moderator = (await dashboard.channel_chat_stream(super_request)).body_iterator
    public = stream_chat_events(owner_request, live_chat, "1", "both", mirror_preferences=True)
    streams = (owner, moderator, super_moderator, public)
    try:
        for stream in streams:
            while "history-complete" not in await anext(stream):
                pass

        events = RaidEvents(bot)
        payload = SimpleNamespace(from_broadcaster=SimpleNamespace(id="1", name="streamer"),
                                  to_broadcaster=SimpleNamespace(id="2", name="target"), viewer_count=5)
        await events.handle_raid(payload)
        await events.handle_raid(payload)
        live_chat.clear_chat("1")

        if shows_notice:
            for stream, settings_root in ((owner, "/channel"), (moderator, None), (super_moderator, "/me/mod/1")):
                event, data = (await anext(stream)).splitlines()[:2]
                assert event == "event: dashboard-chat-notice"
                notice = json.loads(data.removeprefix("data: "))
                assert notice["message"] == "Add a custom outgoing raid message in Settings."
                if settings_root:
                    assert notice["action"] == {"label": "Settings",
                        "url": settings_root + "/settings?section=events#setting-raid_messages-outgoing"}
                else:
                    assert "action" not in notice
        for stream in streams:
            assert (await anext(stream)).startswith("event: chat-clear")
        if not outgoing.strip():
            bot.services.features.is_enabled.assert_called_once_with("1", FeatureName.RAID_RESPONSES)
        bot.services.chat_identity.send_message.assert_not_awaited()
    finally:
        for stream in streams:
            await stream.aclose()


@pytest.mark.asyncio
async def test_message_failure_preserves_successful_raid(runtime):
    bot, broadcaster = runtime
    bot.services.chat_identity.send_message.side_effect = RuntimeError("chat unavailable")
    response = await dashboard.channel_raid_action(request(), action="start", target_id="2", csrf_token="valid")
    assert response.status_code == 200
    assert json.loads(response.body)["warning"]
    assert bot._dashboard_pending_raids["1"]["target_id"] == "2"
