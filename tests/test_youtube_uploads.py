import asyncio
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, Request

from bot.services.channels.youtube_discovery import DiscoveryBudget
from bot.services.channels.youtube_uploads import UploadQuotaExceeded, UploadTrigger, budget_key
from bot.services.channels.youtube_websub import INBOX_SCHEMA, MAX_BYTES
from bot.services.stream.discord import DiscordStreams
from config.settings import settings
from storage.migrations.core.v040_youtube_chat import migrate
from test_discord_settings import BASE, CSRF, HOOK, app, connected, response
from test_youtube_websub import CHANNEL, LINK, NOW, VIDEO, atom, signed
from web.youtube_uploads import upload_callback


def video(identity):
    return dict(id=identity, snippet=dict(channelId=CHANNEL, liveBroadcastContent="none",
                publishedAt=NOW.isoformat(), title="@everyone"), status=dict(privacyStatus="public", uploadStatus="processed"))


@pytest.fixture
async def upload(app, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", True)
    entry = await connected(app)
    entry["events"]["upload"]["enabled"] = True
    assert (await app.client.post(BASE + "/1/save", json={**CSRF, "events": entry["events"]})).status_code == 200
    app.session.post.reset_mock()
    app.session.post.return_value = response({"id": "91"})
    link = replace(LINK, broadcaster_id="31", connected_at="enrolled")
    async with app.db.acquire() as db:
        await db.execute(INBOX_SCHEMA)
        await migrate(db)
        await db.execute("INSERT INTO youtube_chat_connections VALUES ('31',?,'test','','','','enrolled','')", (CHANNEL,))
    links = {"31": link}
    budget = DiscoveryBudget(tmp_path / "project.db")
    budget.set_enabled(budget_key(link), True)
    transport = AsyncMock(return_value={"items": [video(VIDEO)]})
    trigger = UploadTrigger(app.bot.services, DiscordStreams("[]"), budget, links.get, transport, now=lambda: NOW)
    api = FastAPI()

    @api.post("/{owner}")
    async def callback(owner: str, request: Request):
        return await upload_callback(request, owner, trigger)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="https://test") as client:
        async def post(body=atom(VIDEO), owner="31", headers=None):
            return await client.post("/" + owner, content=body,
                                     headers=headers or {"X-Hub-Signature": signed(body, link)})
        yield SimpleNamespace(app=app, entry=entry, post=post, links=links, link=link, budget=budget,
                              transport=transport, trigger=trigger)


async def test_upload_http_replay_and_quota(upload):
    u = upload
    results = await asyncio.gather(*(u.post() for _ in range(10)))
    assert all(result.status_code == 202 for result in results)
    u.transport.assert_awaited_once_with(u.link, {"id": VIDEO, "part": "snippet,status,liveStreamingDetails"})
    assert u.budget.usage(int(NOW.timestamp())) == (1, 1)
    u.app.session.post.assert_called_once()
    data = u.app.session.post.call_args.kwargs["json"]
    assert data["allowed_mentions"] == {"parse": []}
    assert "youtube.com/watch?v=" + VIDEO in data["content"]


@pytest.mark.parametrize("case", ["disabled", "missing", "signature", "oversize", "duplicate", "owner", "revoked",
                                  "budget", "oauth", "destination", "lease"])
async def test_block_before_quota(upload, monkeypatch, case):
    u = upload
    params = {}
    status = 202
    if case == "disabled":
        monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", False)
        status = 404
    elif case == "oversize":
        params["body"] = b"x" * (MAX_BYTES + 1)
        status = 413
    elif case in {"missing", "duplicate", "signature"}:
        params["headers"] = [("X-Hub-Signature", "bad")] * (2 if case == "duplicate" else 1)
        if case == "missing":
            params["headers"] = {"Other": "header"}
        status = 400
    elif case == "owner":
        u.links["32"] = u.link
        params["owner"] = "32"
    elif case == "revoked":
        u.links.clear()
    elif case == "budget":
        u.budget.set_enabled(budget_key(u.link), False)
    elif case == "lease":
        u.trigger.now = lambda: u.link.expires_at
        status = 400
    elif case == "oauth":
        async with u.app.db.acquire() as db:
            await db.execute("UPDATE youtube_chat_connections SET connected_at='other'")
    else:
        u.entry["events"]["upload"]["enabled"] = False
        await u.app.client.post(BASE + "/1/save", json={**CSRF, "events": u.entry["events"]})
    assert (await u.post(**params)).status_code == status
    u.transport.assert_not_awaited()
    u.app.session.post.assert_not_called()
    assert u.budget.usage(int(NOW.timestamp())) == (0, 0)


@pytest.mark.parametrize("case", ["revoke", "lookup", "expiry", "budget", "channel", "live", "private"])
async def test_upload_revalidate(upload, case):
    u = upload

    async def lookup():
        u.links.clear()
        return HOOK

    async def fetch(link, query):
        item = video(VIDEO)
        if case == "revoke":
            u.links.clear()
        elif case == "lookup":
            u.app.session.get.return_value.json.side_effect = lookup
        elif case == "expiry":
            u.trigger.now = lambda: link.expires_at
        elif case == "budget":
            u.budget.set_enabled(budget_key(link), False)
        elif case == "channel":
            item["snippet"]["channelId"] = "UC" + "x" * 22
        elif case == "live":
            item["liveStreamingDetails"] = {}
        else:
            item["status"]["privacyStatus"] = "private"
        return {"items": [item]}

    u.transport.side_effect = fetch
    assert (await u.post()).status_code == 202
    u.transport.assert_awaited_once()
    if case == "lookup":
        assert not u.links
    u.app.session.post.assert_not_called()


async def test_replay_after_failure_and_quota_reset(upload):
    u = upload
    u.transport.side_effect = [TimeoutError("secret"), UploadQuotaExceeded(), {"items": [video(VIDEO)]}]
    failure = await u.post()
    assert failure.status_code == 503 and "secret" not in failure.text
    await u.post()
    await u.post()
    assert u.transport.await_count == 2
    assert u.budget.exhausted(int(NOW.timestamp()), "videos.list")
    u.app.session.post.assert_not_called()
    u.trigger.now = lambda: NOW + timedelta(days=1)
    await u.post()
    u.app.session.post.assert_called_once()
    assert u.budget.usage(int(u.trigger.now().timestamp())) == (1, 1)


async def test_upload_batch_and_retry_unprocessed(upload):
    u = upload
    ids = tuple(f"{n:011}" for n in range(100))
    u.transport.side_effect = [
        {"items": [dict(video(i), liveStreamingDetails={}) for i in ids[:50]]},
        {"items": [dict(video(i), liveStreamingDetails={}) for i in ids[50:-1]]},
        {"items": [video(ids[-1])]},
    ]
    assert (await u.post(atom(*ids))).status_code == 202
    u.app.session.post.assert_not_called()
    await u.post(atom(*ids))
    assert [len(call.args[1]["id"].split(",")) for call in u.transport.await_args_list] == [50, 50, 1]
    u.app.session.post.assert_called_once()


async def test_invalid_provider_page_and_rejected_delivery_stay_pending(upload):
    u = upload
    u.transport.side_effect = [{"items": [video("other-video")]}, {"items": [video(VIDEO)]},
                               {"items": [video(VIDEO)]}]
    assert (await u.post()).status_code == 503
    u.app.session.post.assert_not_called()
    u.app.session.post.side_effect = [response({}, 400), response({"id": "1"})]
    for _ in range(3):
        assert (await u.post()).status_code == 202
    assert u.transport.await_count == 3
    assert u.app.session.post.call_count == 2
