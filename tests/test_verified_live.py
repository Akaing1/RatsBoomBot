import asyncio
from dataclasses import replace

from bot.services.stream.discord import DiscordStreams
from bot.services.stream.youtube_announcement import LiveBinding, verified_live
from config.settings import settings
from storage.migrations.core.v040_youtube_chat import migrate
from test_discord_settings import BASE, CSRF, app, connected, response


async def test_public_live_is_independent_bound_and_deduplicated(app, monkeypatch):
    entry = await connected(app)
    app.session.post.reset_mock()
    app.session.post.return_value = response({"id": "12"})
    link = LiveBinding("31", "UC" + "a"*22, "2025-01-01T00:00:00Z")
    async with app.db.acquire() as db:
        await migrate(db)
        await db.execute("INSERT INTO youtube_chat_connections VALUES ('31',?,'test','','','',?,'')",
                         (link.channel_id, link.connected_at))
    status = dict(lifeCycleStatus="live", privacyStatus="public")
    snippet = dict(actualStartTime="2025-02-01T00:00:00Z", channelId=link.channel_id, title="Live")
    item = dict(id="abcDEF_1234", snippet=snippet, status=status)

    async def run(binding=link, current=True, **changes):
        await verified_live(DiscordStreams("[]"), app.bot.services, binding, dict(item, **changes),
                            is_current=lambda: current)

    await run()
    app.session.post.assert_not_called()
    entry["events"]["youtube_live"] = dict(enabled=True, template="Live {video_url}")
    result = await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": entry["events"]})
    assert result.status_code == 200
    await run()
    app.session.post.assert_not_called()
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)
    await run(current=False)
    await run(replace(link, connected_at="2024-01-01T00:00:00Z"))
    await run(status=dict(status, privacyStatus="unlisted"))
    await run(status=dict(status, lifeCycleStatus="testing"))
    await run(snippet=dict(snippet, channelId="other"))
    await run(snippet=dict(snippet, actualEndTime="2025-02-01T02:00:00Z"))
    await run(snippet=dict(snippet, actualStartTime="2024-01-01T00:00:00Z"))
    app.session.post.assert_not_called()
    await asyncio.gather(*(run() for _ in range(8)))
    assert app.session.post.call_count == 1
    assert app.session.post.call_args.kwargs["json"]["content"] == "Live https://www.youtube.com/watch?v=abcDEF_1234"
