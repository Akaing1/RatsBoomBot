import asyncio
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from storage.migrations.core.v104_youtube_upload_inbox import migrate as migrate_inbox
from fastapi import FastAPI, Request

from bot.services.channels.youtube_discovery import DiscoveryBudget
from bot.services.channels.youtube_uploads import UploadQuotaExceeded, UploadTrigger, budget_key
from bot.services.channels.youtube_websub import MAX_BYTES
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
    assert (await app.client.post(BASE + "/1/save", json={**CSRF, "revision": entry["revision"], "events": entry["events"]})).status_code == 200
    app.session.post.reset_mock()
    app.session.post.return_value = response({"id": "91"})
    link = replace(LINK, broadcaster_id="31", connected_at="enrolled")
    async with app.db.acquire() as db:
        await migrate_inbox(db)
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
        await u.app.client.post(BASE + "/1/save", json={**CSRF, "revision": u.entry["revision"] + 1, "events": u.entry["events"]})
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
    u.trigger.now = lambda: NOW + timedelta(minutes=1)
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
    u.trigger.now = lambda: NOW + timedelta(minutes=1)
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
    for minute in (1, 3, 7):
        u.trigger.now = lambda: NOW + timedelta(minutes=minute)
        assert (await u.post()).status_code == 202
    assert u.transport.await_count == 3
    assert u.app.session.post.call_count == 2


@pytest.mark.parametrize("state", ["unchanged", "revoked", "relinked", "commands"])
async def test_durable_retry_after_quota_restart(upload, tmp_path, state, monkeypatch):
    import asqlite

    u = upload
    u.transport.side_effect = UploadQuotaExceeded()
    assert (await u.post()).status_code == 202  # the only signed delivery
    u.transport.assert_awaited_once()
    u.app.session.post.assert_not_called()

    if state == "commands":
        from storage.migrations.core.v106_discord_interaction_receipts import migrate as commands
        from web.discord_interactions import router
        async with u.app.db.acquire() as conn:
            await commands(conn)
        monkeypatch.setattr(settings, "DISCORD_INTERACTIONS_ENABLED", True)
        monkeypatch.setattr(settings, "DISCORD_PUBLIC_KEY", "ab" * 32)
        u.app.client._transport.app.include_router(router)
        result = await u.app.client.post(BASE + "-commands", json={
            **CSRF, "broadcaster_id": "31", "destination_id": 1, "revision": 0, "enabled": True})
        assert result.status_code == 200
    budget = DiscoveryBudget(tmp_path / "project.db")
    assert budget.exhausted(int(NOW.timestamp()), "videos.list")
    links = dict(u.links)
    async with asqlite.create_pool(str(tmp_path / "test.db")) as pool:
        async with pool.acquire() as db:
            pending = await db.fetchone("SELECT video_id FROM youtube_upload_inbox WHERE completed=0")
            assert pending and pending[0] == VIDEO
            if state == "revoked":
                links.clear()
            elif state == "relinked":
                links["31"] = replace(u.link, connected_at="replacement")
                budget.set_enabled(budget_key(links["31"]), True)
                await db.execute("UPDATE youtube_chat_connections SET connected_at='replacement' WHERE broadcaster_id='31'")

        services = SimpleNamespace(db=pool, broadcasters=u.app.bot.services.broadcasters)
        lookup = AsyncMock(return_value={"items": [video(VIDEO)]})
        clock = NOW
        worker = UploadTrigger(services, DiscordStreams("[]"), budget, links.get, lookup, now=lambda: clock)
        await worker.retry_pending()
        lookup.assert_not_awaited()
        u.app.session.post.assert_not_called()
        clock += timedelta(days=1)
        assert not budget.exhausted(int(clock.timestamp()), "videos.list")
        await worker.retry_pending()
        clock += timedelta(hours=1)
        await worker.retry_pending()
        if state in ("unchanged", "commands"):
            lookup.assert_awaited_once_with(u.link, {"id": VIDEO, "part": "snippet,status,liveStreamingDetails"})
            u.app.session.post.assert_called_once()
            assert VIDEO in u.app.session.post.call_args.kwargs["json"]["content"]
        else:
            lookup.assert_not_awaited()
            u.app.session.post.assert_not_called()


@pytest.mark.parametrize("change", ["edit", "reenroll", "disabled", "expired", "unchanged"])
async def test_concurrent_workers_after_cancel(upload, monkeypatch, change):
    u = upload
    u.transport.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await u.trigger.notify("31", atom(VIDEO), signed(atom(VIDEO), u.link))
    u.transport.side_effect = None
    await u.post()  # signed replay cannot bypass the initial retry delay
    assert u.transport.await_count == 1
    clock = NOW + timedelta(minutes=1)
    if change == "edit":
        async with u.app.db.acquire() as db:
            await db.execute("UPDATE discord_destinations SET revision=revision+1")
    elif change == "reenroll":
        u.links["31"] = replace(u.link, secret=b"b" * 32)
    elif change == "disabled":
        monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", False)
    elif change == "expired":
        clock = NOW + timedelta(hours=48)
        u.links["31"] = replace(u.link, expires_at=clock + timedelta(days=1))
    workers = [UploadTrigger(u.app.bot.services, DiscordStreams(), u.budget, u.links.get,
                             u.transport, now=lambda: clock) for _ in range(5)]
    await asyncio.gather(*(worker.retry_pending() for worker in workers))
    assert u.transport.await_count == (2 if change == "unchanged" else 1)
    assert u.app.session.post.call_count == int(change == "unchanged")


@pytest.mark.parametrize("status", [400, 503])
async def test_retry_only_definite_rejections(upload, status):
    u = upload
    u.app.session.post.side_effect = [response({}, status), response({"id": "92"})]
    await u.post()
    u.trigger.now = lambda: NOW + timedelta(minutes=1)
    await u.trigger.retry_pending()
    assert u.app.session.post.call_count == (2 if status == 400 else 1)
    async with u.app.db.acquire() as db:
        row = await db.fetchone("SELECT message_id FROM discord_stream_posts")
        assert row[0] == ("92" if status == 400 else None)


async def test_worker_disabled_and_missing_dependencies(upload, monkeypatch):
    worker = upload.trigger
    worker.retry_pending = AsyncMock()
    with monkeypatch.context() as patch:
        patch.setattr(settings, "DISCORD_MEDIA_ENABLED", False)
        await worker.start()
        assert worker._worker is None
    for name in ("discord", "budget", "lookup", "videos_list", "services"):
        with monkeypatch.context() as patch:
            patch.setattr(worker, name, None)
            await worker.start()
            assert worker._worker is None
    worker.retry_pending.assert_not_awaited()


async def test_worker_restarts_after_quota_and_survives_tick_failure(upload, monkeypatch):
    u = upload
    u.transport.side_effect = UploadQuotaExceeded()
    await u.post()
    u.transport.side_effect = None
    u.transport.reset_mock()
    clock = NOW
    ticks = asyncio.Queue()
    advance = asyncio.Event()

    async def sleep(seconds):
        ticks.put_nowait(seconds)
        await advance.wait()
        advance.clear()

    worker = UploadTrigger(u.app.bot.services, DiscordStreams(), u.budget, u.links.get,
                           u.transport, now=lambda: clock, sleep=sleep)
    original = worker.retry_pending
    worker.retry_pending = AsyncMock(side_effect=RuntimeError())
    try:
        await asyncio.gather(worker.start(), worker.start())
        assert await asyncio.wait_for(ticks.get(), 2) == 60
        worker.retry_pending.assert_awaited_once()
        worker.retry_pending = original
        clock += timedelta(days=1)
        advance.set()
        assert await asyncio.wait_for(ticks.get(), 2) == 60
        u.transport.assert_awaited_once()
        u.app.session.post.assert_called_once()
        monkeypatch.setattr(settings, "DISCORD_MEDIA_ENABLED", False)
        advance.set()
        await asyncio.wait_for(worker._worker, 2)
        assert ticks.empty()
    finally:
        await worker.stop()


async def test_worker_cancelled_lookup_resumes_after_lease(upload):
    u = upload
    u.transport.return_value = {"items": []}
    await u.post()
    started = asyncio.Event()

    async def blocked(*args):
        started.set()
        await asyncio.Event().wait()

    u.trigger.now = lambda: NOW + timedelta(minutes=2)
    u.transport.side_effect = blocked
    try:
        await u.trigger.start()
        await asyncio.wait_for(started.wait(), 2)
    finally:
        await u.trigger.stop()
    u.app.session.post.assert_not_called()
    assert not u.trigger.lock.locked()
    u.transport.side_effect = None
    u.transport.return_value = {"items": [video(VIDEO)]}
    assert await u.trigger.retry_pending() == 0
    u.trigger.now = lambda: NOW + timedelta(minutes=5)
    assert await u.trigger.retry_pending() == 1
    u.app.session.post.assert_called_once()


async def test_lookup_failure_cannot_starve_next_page(upload):
    u = upload
    u.transport.return_value = {"items": []}
    await u.post()
    async with u.app.db.acquire() as db:
        await db.executemany("""
            INSERT INTO youtube_upload_inbox (broadcaster_id,channel_id,binding,video_id,retry_until)
            VALUES ('bad', ?, 'old', ?, ?)
        """, [(CHANNEL, str(i), int(NOW.timestamp()) + 3600) for i in range(100)])

    def lookup(owner):
        if owner == "bad":
            raise RuntimeError()
        return u.links.get(owner)

    u.trigger.lookup = lookup
    u.trigger.now = lambda: NOW + timedelta(minutes=2)
    u.transport.return_value = {"items": [video(VIDEO)]}
    assert await u.trigger.retry_pending() == 0
    assert await u.trigger.retry_pending() == 1
    u.app.session.post.assert_called_once()


async def test_service_lifecycle_injects_only_shared_budget_and_stops_before_chat(upload):
    from bot.services.container import ServiceContainer
    from unittest.mock import MagicMock

    u = upload
    service = ServiceContainer.__new__(ServiceContainer)
    service.db = u.app.db
    service.broadcasters = u.app.bot.services.broadcasters
    service.discord = DiscordStreams("[]")
    service._upload_lookup = None
    service._videos_list = None
    service.upload_trigger = None
    service._start_command_cleanup = MagicMock()
    service._stop_command_cleanup = AsyncMock()
    for name in ("timers", "ads", "shoutouts", "league", "live_chat", "raid_bosses",
                 "automatic_shoutouts", "passive_points", "stream_logs"):
        setattr(service, name, SimpleNamespace(start=AsyncMock(), stop=AsyncMock()))
    service.raid_bosses.start_holiday_clock = MagicMock()
    service.live_chat.discovery_budget = u.budget
    await service.start()
    assert service.upload_trigger is None
    service._upload_lookup, service._videos_list = u.links.get, u.transport
    service.live_chat._youtube_budget_failed = False
    service.live_chat.discovery_budget = None
    await service.start()
    assert service.upload_trigger is None
    service.live_chat.discovery_budget = u.budget
    service.live_chat._youtube_budget_failed = True
    await service.start()
    assert service.upload_trigger is None
    service.live_chat._youtube_budget_failed = False
    await service.start()
    worker = service.upload_trigger
    try:
        assert worker.budget is u.budget and worker.discord is service.discord
        task = worker._worker
        assert task and not task.done()
        await service.start()
        assert service.upload_trigger is worker and worker._worker is task

        async def stopped():
            assert task.done() and service.upload_trigger is None
        service.live_chat.stop.side_effect = stopped
    finally:
        await service.stop()
    await worker.start()  # A queued start cannot revive the detached worker.
    assert task.done() and worker._worker is None
    u.transport.assert_not_awaited()
    u.app.session.post.assert_not_called()


async def test_restart_bounds_due_uploads_across_fresh_workers(upload):
    u = upload
    u.transport.return_value = {"items": []}
    for first in (0, 100):
        ids = tuple(f"{n:011}" for n in range(first, first + 100))
        assert (await u.post(atom(*ids))).status_code == 202
    u.transport.reset_mock()
    for expected in (2, 4, 4):
        worker = UploadTrigger(u.app.bot.services, DiscordStreams(), u.budget, u.links.get,
                               u.transport, now=lambda: NOW + timedelta(minutes=1))
        await worker.retry_pending()
        assert u.transport.await_count == expected
    batches = [call.args[1]["id"].split(",") for call in u.transport.await_args_list]
    assert [len(batch) for batch in batches] == [50] * 4
    assert len(set().union(*batches)) == 200
    u.app.session.post.assert_not_called()
