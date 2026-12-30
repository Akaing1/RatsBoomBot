"""Exercise the real Twitch viewer session and Discord routes with isolated SQLite and fake providers."""
import asyncio
import base64
from contextlib import AsyncExitStack
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlsplit

import asqlite
import httpx
import pytest

from config.settings import settings
from storage import migration_runner
from storage.migrations import MIGRATIONS
from web.app import app
from web.shared.oauth import TwitchTokenResponse, TwitchUser
from web.viewer import discord, routers

BASE = "/me/api/discord"
CALLBACK = "/oauth/discord/viewer"
ORIGIN = "https://example.org"
GRANT = {"scope": "identify", "token_type": "Bearer", "access_token": "private-access", "refresh_token": "private-refresh"}
IDENTITY = {"id": "123456789012345678", "username": "alice_d", "email": "unrequested"}


def response(data, status=200):
    result = MagicMock(status=status)
    result.json = AsyncMock(return_value=data)
    result.__aenter__.return_value = result
    return result


@pytest.fixture
async def site(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DISCORD_VIEWER_LINKING_ENABLED", True)
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", ORIGIN)
    monkeypatch.setattr(settings, "DISCORD_VIEWER_REDIRECT_URI", ORIGIN + CALLBACK)
    monkeypatch.setattr(settings, "DISCORD_CLIENT_ID", "12345")
    monkeypatch.setattr(settings, "DISCORD_CLIENT_SECRET", "test-secret")
    session = MagicMock()
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    monkeypatch.setattr(discord.aiohttp, "ClientSession", factory)
    session.post.return_value = response(GRANT)
    session.get.return_value = response(IDENTITY)

    async def exchange(*, code, redirect_uri):
        return TwitchTokenResponse(code, "fake-refresh", 3600, [], "bearer")

    async def twitch(token):
        login = "alice" if token == "42" else "bob"
        return TwitchUser(token, login, login.title())

    monkeypatch.setattr(routers, "exchange_code_for_token", exchange)
    monkeypatch.setattr(routers, "fetch_twitch_user", twitch)
    channels = {channel: SimpleNamespace(login=name) for channel, name in [("10", "min"), ("11", "max")]}
    services = SimpleNamespace(broadcasters=SimpleNamespace(get_broadcasters=channels.copy, get_broadcaster=channels.get),
                               chatter_stats=SimpleNamespace(get_global_profile=AsyncMock(return_value=None)))
    bot = SimpleNamespace(services=services)
    monkeypatch.setattr(discord, "get_active_profile", lambda channel: SimpleNamespace(
        points=SimpleNamespace(display_name="Cheese")) if channel == "10" else None)
    async with asqlite.create_pool(str(tmp_path / "viewer.db")) as db, AsyncExitStack() as stack:
        await migration_runner.run_migrations(db)
        for module in (discord, routers):
            monkeypatch.setattr(module, "get_db", lambda: db)
            monkeypatch.setattr(module, "get_bot", lambda: bot)

        async def login(user="42"):
            client = await stack.enter_async_context(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=ORIGIN))
            if user is not None:
                start = await client.get("/me/connect")
                state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
                result = await client.get("/oauth/viewer/connect", params={"state": state, "code": user})
                assert result.headers["location"] == "/me"
                account = await client.get("/me")
                client.headers["X-Viewer-Binding"] = re.search(r'data-binding="([a-f0-9]+)"', account.text)[1]
                client.csrf = {"csrf_token": re.search(r'name="csrf_token" value="([^"]+)"', account.text)[1]}
            return client

        yield SimpleNamespace(db=db, login=login, session=session)


def test_shared_environment_cannot_enable_staged_routes(monkeypatch):
    import runpy
    for key in ("DISCORD_VIEWER_LINKING_ENABLED", "DISCORD_INTERACTIONS_ENABLED"):
        monkeypatch.setenv(key, "true")
    cfg = runpy.run_path("config/settings.py")["settings"]
    assert cfg.DISCORD_VIEWER_LINKING_ENABLED is False
    assert cfg.DISCORD_INTERACTIONS_ENABLED is False


async def test_disabled_even_with_valid_credentials(site, monkeypatch):
    client = await site.login()
    callback = await start(client)
    monkeypatch.setattr(settings, "DISCORD_VIEWER_LINKING_ENABLED", False)
    account = await client.get("/me")
    assert account.status_code == 200
    assert "data-viewer-discord" not in account.text and "viewer-discord.js" not in account.text
    assert not discord.configured()
    for path in (BASE, BASE + "/profile", callback):
        assert (await client.get(path)).status_code == 404
    for path in ("/connect", "/confirm", "/cancel", "/unlink"):
        assert (await client.post(BASE + path, json=client.csrf)).status_code == 404
    site.session.post.assert_not_called()
    site.session.get.assert_not_called()


async def start(client):
    response = await client.post(BASE + "/connect", json=client.csrf)
    assert response.headers["cache-control"] == "no-store"
    url = urlsplit(response.json()["url"])
    assert url.scheme == "https" and url.netloc == "discord.com"
    params = parse_qs(url.query)
    assert params["scope"] == ["identify"] and params["redirect_uri"] == [ORIGIN + CALLBACK]
    return CALLBACK + "?code=sensitive&state=" + params["state"][0]


async def pending(client):
    result = await client.get(await start(client))
    assert result.headers["location"] == "/me?discord_result=confirm"
    assert result.headers["referrer-policy"] == "no-referrer"
    status = await client.get(BASE)
    assert status.headers["cache-control"] == "no-store"
    state = status.json()
    assert state["linked"] is None and state["pending"]["id"] == IDENTITY["id"]
    assert state["pending"]["username"] == IDENTITY["username"]
    return {**client.csrf, "confirmation": state["pending"]["confirmation"]}


async def test_identify_confirm_read_only_channel_scope_and_unlink(site, monkeypatch):
    alice = await site.login()
    bob = await site.login("99")
    assert (await alice.get(BASE + "/profile")).status_code == 403
    decision = await pending(alice)
    site.session.post.assert_called_once()
    site.session.get.assert_called_once_with("https://discord.com/api/v10/users/@me",
        headers={"Authorization": "Bearer private-access"}, allow_redirects=False)
    assert site.session.post.call_args.kwargs["allow_redirects"] is False
    assert (await alice.get(BASE + "/profile")).status_code == 403
    assert (await bob.get(BASE)).json()["pending"] is None
    assert (await bob.post(BASE + "/confirm", json={**decision, **bob.csrf})).status_code == 409
    assert (await alice.post(BASE + "/confirm", json={**decision, "id": "222"})).status_code == 200
    assert (await alice.post(BASE + "/confirm", json=decision)).status_code == 409
    assert (await alice.post(BASE + "/connect", json=alice.csrf)).status_code == 409
    linked = (await alice.get(BASE)).json()["linked"]
    assert linked["id"] == IDENTITY["id"] and linked["username"] == "alice_d"
    assert len(linked["generation"]) == 32
    assert (await alice.get(BASE + "/profile")).json()["channels"] == []
    assert (await bob.get(BASE + "/profile?user_id=42")).status_code == 403

    async with site.db.acquire() as conn:
        link = await conn.fetchone("SELECT * FROM discord_viewer_links")
        cookie = alice.cookies.get("ratsboombot_session").split(".")[0]
        for secret in ("private-access", "private-refresh", "sensitive", "unrequested"):
            assert secret not in str(tuple(link)) and secret.encode() not in base64.b64decode(cookie)
        await conn.execute("INSERT INTO chatter_identities (user_id,login,display_name) VALUES ('42','alice','Alice')")
        await conn.execute("""INSERT INTO chatter_channel_observations (user_id,broadcaster_id)
                              VALUES ('42','10'),('42','11'),('42','12')""")
        await conn.execute("""INSERT INTO viewers (user_id,broadcaster_id,username,points)
                              VALUES ('42','10','old-login',25),('42','12','alice',57),('99','10','alice',500)""")
    snapshot = await alice.get(BASE + "/profile?user_id=99")
    assert snapshot.headers["cache-control"] == "no-store"
    assert snapshot.json() == {"discord_id": IDENTITY["id"], "login": "alice", "display_name": "Alice", "channels": [
        {"login": "min", "points": 25, "currency": "Cheese"},
        {"login": "max", "points": 0, "currency": "Points"}]}
    assert (await alice.post(BASE + "/profile", json={"points": 90})).status_code == 405
    async with site.db.acquire() as conn:
        rows = await conn.fetchall("SELECT points FROM viewers ORDER BY points")
        assert [row["points"] for row in rows] == [25, 57, 500]
    assert (await bob.post(BASE + "/unlink", json={**bob.csrf, **linked})).status_code == 409
    assert (await alice.post(BASE + "/unlink", json={**alice.csrf, **linked, "id": "777"})).status_code == 409
    monkeypatch.setattr(settings, "DISCORD_CLIENT_SECRET", "")
    assert (await alice.post(BASE + "/unlink", json={**alice.csrf, **linked})).status_code == 200
    assert (await alice.get(BASE + "/profile")).status_code == 403
    assert (await alice.post(BASE + "/connect", json=alice.csrf)).status_code == 503


async def test_auth_csrf_expiry_session_binding_and_replay(site):
    guest = await site.login(None)
    assert (await guest.get(BASE)).status_code == 401
    alice = await site.login()
    other = await site.login()
    for action in ("connect", "unlink", "confirm", "cancel"):
        assert (await alice.post(BASE + "/" + action, json={"csrf_token": "☃", "confirmation": "x"})).status_code == 403
    callback = await start(alice)
    assert (await other.get(callback)).headers["location"].endswith("=error")
    async with site.db.acquire() as conn:
        await conn.execute("UPDATE discord_viewer_attempts SET expires=unixepoch()")
    assert (await alice.get(callback)).headers["location"].endswith("=error")
    callback = await start(alice)
    assert (await alice.get(callback + "&error=access_denied")).headers["location"].endswith("=cancelled")
    assert (await alice.get(callback)).headers["location"].endswith("=error")
    site.session.post.assert_not_called()
    callback = await start(alice)
    results = await asyncio.gather(alice.get(callback), alice.get(callback))
    assert sorted(r.headers["location"] for r in results) == ["/me?discord_result=confirm", "/me?discord_result=error"]
    site.session.post.assert_called_once()
    assert (await other.get(BASE)).json()["pending"] is None
    nonce = (await alice.get(BASE)).json()["pending"]["confirmation"]
    assert (await other.post(BASE + "/confirm", json={**other.csrf, "confirmation": nonce})).status_code == 409
    async with site.db.acquire() as conn:
        await conn.execute("UPDATE discord_viewer_attempts SET expires=unixepoch()")
    assert (await alice.post(BASE + "/confirm", json={**alice.csrf, "confirmation": nonce})).status_code == 409
    first = await pending(alice)
    second = await pending(alice)
    assert (await alice.post(BASE + "/confirm", json=first)).status_code == 409
    assert (await alice.post(BASE + "/cancel", json=second)).status_code == 200
    assert (await alice.post(BASE + "/confirm", json=second)).status_code == 409


async def test_same_discord_cannot_be_claimed_twice_even_concurrently(site):
    alice, bob = await site.login(), await site.login("99")
    a, b = await pending(alice), await pending(bob)
    results = await asyncio.gather(alice.post(BASE + "/confirm", json=a), bob.post(BASE + "/confirm", json=b))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner, loser = (alice, bob) if results[0].status_code == 200 else (bob, alice)
    assert (await winner.get(BASE)).json()["linked"]["id"] == IDENTITY["id"]
    assert (await loser.get(BASE)).json()["pending"] is None
    assert (await loser.get(await start(loser))).headers["location"].endswith("=error")
    assert (await loser.get(BASE + "/profile")).status_code == 403


@pytest.mark.parametrize("interruption", ["logout", "replace"])
async def test_logout_or_new_attempt_during_provider_call(site, monkeypatch, interruption):
    alice = await site.login()
    stale_cookie = alice.cookies.get("ratsboombot_session")
    entered, resume = asyncio.Event(), asyncio.Event()

    async def delayed(code):
        entered.set()
        await resume.wait()
        return IDENTITY["id"], IDENTITY["username"]

    monkeypatch.setattr(discord, "identify", delayed)
    task = asyncio.create_task(alice.get(await start(alice)))
    await asyncio.wait_for(entered.wait(), 2)
    if interruption == "logout":
        await alice.post("/me/logout", data=alice.csrf)
    else:
        await start(alice)
    resume.set()
    result = await task
    if interruption == "logout":
        assert result.status_code == 401
        assert (await alice.get(BASE, headers={"Cookie": "ratsboombot_session=" + stale_cookie})).status_code == 401
    else:
        assert result.headers["location"].endswith("=error")
        assert (await alice.get(BASE)).json()["pending"] is None


@pytest.mark.parametrize("failure", ["scope", "timeout", "rate", "bot", "invalid_id"])
async def test_failed_provider_does_not_create_link_or_replay(site, failure):
    alice = await site.login()
    if failure == "scope":
        site.session.post.return_value = response(dict(GRANT, scope="identify guilds"))
    elif failure == "timeout":
        site.session.post.side_effect = TimeoutError("sensitive")
    elif failure == "rate":
        site.session.get.return_value = response({}, 429)
    elif failure == "bot":
        site.session.get.return_value = response(dict(IDENTITY, bot=True))
    else:
        site.session.get.return_value = response(dict(IDENTITY, id="123/../"))
    callback = await start(alice)
    for _ in range(2):
        result = await alice.get(callback)
        assert result.headers["location"] == "/me?discord_result=error"
    site.session.post.assert_called_once()
    assert (await alice.get(BASE)).json() == {
        "configured": True, "twitch_login": "alice", "linked": None, "pending": None, "binding": alice.headers["X-Viewer-Binding"]}


async def test_upgrade_from_103_preserves_existing_accounts_and_balances(tmp_path, monkeypatch):
    async with asqlite.create_pool(str(tmp_path / "upgrade.db")) as db:
        with monkeypatch.context() as context:
            context.setattr(migration_runner, "MIGRATIONS", MIGRATIONS[:103])
            await migration_runner.run_migrations(db)
        async with db.acquire() as conn:
            await conn.execute("INSERT INTO viewers (user_id,broadcaster_id,username,points) VALUES ('42','10','a',25)")
            await conn.execute("INSERT INTO viewer_sessions (token_hash,user_id,expires_at) VALUES ('test','42',123)")
        await migration_runner.run_migrations(db)
        await migration_runner.run_migrations(db)
        async with db.acquire() as conn:
            assert (await conn.fetchone("SELECT points FROM viewers WHERE user_id='42'"))["points"] == 25
            assert (await conn.fetchone("SELECT token_hash FROM viewer_sessions WHERE user_id='42'"))["token_hash"] == "test"
            assert not await conn.fetchone("SELECT 1 FROM discord_viewer_links")


async def test_panel_cannot_follow_a_twitch_account_switch_or_use_stale_identity(site):
    alice, bob = await site.login(), await site.login("99")
    stale = {"X-Viewer-Binding": alice.headers["X-Viewer-Binding"]}
    other = await pending(bob)
    assert (await bob.post(BASE + "/confirm", json=other)).status_code == 200
    for url in (BASE, BASE + "/profile"):
        assert (await bob.get(url, headers=stale)).status_code == 409
        assert (await bob.get(url, headers={"X-Viewer-Binding": ""})).status_code == 409
    for action in ("connect", "unlink", "confirm", "cancel"):
        assert (await bob.post(BASE + "/" + action, headers=stale,
                               json={**other, "id": IDENTITY["id"]})).status_code == 409
    assert (await bob.get(BASE + "/profile")).json()["discord_id"] == IDENTITY["id"]
    for action in ("confirm", "cancel"):
        malformed = '{"csrf_token":"' + alice.csrf["csrf_token"] + '","confirmation":"\\ud800"}'
        result = await alice.post(BASE + "/" + action, content=malformed, headers={"Content-Type": "application/json"})
        assert result.status_code == 400


async def test_relink_needs_fresh_identify_and_confirmation(site):
    alice = await site.login()
    old = await pending(alice)
    assert (await alice.post(BASE + "/confirm", json=old)).status_code == 200
    linked = (await alice.get(BASE)).json()["linked"]
    assert (await alice.post(BASE + "/unlink", json={**alice.csrf, **linked})).status_code == 200
    fresh = await pending(alice)
    assert (await alice.post(BASE + "/confirm", json=old)).status_code == 409
    assert (await alice.get(BASE + "/profile")).status_code == 403
    assert (await alice.post(BASE + "/confirm", json=fresh)).status_code == 200
    assert (await alice.get(BASE + "/profile")).json()["discord_id"] == IDENTITY["id"]
    assert (await alice.post(BASE + "/unlink", json={**alice.csrf, **linked})).status_code == 409
    assert (await alice.post(BASE + "/unlink", json={**alice.csrf, "id": linked["id"]})).status_code == 409
    current = (await alice.get(BASE)).json()["linked"]
    assert current["id"] == linked["id"] and current["generation"] != linked["generation"]


@pytest.mark.parametrize("path", [BASE, BASE + "/profile"])
async def test_revocation_during_private_read_fails_closed(site, monkeypatch, path):
    alice = await site.login()
    assert (await alice.post(BASE + "/confirm", json=await pending(alice))).status_code == 200
    original = asqlite.Connection.fetchone
    revoked = False

    async def fetch(conn, query, *args):
        nonlocal revoked
        row = await original(conn, query, *args)
        if not revoked and "FROM viewer_sessions WHERE token_hash" in query and row:
            async with site.db.acquire() as other:
                await other.execute("DELETE FROM viewer_sessions WHERE token_hash=?", (args[0][0],))
            revoked = True
        return row

    monkeypatch.setattr(asqlite.Connection, "fetchone", fetch)
    response = await alice.get(path)
    assert revoked
    assert response.status_code == 401
    assert IDENTITY["id"] not in response.text
