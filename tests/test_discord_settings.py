import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlsplit

import asqlite
import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request

from bot.services.stream.discord import DiscordStreams
from bot.services.stream.discord_settings import render
from bot.shared.events.streams import StreamEvents
from config.settings import settings
from storage.migrations.core.v102_discord_stream_posts import migrate as ledger
from storage.migrations.core.v103_discord_destinations import migrate
from web.channel.routers import discord

BASE = "/channel/api/discord"
CSRF = {"csrf_token": "test"}
HOOK = dict(type=1, id="123", application_id="12345", guild_id="111", channel_id="222", token="private-token")


def response(data, status=200):
    result = MagicMock(status=status, headers={})
    result.json = AsyncMock(return_value=data)
    result.__aenter__.return_value = result
    return result


@pytest.fixture
async def app(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "BOT_ID", "89")
    monkeypatch.setattr(settings, "DISCORD_WEBHOOK_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "DISCORD_CLIENT_ID", "12345")
    monkeypatch.setattr(settings, "DISCORD_CLIENT_SECRET", "placeholder")
    monkeypatch.setattr(settings, "DISCORD_REDIRECT_URI", "https://example.org/oauth/discord/connect")
    monkeypatch.setattr(settings, "DISCORD_STREAM_ROUTES", "[]")
    session = MagicMock()
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    monkeypatch.setattr(discord.aiohttp, "ClientSession", factory)
    session.post.return_value = response({"scope": "webhook.incoming", "webhook": HOOK})
    session.get.return_value = response(HOOK)
    session.delete.return_value = response({}, 204)
    api = FastAPI()
    api.include_router(discord.router)
    identity = {"channel_user_id": "31", **CSRF}

    @api.middleware("http")
    async def auth(request: Request, call_next):
        request.scope["session"] = identity
        if request.headers.get("delegate"):
            request.state.channel_access = {"broadcaster_id": "31"}
        return await call_next(request)

    async with asqlite.create_pool(str(tmp_path / "test.db")) as db:
        async with db.acquire() as conn:
            await ledger(conn)
            await migrate(conn)
        channels = {"31": True, "32": True}
        services = SimpleNamespace(db=db, broadcasters=SimpleNamespace(get_broadcasters=lambda: channels, get_broadcaster=channels.get))
        bot = SimpleNamespace(services=services)
        monkeypatch.setattr(discord, "get_bot", lambda: bot)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="https://example.org") as client:
            yield SimpleNamespace(client=client, session=session, identity=identity, bot=bot, db=db, channels=channels)


async def start(app):
    result = await app.client.post(BASE + "/connect", json=CSRF)
    params = parse_qs(urlsplit(result.json()["url"]).query)
    assert params["scope"] == ["webhook.incoming"]
    assert params["redirect_uri"] == [settings.DISCORD_REDIRECT_URI]
    return "/oauth/discord/connect?code=fake&state=" + params["state"][0]


async def connected(app):
    callback = await app.client.get(await start(app))
    assert callback.headers["location"].endswith("=connected")
    result = await app.client.get(BASE)
    assert "private-token" not in result.text
    entry = result.json()["destinations"][0]
    assert not any(item["enabled"] for item in entry["events"].values())
    return entry


async def test_owner_csrf_state_and_expiration(app):
    assert (await app.client.post(BASE + "/connect", json={})).status_code == 403
    assert (await app.client.get(BASE, headers={"delegate": "yes"})).status_code == 403
    url = await start(app)
    app.identity["channel_user_id"] = "32"
    assert (await app.client.get(url)).headers["location"].endswith("=error")
    app.identity["channel_user_id"] = "31"
    url = await start(app)
    async with app.db.acquire() as conn:
        await conn.execute("UPDATE discord_oauth_states SET expires=0")
    assert (await app.client.get(url)).headers["location"].endswith("=error")
    url = await start(app)
    app.channels.clear()
    assert (await app.client.get(url)).status_code == 404
    app.session.post.assert_not_called()


async def test_replay_and_binding(app):
    url = await start(app)
    old_session = app.identity.copy()
    assert (await app.client.get(url)).headers["location"].endswith("=connected")
    app.identity.update(old_session)
    assert (await app.client.get(url)).headers["location"].endswith("=error")
    assert app.session.post.call_count == 1
    async with app.db.acquire() as conn:
        row = await conn.fetchone("SELECT * FROM discord_destinations")
        assert "private-token" not in repr(tuple(row))
        assert discord.hook_url(row).endswith("/123/private-token")
    app.identity["channel_user_id"] = "32"
    assert not (await app.client.get(BASE)).json()["destinations"]
    assert (await app.client.post(BASE + "/1/disconnect", json=CSRF)).status_code == 404
    app.session.delete.assert_not_called()


async def test_duplicate_authorization_removes_only_new_hook(app):
    await connected(app)
    other = dict(HOOK, id="456")
    app.session.post.return_value = response({"scope": "webhook.incoming", "webhook": other})
    app.session.get.return_value = response(other)
    result = await app.client.get(await start(app))
    assert result.headers["location"].endswith("=duplicate")
    app.session.delete.assert_called_once_with("https://discord.com/api/v10/webhooks/456/private-token",
                                               allow_redirects=False)


async def test_wrong_target_and_invalid_save(app):
    app.session.get.return_value = response(dict(HOOK, channel_id="333"))
    assert (await app.client.get(await start(app))).headers["location"].endswith("=error")
    assert not (await app.client.get(BASE)).json()["destinations"]
    app.session.get.return_value = response(HOOK)
    entry = await connected(app)
    entry["events"]["clip"]["template"] = "{stream_url}"
    entry["events"]["upload"]["enabled"] = True
    result = await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": entry["events"]})
    assert result.status_code == 422
    assert not (await app.client.get(BASE)).json()["destinations"][0]["events"]["upload"]["enabled"]


async def test_preview_and_stream_delivery(app):
    entry = await connected(app)
    template = "{streamer} {title} {category} {stream_url}"
    preview = await app.client.post(BASE + "/preview", json={**CSRF, "event": "stream", "template": template})
    assert preview.json()["content"] == render("stream", template)
    user = SimpleNamespace(id="31", name="example", fetch_channel_info=AsyncMock(
        return_value=SimpleNamespace(title="*hello*", game_name="Science")))
    payload = SimpleNamespace(type="live", id="1", broadcaster=user)
    listener = StreamEvents(app.bot)
    await listener.notify_discord(payload)
    assert app.session.post.call_count == 1
    entry["events"]["stream"] = dict(enabled=True, template=template)
    data = {**CSRF, "revision": entry["revision"], "events": entry["events"]}
    app.identity["channel_user_id"] = "32"
    assert (await app.client.post(BASE + "/1/save", json=data)).status_code == 404
    app.identity["channel_user_id"] = "31"
    assert (await app.client.post(BASE + "/1/save", json=data)).status_code == 200
    app.session.post.return_value = response({"id": "91"})
    await asyncio.gather(listener.notify_discord(payload), listener.notify_discord(payload))
    assert app.session.post.call_count == 2
    assert app.session.post.call_args.kwargs["json"] == {
        "content": r"example \*hello\* Science https://www.twitch.tv/example", "allowed_mentions": {"parse": []}
    }


async def test_disconnect_during_retry(app):
    entry = await connected(app)
    entry["events"]["stream"]["enabled"] = True
    await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": entry["events"]})
    app.session.post.return_value = response({"retry_after": 0}, 429)
    listener = StreamEvents(app.bot)
    ready = listener.discord._ready
    app.session.delete.return_value = response({}, 503)

    async def revoke():
        if app.session.post.call_count == 2:
            assert (await app.client.post(BASE + "/1/disconnect", json=CSRF)).status_code == 502
            listener.discord._ready = ready
        return True

    listener.discord._ready = revoke
    await listener.notify_discord(SimpleNamespace(type="live", id="1", broadcaster=SimpleNamespace(id="31", name="user")))
    assert app.session.post.call_count == 2
    assert (await app.client.get(BASE)).json()["destinations"][0]["revoking"]
    app.session.delete.return_value = response({}, 204)
    assert (await app.client.post(BASE + "/1/disconnect", json=CSRF)).status_code == 200
    assert not (await app.client.get(BASE)).json()["destinations"]


@pytest.mark.parametrize("template", ["", "{streamer.name}", "{{title}}", "{clip_url}", "x" * 2001, "😀" * 1001])
def test_invalid_templates(template):
    with pytest.raises(ValueError):
        render("stream", template)


async def test_manual_webhook_is_never_deleted(app, monkeypatch):
    await connected(app)
    monkeypatch.setattr(settings, "DISCORD_PATCH_NOTES_WEBHOOK_URL", discord_url())
    assert (await app.client.post(BASE + "/1/disconnect", json=CSRF)).status_code == 502
    app.session.delete.assert_not_called()


def discord_url():
    return "https://discord.com/api/webhooks/123/private-token"


async def test_disabled_and_failed_exchange(app, monkeypatch, caplog):
    app.session.post.side_effect = RuntimeError(discord_url())
    result = await app.client.get(await start(app))
    assert result.headers["location"].endswith("=error")
    assert "private-token" not in caplog.text + result.text
    monkeypatch.setattr(settings, "DISCORD_WEBHOOK_KEY", "invalid")
    assert not (await app.client.get(BASE)).json()["configured"]
    assert (await app.client.post(BASE + "/connect", json=CSRF)).status_code == 503


def test_upload_and_clip_placeholders_are_scoped():
    assert "youtube.com" in render("upload", "{video_url}")
    assert "clips.twitch.tv" in render("clip", "{clip_url}")
    with pytest.raises(ValueError):
        render("clip", "{clip_url}", url="https://clips.twitch.tv.attacker.invalid/clip")
    with pytest.raises(ValueError):
        render("upload", "{category}")


async def test_pause_and_disconnect_without_oauth(app, monkeypatch):
    entry = await connected(app)
    events = entry["events"]
    events["stream"]["enabled"] = True
    assert (await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": events})).status_code == 200
    monkeypatch.setattr(settings, "DISCORD_CLIENT_SECRET", "")
    assert not (await app.client.get(BASE)).json()["configured"]
    entry = (await app.client.get(BASE)).json()["destinations"][0]
    events["stream"]["enabled"] = False
    assert (await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": events})).status_code == 200
    assert not (await app.client.get(BASE)).json()["destinations"][0]["events"]["stream"]["enabled"]
    assert (await app.client.post(BASE + "/1/disconnect", json=CSRF)).status_code == 200
    app.session.delete.assert_called_once()


async def test_missing_key_marks_revocation_pending(app, monkeypatch):
    await connected(app)
    with monkeypatch.context() as scope:
        scope.setattr(settings, "DISCORD_WEBHOOK_KEY", "")
        assert (await app.client.post(BASE + "/1/disconnect", json=CSRF)).status_code == 502
        assert (await app.client.get(BASE)).json()["destinations"][0]["revoking"]
        app.session.delete.assert_not_called()
    assert (await app.client.post(BASE + "/1/disconnect", json=CSRF)).status_code == 200


@pytest.mark.parametrize("failure", ["lookup", "database", "wrong-channel"])
async def test_cleanup_after_failed_authorization(app, failure):
    if failure == "lookup":
        app.session.get.side_effect = TimeoutError()
    elif failure == "database":
        async with app.db.acquire() as conn:
            await conn.execute("""CREATE TRIGGER fail_insert BEFORE INSERT ON discord_destinations
                                  BEGIN SELECT RAISE(ABORT, 'bad write'); END""")
    else:
        app.session.get.return_value = response(dict(HOOK, channel_id="999"))
    assert (await app.client.get(await start(app))).headers["location"].endswith("=error")
    app.session.delete.assert_called_once_with("https://discord.com/api/v10/webhooks/123/private-token",
                                               allow_redirects=False)
    assert not (await app.client.get(BASE)).json()["destinations"]


@pytest.mark.parametrize("protected", ["another-owner", "manual", "conflicting-id", "unknown-registration"])
async def test_cleanup_fails_closed(app, monkeypatch, protected):
    if protected == "another-owner":
        await connected(app)
        app.identity["channel_user_id"] = "32"
    elif protected == "manual":
        monkeypatch.setattr(settings, "DISCORD_STREAM_ROUTES", '[{},{"webhook":"' + discord_url() + '"}]')
    elif protected == "unknown-registration":
        async with app.db.acquire() as conn:
            await conn.execute("DROP TABLE discord_destinations")
    app.session.get.return_value = response(dict(HOOK, id="999") if protected == "conflicting-id"
                                            else dict(HOOK, channel_id="999"))
    assert (await app.client.get(await start(app))).headers["location"].endswith("=error")
    app.session.delete.assert_not_called()


async def test_cleanup_respects_provider_rate_limit(app):
    app.session.get.return_value = response({"retry_after": 60}, 429)
    assert (await app.client.get(await start(app))).headers["location"].endswith("=error")
    app.session.delete.assert_not_called()


async def test_legacy_events_expand_only_on_read_and_new_sources_require_opt_in(app):
    entry = await connected(app)
    legacy = {key: entry["events"][key] for key in ("stream", "upload", "clip")}
    for item in legacy.values():
        item["enabled"] = True
    async with app.db.acquire() as conn:
        await conn.execute("UPDATE discord_destinations SET events=?", (json.dumps(legacy),))
    events = (await app.client.get(BASE)).json()["destinations"][0]["events"]
    assert {key for key, item in events.items() if item["enabled"]} == set(legacy)
    async with app.db.acquire() as conn:
        assert json.loads((await conn.fetchone("SELECT events FROM discord_destinations"))["events"]) == legacy
    assert (await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": legacy})).status_code == 422
    for key, link in (("youtube_live", "{video_url}"), ("viewer_clip", "{clip_url}")):
        assert events[key]["enabled"] is False
        template = "New {title} " + link
        preview = await app.client.post(BASE + "/preview", json={**CSRF, "event": key, "template": template})
        assert preview.json()["content"] == render(key, template)
        events[key] = dict(enabled=True, template=template)
    events["clip"]["enabled"] = events["upload"]["enabled"] = False
    assert (await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": events})).status_code == 200
    assert (await app.client.get(BASE)).json()["destinations"][0]["events"] == events
    events["community_posts"] = dict(enabled=True, template="post")
    assert (await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": events})).status_code == 422


async def test_save_rejects_stale_or_missing_revision_without_reenabling_delivery(app):
    entry = await connected(app)
    body = {**CSRF, "events": entry["events"]}
    assert (await app.client.post(BASE + "/1/save", json=body)).status_code == 422
    for invalid in (None, True, -1, "0", 2**63):
        assert (await app.client.post(BASE + "/1/save", json={**body, "revision": invalid})).status_code == 422
    body["revision"] = entry["revision"]
    body["events"]["stream"]["enabled"] = True
    saved = await app.client.post(BASE + "/1/save", json=body)
    assert saved.json()["revision"] == entry["revision"] + 1
    body["events"]["stream"]["enabled"] = False
    paused = await app.client.post(BASE + "/1/save", json={**body, "revision": saved.json()["revision"]})
    assert paused.status_code == 200
    body["events"]["stream"]["enabled"] = True
    assert (await app.client.post(BASE + "/1/save", json=body)).status_code == 409
    latest = (await app.client.get(BASE)).json()["destinations"][0]
    assert latest["revision"] == paused.json()["revision"]
    assert not latest["events"]["stream"]["enabled"]


async def test_staged_media_delivery(app, monkeypatch):
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)
    from dataclasses import replace
    from bot.services.stream import discord as delivery
    from datetime import UTC, datetime, timedelta
    from bot.services.channels.youtube_websub import Subscription

    entry = await connected(app)
    sender = DiscordStreams("[]")
    app.session.post.reset_mock()
    app.session.post.return_value = response({"id": "12"})
    slug = "abcdefghijk"
    clip = dict(id=slug, broadcaster_id="31", creator_id="89", url="https://clips.twitch.tv/" + slug, title="@everyone")
    await sender.published_clip(app.bot.services, "31", clip)
    app.session.post.assert_not_called()
    for kind in ("clip", "upload"):
        entry["events"][kind]["enabled"] = True
    result = await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": entry["events"]})
    assert result.status_code == 200
    await sender.published_clip(app.bot.services, "31", dict(clip, broadcaster_id="32"))
    await sender.published_clip(app.bot.services, "31", dict(clip, url=clip["url"] + "/edit"))
    app.session.post.assert_not_called()
    await asyncio.gather(*(sender.published_clip(app.bot.services, "31", clip) for _ in range(3)))
    assert app.session.post.call_count == 1
    now = datetime.now(UTC)
    channel = "UC" + "x" * 22
    link = Subscription("31", channel, b"x" * 32, now - timedelta(hours=1), now + timedelta(hours=1), connected_at="first")
    video = dict(id=slug, snippet=dict(channelId=channel, liveBroadcastContent="none",
                 publishedAt=now.isoformat(), title="Upload"), status=dict(privacyStatus="public", uploadStatus="processed"))
    async with app.db.acquire() as db:
        from storage.migrations.core.v040_youtube_chat import migrate as youtube
        await youtube(db)
        await db.execute("INSERT INTO youtube_chat_connections VALUES ('32',?,'test','','','','first','')", (channel,))
    await sender.verified_uploads(app.bot.services, link, now, (slug,), {"items": [video]})
    assert app.session.post.call_count == 1
    async with app.db.acquire() as db:
        await db.execute("INSERT INTO youtube_chat_connections VALUES ('31',?,'test','','','','first','')", (channel,))
    for binding in (None, "previous"):
        await sender.verified_uploads(app.bot.services, replace(link, connected_at=binding), now, (slug,), {"items": [video]})
    assert app.session.post.call_count == 1

    clock = MagicMock(return_value=0)
    monkeypatch.setattr(delivery, "time", SimpleNamespace(monotonic=clock))

    async def expire():
        clock.return_value = 3600
        return HOOK

    app.session.get.return_value.json.side_effect = expire
    await sender.verified_uploads(app.bot.services, link, now, (slug,), {"items": [video]})
    assert clock.return_value == 3600
    assert app.session.post.call_count == 1

    async def reconnect():
        async with app.db.acquire() as db:
            await db.execute("UPDATE youtube_chat_connections SET connected_at='next' WHERE broadcaster_id='31'")
        return HOOK

    app.session.get.return_value.json.side_effect = reconnect
    await sender.verified_uploads(app.bot.services, link, now, (slug,), {"items": [video]})
    assert app.session.post.call_count == 1
    app.session.get.return_value.json.side_effect = None
    link = replace(link, connected_at="next")
    for _ in range(2):
        await sender.verified_uploads(app.bot.services, link, now, (slug,), {"items": [video]})
    assert app.session.post.call_count == 2
    assert "youtube.com/watch?v=" + slug in app.session.post.call_args.kwargs["json"]["content"]
    assert all(call.kwargs["json"]["allowed_mentions"] == {"parse": []} for call in app.session.post.call_args_list)


async def enable_clips(app):
    entry = await connected(app)
    entry["events"]["clip"]["enabled"] = True
    assert (await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": entry["events"]})).status_code == 200
    app.session.post.reset_mock()
    app.session.post.return_value = response({"id": "91"})
    return entry, dict(id="abc", broadcaster_id="31", creator_id="89", url="https://clips.twitch.tv/abc")


@pytest.mark.parametrize("change", ["disconnect", "disable"])
async def test_clip_rechecks_owner_and_destination_after_lookup(app, monkeypatch, change):
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)
    entry, clip = await enable_clips(app)

    async def change_binding():
        if change == "disconnect":
            app.channels.clear()
        else:
            entry["events"]["clip"]["enabled"] = False
            entry["revision"] += 1
            result = await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": entry["events"]})
            assert result.status_code == 200
        return HOOK

    app.session.get.return_value.json.reset_mock()
    app.session.get.return_value.json.side_effect = change_binding
    await DiscordStreams("[]").published_clip(app.bot.services, "31", clip)
    app.session.get.return_value.json.assert_awaited()
    app.session.post.assert_not_called()


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 503])
async def test_clip_redelivery_after_provider_failure(app, monkeypatch, status):
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)
    _, clip = await enable_clips(app)
    app.session.post.side_effect = [response({"retry_after": 0}, status), response({"id": "91"})]
    await DiscordStreams("[]").published_clip(app.bot.services, "31", clip)
    assert app.session.post.call_count == (2 if status == 429 else 1)
    await asyncio.gather(*(DiscordStreams("[]").published_clip(app.bot.services, "31", clip) for _ in range(10)))
    assert app.session.post.call_count == (1 if status == 503 else 2)
