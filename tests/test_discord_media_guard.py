"""Exercise staged delivery with synthetic Twitch/Discord identities and isolated SQLite."""
import asyncio
import json

import pytest

from bot.services.stream import discord_settings
from bot.services.stream.discord import DiscordStreams
from config.settings import settings
from test_discord_settings import HOOK, app, enable_clips, response


async def test_verified_creator_and_independent_clip_consent(app, monkeypatch):
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)
    entry, clip = await enable_clips(app)
    sender = DiscordStreams()
    services = app.bot.services
    app.session.get.reset_mock()
    for creator in (None, "", 89, "089", "89 ", "90"):
        await sender.published_clip(services, "31", dict(clip, creator_id=creator))
    with monkeypatch.context() as scope:
        scope.setattr(settings, "BOT_ID", None)
        await sender.published_clip(services, "31", clip)
    app.session.get.assert_not_called()
    app.session.post.assert_not_called()

    events = entry["events"]
    events["viewer_clip"] = {"enabled": True, "template": "Viewer: {clip_url}"}
    events["clip"]["enabled"] = False
    async with app.db.acquire() as db:
        await db.execute("UPDATE discord_destinations SET events=?, revision=revision+1", (json.dumps(events),))
    await sender.published_clip(services, "31", clip)
    app.session.post.assert_not_called()
    await sender.published_clip(services, "31", dict(clip, creator_id="31"))
    await sender.published_clip(services, "31", dict(clip, creator_id="31"), command_id=clip["id"])
    app.session.post.assert_not_called()
    viewer = dict(clip, creator_id="90")
    await asyncio.gather(*(DiscordStreams().published_clip(services, "31", viewer) for _ in range(10)))
    assert app.session.post.call_count == 1
    assert app.session.post.call_args.kwargs["json"]["content"] == "Viewer: " + clip["url"]

    events["clip"]["enabled"] = True
    async with app.db.acquire() as db:
        await db.execute("UPDATE discord_destinations SET events=?, revision=revision+1", (json.dumps(events),))
    await DiscordStreams().published_clip(services, "31", dict(clip, title="Edited title"))
    assert app.session.post.call_count == 1


@pytest.mark.parametrize("change", ["revoking", "credential", "consent"])
async def test_recheck_before_retry_after_rate_limit(app, monkeypatch, change):
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)
    _, clip = await enable_clips(app)
    rejected = response({"retry_after": 0}, 429)

    async def mutate():
        async with app.db.acquire() as db:
            if change == "credential":
                other = discord_settings.encrypt("32", HOOK["id"], "other", HOOK["guild_id"], HOOK["channel_id"])
                await db.execute("UPDATE discord_destinations SET credential=?", (other,))
            elif change == "consent":
                await db.execute("UPDATE discord_destinations SET events='{}'")
            else:
                await db.execute("UPDATE discord_destinations SET revoking=1")
        return {"retry_after": 0}

    rejected.json.side_effect = mutate
    app.session.get.reset_mock()
    app.session.post.side_effect = [rejected, response({"id": "92"})]
    await DiscordStreams().published_clip(app.bot.services, "31", clip)
    app.session.get.assert_called_once()
    app.session.post.assert_called_once()
    async with app.db.acquire() as db:
        assert not await db.fetchone("SELECT 1 FROM discord_stream_posts")


async def test_different_hook_same_channel_rejected(app, monkeypatch):
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)
    _, clip = await enable_clips(app)
    app.session.get.return_value = response(dict(HOOK, id="456"))
    await DiscordStreams().published_clip(app.bot.services, "31", clip)
    app.session.post.assert_not_called()


async def test_media_disabled_on_entry_and_during_lookup(app, monkeypatch):
    _, clip = await enable_clips(app)
    app.session.get.reset_mock()
    sender = DiscordStreams()
    await sender.published_clip(app.bot.services, "31", clip)
    app.session.get.assert_not_called()
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)

    async def disable():
        monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", False)
        return HOOK

    lookup = response(HOOK)
    lookup.json.side_effect = disable
    app.session.get.return_value = lookup
    await sender.published_clip(app.bot.services, "31", clip)
    app.session.get.assert_called_once()
    app.session.post.assert_not_called()
    async with app.db.acquire() as db:
        assert not await db.fetchone("SELECT 1 FROM discord_stream_posts")


async def test_confirmed_command_clip_does_not_repeat_requester(app, monkeypatch):
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)
    _, clip = await enable_clips(app)
    clip.update(creator_id="31", title="Channel clipped by alice")
    for _ in range(2):
        await DiscordStreams().published_clip(app.bot.services, "31", clip, command_id=clip["id"])
    app.session.post.assert_called_once()
    payload = app.session.post.call_args.kwargs["json"]
    assert "alice" not in payload["content"] and "Stream highlight" in payload["content"]
    assert clip["url"] in payload["content"] and payload["flags"] == 4
