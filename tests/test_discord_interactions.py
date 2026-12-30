"""Exercise the production ASGI router with local signatures and isolated data only."""
import asyncio
import json
import time
from types import SimpleNamespace

import asqlite
import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cryptography.fernet import Fernet

from bot.services.stream.discord_settings import encrypt
from config.settings import settings
from storage.migrations import MIGRATIONS
from web import discord_interactions as interactions
from web.app import app, create_app

PATH = "/discord/interactions"
APP = "123456789012345678"
CHANNEL = {"type": 3, "name": "channel", "value": "RaT"}
COMMAND = {"type": 1, "name": "points", "options": [CHANNEL]}


def event(event_id=1, **changes):
    return {"type": 2, "id": str(event_id), "application_id": APP, "token": "sensitive",
            "guild_id": "999", "member": {"user": {"id": "101"}}, "data": COMMAND, **changes}


def signed(site, payload, offset=0):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload, indent=2).encode()
    timestamp = str(site.now + offset)
    signature = site.key.sign(timestamp.encode() + raw).hex()
    return dict(content=raw, headers={"Content-Type": "application/json", "X-Signature-Timestamp": timestamp,
                                      "X-Signature-Ed25519": signature})


def reply(result):
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    payload = result.json()
    assert payload["type"] == 4 and payload["data"]["flags"] == 64
    assert payload["data"]["allowed_mentions"] == {"parse": []}
    assert "sensitive" not in result.text
    return payload["data"]["content"]


@pytest.fixture
async def site(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    now = int(time.time())
    monkeypatch.setattr(interactions, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(settings, "DISCORD_PUBLIC_KEY", key.public_key().public_bytes_raw().hex())
    monkeypatch.setattr(settings, "DISCORD_CLIENT_ID", APP)
    monkeypatch.setattr(settings, "DISCORD_INTERACTIONS_ENABLED", True)
    monkeypatch.setattr(settings, "DISCORD_WEBHOOK_KEY", Fernet.generate_key())
    channels = {"10": SimpleNamespace(login="rat"), "11": SimpleNamespace(login="other")}
    bot = SimpleNamespace(services=SimpleNamespace(broadcasters=SimpleNamespace(get_broadcasters=channels.copy, get_broadcaster=channels.get)))
    monkeypatch.setattr(interactions, "get_bot", lambda: bot)
    monkeypatch.setattr(interactions, "get_active_profile", lambda key: SimpleNamespace(
        points=SimpleNamespace(display_name="Cheese")) if key == "10" else None)
    path = str(tmp_path / "interactions.db")
    async with asqlite.create_pool(path) as db:
        monkeypatch.setattr(interactions, "get_db", lambda: db)
        async with db.acquire() as conn:
            for migration in MIGRATIONS:
                if migration.version in (1, 8, 50, 103, 105, 106):
                    await migration.run(conn)
            await conn.execute("""INSERT INTO discord_destinations
                (broadcaster_id,guild_id,channel_id,webhook_id,credential,events) VALUES
                ('10','999','100','1',X'01','{}'),('11','999','101','2',X'02','{}'),
                ('11','888','103','3',X'03','{}')""")
            for d in await conn.fetchall("SELECT * FROM discord_destinations"):
                token = encrypt(d["broadcaster_id"], d["webhook_id"], "mock", d["guild_id"], d["channel_id"])
                await conn.execute("UPDATE discord_destinations SET credential=? WHERE id=?", (token, d["id"]))
            await conn.execute("INSERT INTO discord_interaction_destinations VALUES (1),(2)")
            await conn.execute("""INSERT INTO discord_viewer_links (user_id,discord_id,username)
                                  VALUES ('42','101','same'),('43','102','same')""")
            await conn.execute("""INSERT INTO chatter_identities (user_id,login,display_name)
                                  VALUES ('42','a','Alice'),('43','b','Bob')""")
            await conn.execute("""INSERT INTO chatter_channel_observations (user_id,broadcaster_id)
                                  VALUES ('42','10'),('43','10'),('42','11')""")
            await conn.execute("""INSERT INTO viewers (user_id,broadcaster_id,username,points)
                                  VALUES ('42','10','same',1234),('43','10','same',777),('42','11','same',98)""")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
            yield SimpleNamespace(db=db, client=client, now=now, key=key, path=path, channels=channels)


async def test_disabled_missing_configuration_and_tamper_fail_closed(site, monkeypatch):
    request = signed(site, event())
    with monkeypatch.context() as cfg:
        cfg.setattr(settings, "DISCORD_INTERACTIONS_ENABLED", False)
        assert (await site.client.get("/channel/api/discord-commands")).status_code == 404
        assert (await site.client.post("/channel/api/discord-commands", json={})).status_code == 404
        assert (await site.client.post(PATH, **request)).status_code == 404
        cfg.setattr(settings, "DISCORD_INTERACTIONS_ENABLED", True)
        cfg.setattr(settings, "DISCORD_PUBLIC_KEY", "bad-key")
        assert (await site.client.post(PATH, **request)).status_code == 404
    assert (await site.client.post(PATH, json=event())).status_code == 401
    request["content"] += b" "
    assert (await site.client.post(PATH, **request)).status_code == 401
    for offset in (-301, 31):
        assert (await site.client.post(PATH, **signed(site, event(), offset))).status_code == 401
    for payload, status in [(event(application_id="999"), 401), (event(id="../"), 400),
                            (event(type=True), 400), (b"{", 400), (b"a" * 65537, 413)]:
        assert (await site.client.post(PATH, **signed(site, payload))).status_code == status
    async with site.db.acquire() as conn:
        assert not await conn.fetchone("SELECT 1 FROM discord_interaction_receipts")
    ping = {"type": 1, "application_id": APP, "id": "1"}
    assert (await site.client.post(PATH, **signed(site, ping, -300))).json() == {"type": 1}
    assert (await site.client.post(PATH, **signed(site, ping))).status_code == 409


async def test_guild_member_dm_channel_scope_and_immediate_unlink(site):
    assert reply(await site.client.post(PATH, **signed(site, event()))) == "`rat · 1,234 Cheese`"
    guild = event(2, guild_id="999", member={"user": {"id": "102"}}, authorizing_integration_owners={"1": "101"})

    assert reply(await site.client.post(PATH, **signed(site, guild))) == "`rat · 777 Cheese`"
    other = dict(COMMAND, options=[dict(CHANNEL, value="OTHER")])
    assert reply(await site.client.post(PATH, **signed(site, event(3, data=other)))) == "`other · 98 Points`"
    guild.update(id="4", data=other)
    assert "No matching" in reply(await site.client.post(PATH, **signed(site, guild)))
    site.channels.pop("11")
    assert "No matching" in reply(await site.client.post(PATH, **signed(site, event(5, data=other))))
    async with site.db.acquire() as conn:
        rows = await conn.fetchall("SELECT points FROM viewers ORDER BY points")
        assert [r["points"] for r in rows] == [98, 777, 1234]
        await conn.execute("DELETE FROM discord_viewer_links WHERE discord_id='101'")
    assert "confirm your Discord link" in reply(await site.client.post(PATH, **signed(site, event(6))))


@pytest.mark.parametrize("command", ["points", "profile"])
async def test_disconnect_during_guild_lookup_rejects_stale_community(site, monkeypatch, command):
    fetch = asqlite.Connection.fetchall

    async def disconnect(conn, sql, *args):
        rows = await fetch(conn, sql, *args)
        if "FROM discord_interaction_destinations" in sql:
            site.channels.pop("10")
        return rows

    monkeypatch.setattr(asqlite.Connection, "fetchall", disconnect)
    payload = event(data=dict(COMMAND, name=command))
    result = reply(await site.client.post(PATH, **signed(site, payload)))
    assert "10" not in site.channels
    assert "No matching community" in result


async def test_no_target_lookup_or_unscoped_balance_disclosure(site):
    attempts = [event(data=dict(COMMAND, options=o)) for o in [
        None, [CHANNEL, CHANNEL], [dict(CHANNEL, type=6)], [dict(CHANNEL, name="user", value="102")],
        [dict(CHANNEL, value="../rat")], [dict(CHANNEL, value="@everyone")], [dict(CHANNEL, value=["rat"])],
    ]]
    attempts.extend([event(data=dict(COMMAND, name="transfer")), event(data=dict(COMMAND, target_id="102")),
                     event(user={"id": "102"}), event(guild_id=None), event(user={"bot": True, "id": "101"})])
    for index, attempt in enumerate(attempts, 1):
        attempt["id"] = str(index)
        assert "Use /points" in reply(await site.client.post(PATH, **signed(site, attempt)))


async def test_duplicate_delivery_across_workers_restart_and_receipt_cleanup(site, monkeypatch):
    async with site.db.acquire() as conn:
        await conn.execute("INSERT INTO discord_interaction_receipts VALUES ('99',unixepoch()-1)")
    request = signed(site, event(), 30)
    responses = await asyncio.gather(*(site.client.post(PATH, **request) for _ in range(12)))
    assert sorted(r.status_code for r in responses) == [200] + [409] * 11
    async with asqlite.create_pool(site.path) as fresh:
        monkeypatch.setattr(interactions, "get_db", lambda: fresh)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="https://test") as client:
            assert (await client.post(PATH, **request)).status_code == 409
        async with fresh.acquire() as conn:
            rows = await conn.fetchall("SELECT * FROM discord_interaction_receipts")
            assert len(rows) == 1 and rows[0]["interaction_id"] == "1"
            assert rows[0]["expires"] > site.now + 330
            assert set(rows[0].keys()) == {"interaction_id", "expires"}


async def test_custom_currency_is_bounded_and_provider_errors_do_not_leak(site, monkeypatch):
    monkeypatch.setattr(interactions, "get_active_profile", lambda key: SimpleNamespace(
        points=SimpleNamespace(display_name="`\n@everyone" + "🧀" * 2000)))
    text = reply(await site.client.post(PATH, **signed(site, event())))
    assert text.count("`") == 2 and "\n" not in text and len(text) < 120
    monkeypatch.setattr(interactions, "get_bot", lambda: None)
    assert "unavailable" in reply(await site.client.post(PATH, **signed(site, event(2))))
    monkeypatch.setattr(interactions, "get_db", lambda: None)
    assert (await site.client.post(PATH, **signed(site, event(3)))).status_code == 503


async def test_guild_mapping_no_dm_ambiguity_and_revocation(site):
    async def send(index, **kwargs):
        return reply(await site.client.post(PATH, **signed(site, event(index, **kwargs))))
    profile = {"name": "profile", "type": 1}
    assert "channel:" in await send(10, data=profile)
    assert "No matching" in await send(11, guild_id="888", data=profile)
    dm = event(12, user={"id": "101"})
    del dm["member"], dm["guild_id"]
    assert "connected server" in reply(await site.client.post(PATH, **signed(site, dm)))
    async with site.db.acquire() as conn:
        await conn.execute("UPDATE discord_destinations SET revoking=1 WHERE id=2")
    assert await send(13, data=profile) == "`Twitch: a · rat · 1,234 Cheese`"
    assert "No matching" in await send(14, data=dict(COMMAND, options=[dict(CHANNEL, value="other")]))
    assert "No matching" in await send(15, guild_id="888")


async def test_owner_explicit_opt_in_only(site, monkeypatch):
    from fastapi import FastAPI, Request
    from web.channel.routers import discord

    api = FastAPI()
    api.include_router(interactions.router)
    identity = {"channel_user_id": "11", "csrf_token": "test"}
    bot = SimpleNamespace(services=SimpleNamespace(
        db=site.db, broadcasters=SimpleNamespace(get_broadcasters=lambda: site.channels, get_broadcaster=site.channels.get)))
    monkeypatch.setattr(discord, "get_bot", lambda: bot)

    @api.middleware("http")
    async def session(request: Request, call_next):
        request.scope["session"] = identity
        if request.headers.get("delegate"):
            request.state.channel_access = {"broadcaster_id": "11"}
        return await call_next(request)

    path = "/channel/api/discord-commands"
    body = {"destination_id": 3, "revision": 0, "broadcaster_id": "11", "enabled": True, "csrf_token": "test"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="https://test") as client:
        assert (await client.get(path, headers={"delegate": "yes"})).status_code == 403
        async with site.db.acquire() as conn:
            # Another announcement channel in the same server must not create a second switch.
            await conn.execute("""INSERT INTO discord_destinations
                (broadcaster_id,guild_id,channel_id,webhook_id,credential,events)
                VALUES ('11','888','104','4',?,'{}')""", (encrypt("11", "4", "mock", "888", "104"),))
        snapshot = (await client.get(path)).json()
        assert snapshot["broadcaster_id"] == "11"
        assert [item["destination_id"] for item in snapshot["servers"]] == [2, 3]
        assert "credential" not in str(snapshot)
        assert (await client.post(path, json=body, headers={"delegate": "yes"})).status_code == 403
        assert (await client.post(path, json=dict(body, csrf_token="bad"))).status_code == 403
        assert (await client.post(path, json=dict(body, destination_id=1))).status_code == 404
        assert (await client.post(path, json=dict(body, broadcaster_id="10"))).status_code == 400
        assert (await client.post(path, json=body)).status_code == 200
        data = {"type": 1, "name": "points"}
        assert reply(await site.client.post(PATH, **signed(site, event(21, guild_id="888", data=data)))) == "`other · 98 Points`"
        async with site.db.acquire() as conn:
            saved = await conn.fetchone("SELECT revision,commands_revision,events FROM discord_destinations WHERE id=3")
            assert tuple(saved) == (0, 1, "{}")
        assert (await client.post(path, json=dict(body, destination_id=4))).status_code == 404
        assert (await client.post(path, json=dict(body, enabled=False))).status_code == 409
        assert (await client.post(path, json=dict(body, enabled=False, revision=1))).status_code == 200
        assert (await client.post(path, json=body)).status_code == 409
        assert "No matching" in reply(await site.client.post(PATH, **signed(site, event(22, guild_id="888", data=data))))

        async with site.db.acquire() as conn:
            await conn.execute("UPDATE discord_destinations SET credential=(SELECT credential FROM discord_destinations WHERE id=1) WHERE id=2")
        assert "No matching" in reply(await site.client.post(PATH, **signed(site, event(23, data=dict(
            COMMAND, options=[dict(CHANNEL, value="other")])))))
        item = (await client.get(path)).json()["servers"][0]
        assert item["enabled"] and not item["available"]
        assert (await client.post(path, json=dict(body, destination_id=2, enabled=False))).status_code == 200
        assert (await client.post(path, json=dict(body, destination_id=2, revision=1))).status_code == 409
