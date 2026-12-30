import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.services.stream.discord import DiscordStreams
from bot.services.stream.viewer_clips import ViewerClipTick
from config.settings import settings
from test_discord_settings import app, enable_clips


@pytest.fixture
async def source(app, monkeypatch):
    entry, clip = await enable_clips(app)
    entry["events"]["viewer_clip"] = {"enabled": True, "template": "Viewer {clip_url}"}
    async with app.db.acquire() as db:
        await db.execute("UPDATE discord_destinations SET events=?", (json.dumps(entry["events"]),))
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    clip.update(creator_id="90", created_at=(start + timedelta(seconds=20)).isoformat())
    s = SimpleNamespace(app=app, clip=clip, clock=0, lookup=AsyncMock(return_value={"data": [clip]}))
    s.new = lambda: ViewerClipTick(app.bot.services, DiscordStreams(), "31", s.lookup,
                                   now=lambda: start + timedelta(seconds=s.clock), monotonic=lambda: s.clock)
    s.worker = s.new()
    await s.worker.tick()
    s.lookup.assert_not_awaited()
    s.clock = 60
    return s


async def test_concurrent_ticks_restart_overlap_and_dedup(source):
    s = source
    await asyncio.gather(*(s.worker.tick() for _ in range(12)))
    s.lookup.assert_awaited_once()
    assert s.lookup.call_args.args[0]["broadcaster_id"] == "31"
    assert s.lookup.call_args.args[0]["first"] == 50
    s.app.session.post.assert_called_once()
    assert s.app.session.post.call_args.kwargs["json"]["content"] == "Viewer " + s.clip["url"]
    s.clock += 60
    await s.worker.tick()
    s.app.session.post.assert_called_once()
    restarted = s.new()
    await restarted.tick()
    s.clock += 60
    s.clip.update(id="old", url="https://clips.twitch.tv/old")
    await restarted.tick()
    s.app.session.post.assert_called_once()


@pytest.mark.parametrize("change", ["revision=revision+1", "webhook_id='9876'", "revoking=1"])
async def test_consent_change_during_request(source, change):
    s = source

    async def lookup(query):
        async with s.app.db.acquire() as db:
            await db.execute("UPDATE discord_destinations SET " + change)
        return {"data": [s.clip]}

    s.lookup.side_effect = lookup
    s.app.session.get.reset_mock()
    await s.worker.tick()
    s.app.session.get.assert_not_called()
    s.app.session.post.assert_not_called()
    s.clock += 60
    await s.worker.tick()
    s.lookup.assert_awaited_once()


async def test_ineligible_or_malformed_results(source):
    s = source
    s.lookup.return_value = {"data": [None, {}, *(dict(s.clip, **changes) for changes in [
        {"creator_id": "89"}, {"creator_id": "31"}, {"creator_id": None}, {"broadcaster_id": "32"},
        {"url": s.clip["url"] + "/edit"}, {"created_at": "bad"}, {"created_at": "2026-01-01T00:00:30"},
        {"created_at": "2026-01-01T00:02:00Z"}, {"created_at": "2025-12-31T23:59:59Z"},
    ])]}
    await s.worker.tick()
    s.lookup.assert_awaited_once()
    s.app.session.post.assert_not_called()


async def test_off_and_lookup_failure_cooldown(source, monkeypatch):
    s = source
    with monkeypatch.context() as patch:
        patch.setattr(settings, "DISCORD_MEDIA_ENABLED", False)
        await s.worker.tick()
    await s.worker.tick()
    s.lookup.assert_not_awaited()
    s.clock += 60
    s.lookup.side_effect = TimeoutError()
    await s.worker.tick()
    s.clock += 59
    await s.worker.tick()
    s.lookup.assert_awaited_once()
    s.app.session.post.assert_not_called()


async def test_broadcaster_reconnected_between_ticks(source):
    s = source
    s.app.channels["31"] = object()
    await s.worker.tick()
    s.lookup.assert_not_awaited()
    s.clock += 60
    await s.worker.tick()
    s.lookup.assert_awaited_once()
    s.app.session.post.assert_not_called()
