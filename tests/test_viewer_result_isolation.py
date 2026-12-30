"""A pending redirect after a wager must never disclose another viewer's result."""

import re
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import asqlite
import httpx
import pytest
from fastapi import Request

from bot.profiles import ChannelProfile, FeatureName
from loyalty.service import PointsService
from storage.migration_runner import run_migrations
from test_public_chatter_profiles import FakeChatterStats
from web.app import create_app
from web.public import routers as public
from web.viewer import routers as viewer


ACTIVITY = "/chatters/{}/channels/testchannel?tab=activity"
USERS = {"alice": "user-1", "bob": "user-2"}


async def sign_in(client, login):
    start = await client.get("/me/connect")
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    response = await client.get("/oauth/viewer/connect", params={"state": state, "code": login})
    assert response.status_code == 303 and response.headers["location"] == "/me"


@pytest.fixture
async def browser(tmp_path, monkeypatch):
    app = create_app()

    # Inspect the real signed session, or simulate a cookie from an older build.
    @app.get("/fixture/pending")
    async def pending(request: Request):
        return request.session.get("viewer_gamble_result")

    @app.post("/fixture/pending")
    async def restore_pending(request: Request, viewer_id: str | None = None):
        result = {"channel_id": "channel-1", "won": True, "bet": 137, "balance": 1371}
        if viewer_id is not None:
            result["viewer_id"] = viewer_id
        request.session["viewer_gamble_result"] = result

    async def exchange(*, code, redirect_uri):
        return SimpleNamespace(access_token=code)

    async def identify(login):
        return SimpleNamespace(user_id=USERS[login], login=login, display_name=login.title())

    monkeypatch.setattr(viewer, "exchange_code_for_token", exchange)
    monkeypatch.setattr(viewer, "fetch_twitch_user", identify)
    monkeypatch.setattr(viewer, "random", SimpleNamespace(random=lambda: 0.0))

    async with asqlite.create_pool(str(tmp_path / "results.db")) as db:
        await run_migrations(db)
        points = PointsService(None, db)
        await points.setup()
        async with db.acquire() as conn:
            await conn.execute("""INSERT INTO viewers (broadcaster_id, user_id, username, points, messages)
                                  VALUES ('channel-1', 'user-1', 'alice', 1234, 0)""")

        async def channel_profile(value, channel):
            login = next(name for name, uid in USERS.items() if value in (name, uid))
            profile = await FakeChatterStats().get_channel_profile("alice", channel)
            profile["identity"].update(user_id=USERS[login], login=login, display_name=login.title())
            profile["current_points"] = await points.get_points("channel-1", USERS[login])
            return profile

        runtime = SimpleNamespace(services=SimpleNamespace(
            chatter_stats=SimpleNamespace(get_channel_profile=channel_profile),
            features=SimpleNamespace(is_enabled=lambda _, feature: feature == FeatureName.POINTS),
            points=points,
        ))
        config = ChannelProfile(channel_name="TestChannel")
        for module in (viewer, public):
            monkeypatch.setattr(module, "get_bot", lambda: runtime)
            monkeypatch.setattr(module, "get_db", lambda: db)
            monkeypatch.setattr(module, "get_active_profile", lambda _: config)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
            yield client


async def leave_wager_pending(client):
    await sign_in(client, "alice")
    page = await client.get(ACTIVITY.format("alice"))
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    response = await client.post("/me/channels/testchannel/gamble", data={"csrf_token": csrf, "amount": "137"})
    assert response.status_code == 303 and response.headers["location"] == ACTIVITY.format("alice")
    assert (await client.get("/fixture/pending")).json()["balance"] == 1371
    return csrf


async def test_pending_result_displays_once_for_the_original_viewer(browser):
    await leave_wager_pending(browser)
    result = (await browser.get("/fixture/pending")).json()
    assert result["viewer_id"] == USERS["alice"]
    first = await browser.get(ACTIVITY.format("alice"))
    assert "You won 137 cheese! New balance: 1,371." in first.text
    assert "You won 137" not in (await browser.get(ACTIVITY.format("alice"))).text


@pytest.mark.parametrize("logout", [True, False], ids=["logout-then-login", "direct-account-switch"])
async def test_pending_wager_does_not_follow_a_shared_browser(browser, logout):
    csrf = await leave_wager_pending(browser)
    if logout:
        assert (await browser.post("/me/logout", data={"csrf_token": csrf})).status_code == 303
        assert (await browser.get("/fixture/pending")).json() is None
    await sign_in(browser, "bob")
    page = await browser.get(ACTIVITY.format("bob"))
    assert page.status_code == 200 and 'data-owner="1"' in page.text
    assert "You won 137" not in page.text and "1,371" not in page.text
    assert (await browser.get("/fixture/pending")).json() is None


@pytest.mark.parametrize("params", [{}, {"viewer_id": USERS["alice"]}], ids=["legacy", "wrong-viewer"])
async def test_unbound_or_mismatched_result_is_never_rendered(browser, params):
    await sign_in(browser, "bob")
    assert (await browser.post("/fixture/pending", params=params)).status_code == 200
    page = await browser.get(ACTIVITY.format("bob"))
    assert page.status_code == 200 and 'data-owner="1"' in page.text
    assert "You won 137" not in page.text and "1,371" not in page.text
