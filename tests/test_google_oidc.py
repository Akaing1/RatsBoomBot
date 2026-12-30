"""Verify Google identity locally with synthetic keys and no discovery traffic."""

import time
from unittest.mock import AsyncMock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from web.shared import youtube_oauth as oauth


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def issue(monkeypatch, signing_key):
    monkeypatch.setattr(oauth.settings, "YOUTUBE_OPENID_ENABLED", True)
    public = jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key(), as_dict=True)
    public.update(kid="test", alg="RS256", use="sig")
    monkeypatch.setattr(oauth.settings, "YOUTUBE_CLIENT_ID", "client")
    monkeypatch.setattr(oauth, "_google_keys", AsyncMock(return_value={"keys": [public]}))

    def sign(*, key=signing_key, kid="test", **overrides):
        now = int(time.time())
        claims = dict(iss="https://accounts.google.com", aud="client", azp="client",
                      sub="109876543210987654321", nonce="challenge", iat=now, exp=now + 300)
        claims.update(overrides)
        return jwt.encode({k: v for k, v in claims.items() if v is not None},
                          key, algorithm="RS256", headers={"kid": kid})

    return sign


async def test_google_subject_stable_across_authorizations(issue):
    identity = await oauth.verify_google_identity(issue(), "challenge")
    assert isinstance(identity, str) and identity and "109876543210987654321" not in identity
    renewed = issue(iss="accounts.google.com", azp=None, nonce="new")
    assert await oauth.verify_google_identity(renewed, "new") == identity
    assert await oauth.verify_google_identity(issue(sub="209876543210987654321"), "challenge") != identity


@pytest.mark.parametrize("overrides", [
    {"iss": "https://accounts.google.com.invalid"}, {"iss": None},
    {"aud": "another-client"}, {"aud": None}, {"azp": "another-client"},
    {"nonce": "stale"}, {"nonce": None}, {"exp": 1}, {"exp": None},
    {"sub": None}, {"sub": ""}, {"sub": "  "}, {"sub": 123},
    {"kid": "unknown"},
])
async def test_reject_invalid_google_claim_or_key_id(issue, overrides):
    with pytest.raises(ValueError):
        await oauth.verify_google_identity(issue(**overrides), "challenge")


async def test_reject_wrong_signature_even_with_matching_key_id(issue):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(ValueError):
        await oauth.verify_google_identity(issue(key=other), "challenge")


@pytest.mark.parametrize("raw", ["", "bad.token.data", "missing-segments"])
async def test_reject_malformed_token(issue, raw):
    with pytest.raises(ValueError):
        await oauth.verify_google_identity(raw, "challenge")


async def test_callback_identity_survives_restart_and_shared_local_disconnect(issue, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from urllib.parse import parse_qs, urlparse
    import asqlite
    import httpx
    from bot.services.channels.live_chat import LiveChatService
    from storage.migration_runner import run_migrations
    from web.channel import auth
    from web.channel.routers import youtube

    monkeypatch.setattr(oauth.settings, "YOUTUBE_CLIENT_SECRET", "mock")
    monkeypatch.setattr(oauth.settings, "YOUTUBE_REDIRECT_URI", "https://example.invalid/callback")
    client = httpx.AsyncClient
    subject = "synthetic-principal"
    nonce = ""

    def provider(request):
        if str(request.url) == oauth.YOUTUBE_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "mock", "refresh_token": "mock",
                                             "id_token": issue(nonce=nonce, sub=subject)})
        assert request.url.path == "/youtube/v3/channels"
        return httpx.Response(200, json={"items": [{"id": "yt", "snippet": {"title": "Test"}}]})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(provider), **kw))
    async with asqlite.create_pool(str(tmp_path / "links.db")) as db:
        await run_migrations(db)
        service = LiveChatService(db)
        monkeypatch.setattr(youtube, "get_bot", lambda: SimpleNamespace(services=SimpleNamespace(live_chat=service)))

        async def authorize(owner):
            nonlocal nonce
            req = SimpleNamespace(session={auth.CHANNEL_USER_ID_KEY: owner})
            start = await youtube.connect_youtube(req, service.youtube_generation(owner))
            query = parse_qs(urlparse(start.headers["location"]).query)
            assert query["scope"] == ["openid " + oauth.YOUTUBE_CHAT_SCOPE]
            assert query["include_granted_scopes"] == ["false"]
            nonce = query["nonce"][0]
            result = await youtube.youtube_callback(req, code="mock", state=query["state"][0])
            return result.headers["location"]

        with monkeypatch.context() as legacy:
            legacy.setattr(oauth.settings, "YOUTUBE_OPENID_ENABLED", False)
            await service.connect_youtube("one", oauth.YouTubeChannel("yt", "Test"),
                                          oauth.YouTubeTokenResponse("a", "r", "2099-01-01T00:00:00Z"))
        assert not service.get_youtube_state("one").identity_verified
        for owner in ("one", "two"):
            assert "youtube_result=success" in await authorize(owner)
        service = LiveChatService(db)
        await service.setup()
        key = service.connections["one"].subject_key
        assert key == service.connections["two"].subject_key and subject not in key
        assert service.get_youtube_state("one").identity_verified
        subject = "different"
        assert "youtube_result=error" in await authorize("one")
        assert service.connections["one"].subject_key == key
        await service.disconnect_youtube("one", expected_generation=service.youtube_generation("one"))
        assert service.connections["two"].subject_key == key


async def test_disabled_legacy_flow_survives_v106_upgrade(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from urllib.parse import parse_qs, urlparse

    import asqlite
    import httpx
    from jinja2 import Environment, FileSystemLoader
    from bot.services.channels.live_chat import LiveChatService
    from storage import migration_runner
    from web.admin.auth import CSRF_SESSION_KEY
    from web.channel import auth
    from web.channel.routers import youtube

    assert oauth.settings.YOUTUBE_OPENID_ENABLED is False
    monkeypatch.setattr(oauth.settings, "YOUTUBE_CLIENT_ID", "client")
    monkeypatch.setattr(oauth.settings, "YOUTUBE_CLIENT_SECRET", "mock")
    monkeypatch.setattr(oauth.settings, "YOUTUBE_REDIRECT_URI", "https://example.invalid/callback")
    keys = AsyncMock()
    monkeypatch.setattr(oauth, "_google_keys", keys)
    client = httpx.AsyncClient
    calls = []

    def provider(request):
        calls.append(request.url.path)
        if str(request.url) == oauth.YOUTUBE_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "mock", "refresh_token": "refresh"})
        assert request.url.path == "/youtube/v3/channels"
        return httpx.Response(200, json={"items": [{"id": "new", "snippet": {"title": "Test"}}]})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(provider), **kw))
    async with asqlite.create_pool(str(tmp_path / "upgrade.db")) as db:
        with monkeypatch.context() as previous:
            previous.setattr(migration_runner, "MIGRATIONS", migration_runner.MIGRATIONS[:106])
            await migration_runner.run_migrations(db)
        async with db.acquire() as conn:
            await conn.execute("""INSERT INTO youtube_chat_connections
                (broadcaster_id, youtube_channel_id, youtube_channel_title, access_token, refresh_token, expires_at)
                VALUES ('owner', 'old', 'Old', 'existing', 'old-refresh', '2099-01-01T00:00:00Z')""")
            await conn.execute("INSERT INTO discord_interaction_receipts VALUES ('fixture', 123)")
        await migration_runner.run_migrations(db)
        await migration_runner.run_migrations(db)
        async with db.acquire() as conn:
            assert (await conn.fetchone("SELECT name FROM schema_migrations WHERE version=107"))[0] == "youtube_identity"
            assert (await conn.fetchone("SELECT expires FROM discord_interaction_receipts"))[0] == 123
        service = LiveChatService(db)
        await service.setup()
        assert service.connections["owner"].refresh_token == "old-refresh"
        state = service.get_youtube_state("owner")
        assert not state.identity_verified and not state.generation
        template = Environment(loader=FileSystemLoader("web/templates"), autoescape=True).get_template(
            "shared/youtube_settings.html")
        html = template.render(youtube_chat=state, csrf_token="csrf", settings_notebook=True)
        assert 'href="/channel/youtube/connect"' in html
        assert "generation" not in html and "OpenID" not in html

        monkeypatch.setattr(youtube, "get_bot", lambda: SimpleNamespace(services=SimpleNamespace(live_chat=service)))
        req = SimpleNamespace(session={auth.CHANNEL_USER_ID_KEY: "owner", CSRF_SESSION_KEY: "csrf"})
        start = await youtube.connect_youtube(req)
        query = parse_qs(urlparse(start.headers["location"]).query)
        assert query["scope"] == [oauth.YOUTUBE_CHAT_SCOPE]
        assert "nonce" not in query and query["include_granted_scopes"] == ["true"]
        result = await youtube.youtube_callback(req, code="mock", state=query["state"][0])
        assert "youtube_result=success" in result.headers["location"]
        assert calls == ["/token", "/youtube/v3/channels"]
        keys.assert_not_awaited()
        async with db.acquire() as conn:
            row = await conn.fetchone("""SELECT youtube_channel_id, google_subject_key, google_client_id
                                         FROM youtube_chat_connections""")
            assert tuple(row) == ("new", None, None)
        result = await youtube.disconnect_youtube(req, "csrf")
        assert "youtube_result=success" in result.headers["location"]
        assert "owner" not in service.connections
