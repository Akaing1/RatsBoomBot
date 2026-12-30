"""Signed Discord interactions. No bot token, registration, follow-up calls or account mutations."""
import asyncio
import json
import re
import sqlite3
import time

from cryptography.exceptions import InvalidSignature
from cryptography.fernet import InvalidToken
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from bot.profiles import get_active_profile
from bot.services.stream.discord import ID
from bot.services.stream.discord_settings import hook_url
from config.settings import settings
from storage.transactions import immediate_transaction
from web.channel.routers.discord import owner
from web.state import get_bot, get_db


async def require_enabled():
    if settings.DISCORD_INTERACTIONS_ENABLED is not True:
        raise HTTPException(404, "Not found.")


router = APIRouter(dependencies=[Depends(require_enabled)])
LOGIN = re.compile(r"[a-zA-Z0-9_]{1,25}")
PRIVATE = {"Cache-Control": "no-store"}
MAX_AGE = 300
FUTURE_SKEW = 30


def snowflake(value):
    return isinstance(value, str) and ID.fullmatch(value) and int(value) < 2**64


def configured():
    key = settings.DISCORD_PUBLIC_KEY
    if (settings.DISCORD_INTERACTIONS_ENABLED is not True or not snowflake(settings.DISCORD_CLIENT_ID)
            or not isinstance(key, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", key) or not int(key, 16)):
        return False
    return True


async def verified_request(request):
    if not configured():
        raise HTTPException(404, "Not found.")
    key = settings.DISCORD_PUBLIC_KEY
    timestamps = request.headers.getlist("x-signature-timestamp")
    signatures = request.headers.getlist("x-signature-ed25519")
    if (len(timestamps) != 1 or len(signatures) != 1
            or not re.fullmatch(r"[0-9]{1,11}", timestamps[0])
            or not re.fullmatch(r"[a-fA-F0-9]{128}", signatures[0])):
        raise HTTPException(401, "Invalid Discord signature.")
    timestamp = timestamps[0]
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            raise HTTPException(413, "Interaction too large.")
        body.extend(chunk)
    if not -FUTURE_SKEW <= int(time.time()) - int(timestamp) <= MAX_AGE:
        raise HTTPException(401, "Expired Discord signature.")
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(
            bytes.fromhex(signatures[0]), timestamp.encode("ascii") + body)
    except (InvalidSignature, ValueError):
        raise HTTPException(401, "Invalid Discord signature.") from None
    try:
        event = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid Discord interaction.") from None
    if not isinstance(event, dict) or event.get("application_id") != settings.DISCORD_CLIENT_ID:
        raise HTTPException(401, "Invalid Discord application.")
    if not snowflake(event.get("id")) or type(event.get("type")) is not int or event["type"] not in (1, 2):
        raise HTTPException(400, "Unsupported Discord interaction.")
    return event


def caller(event):
    # Only the invoking member (guild) or user (DM) can see their own balances.
    if "member" in event or "guild_id" in event:
        member = event.get("member")
        if "user" in event or not isinstance(member, dict):
            return None
        user = member.get("user")
    else:
        user = event.get("user")
    if isinstance(user, dict) and not user.get("bot") and snowflake(user.get("id")):
        return user["id"]
    return None


def private_reply(text):
    return JSONResponse({"type": 4, "data": {"content": text, "flags": 64, "allowed_mentions": {"parse": []}}},
                        headers=PRIVATE)


def bound(row):
    # Verify the same owner, application, guild and channel as the webhook grant.
    try:
        hook_url(row)
    except (InvalidToken, TypeError, ValueError):
        return False
    return True


async def servers(conn, broadcaster):
    rows = await conn.fetchall(
        """SELECT d.*, m.destination_id AS mapped FROM discord_destinations d
           LEFT JOIN discord_interaction_destinations m ON m.destination_id=d.id
           WHERE d.broadcaster_id=? AND d.revoking=0 ORDER BY d.id""", (broadcaster,),
    )
    # Show a single server control even when several announcement channels exist.
    result = {}
    for row in rows:
        guild = row["guild_id"]
        if not snowflake(guild) or (guild in result and not row["mapped"]):
            continue
        result[guild] = dict(guild_id=guild, channel_id=row["channel_id"], destination_id=row["id"],
                             revision=row["commands_revision"], enabled=bool(row["mapped"]),
                             available=configured() and bound(row))
    return result


@router.get("/channel/api/discord-commands")
async def command_status(request: Request):
    broadcaster, db = owner(request)
    async with db.acquire() as conn:
        entries = await servers(conn, broadcaster)
    return JSONResponse({"broadcaster_id": broadcaster, "servers": list(entries.values())}, headers=PRIVATE)


@router.post("/channel/api/discord-commands")
async def configure_commands(request: Request, body: dict):
    broadcaster, db = owner(request, body)
    destination = body.get("destination_id")
    enabled = body.get("enabled")
    revision = body.get("revision")
    if (body.get("broadcaster_id") != broadcaster or type(destination) is not int
            or not 0 < destination < 2**63 or type(enabled) is not bool or type(revision) is not int
            or not 0 <= revision < 2**63 - 1):
        raise HTTPException(400, "Check your channel and Discord destination.")
    async with db.acquire() as conn, immediate_transaction(conn):
        entries = await servers(conn, broadcaster)
        item = next((r for r in entries.values() if r["destination_id"] == destination), None)
        if not item:
            raise HTTPException(404, "Destination not found.")
        if item["revision"] != revision or item["enabled"] == enabled:
            raise HTTPException(409, "Settings changed. Reload this page to check the server.")
        if enabled and not item["available"]:
            raise HTTPException(409, "Discord commands are unavailable.")
        await conn.execute("UPDATE discord_destinations SET commands_revision=commands_revision+1 WHERE id=?", (destination,))
        if enabled:
            await conn.execute("INSERT INTO discord_interaction_destinations VALUES (?)", (destination,))
        else:
            await conn.execute(
                """DELETE FROM discord_interaction_destinations WHERE destination_id IN
                   (SELECT id FROM discord_destinations WHERE broadcaster_id=? AND guild_id=?)""",
                (broadcaster, item["guild_id"]),
            )
    return JSONResponse({"enabled": enabled, "destination_id": destination, "revision": revision + 1}, headers=PRIVATE)


async def loyalty(conn, event):
    discord_id = caller(event)
    data = event.get("data")
    usage = "Use /points or /profile in a connected server. For multiple communities, add channel:<Twitch login>."
    if (not discord_id or not snowflake(event.get("guild_id")) or not isinstance(data, dict)
            or data.get("name") not in ("points", "profile")
            or type(data.get("type")) is not int or data["type"] != 1 or "target_id" in data):
        return private_reply(usage)
    options = data.get("options", [])
    if not isinstance(options, list) or len(options) > 1:
        return private_reply(usage)
    login = None
    if options:
        option = options[0]
        if (not isinstance(option, dict) or option.get("name") != "channel" or option.get("type") != 3
                or not isinstance(option.get("value"), str) or not LOGIN.fullmatch(option["value"])):
            return private_reply(usage)
        login = option["value"].lower()
    # One snapshot of guild opt-in, current Twitch binding, and scoped balances.
    rows = await conn.fetchall(
        """SELECT d.broadcaster_id,d.channel_id,d.webhook_id,d.credential,d.guild_id, l.user_id, o.user_id AS observed, i.login,
                           COALESCE(v.points,0) AS points
           FROM discord_interaction_destinations m JOIN discord_destinations d ON d.id=m.destination_id
           LEFT JOIN discord_viewer_links l ON l.discord_id=?
           LEFT JOIN chatter_identities i ON i.user_id=l.user_id
           LEFT JOIN chatter_channel_observations o ON o.user_id=l.user_id AND o.broadcaster_id=d.broadcaster_id
           LEFT JOIN viewers v ON v.user_id=l.user_id AND v.broadcaster_id=d.broadcaster_id
           WHERE d.guild_id=? AND d.revoking=0""", (discord_id, event["guild_id"]),
    )
    # A community can disconnect while the guild lookup is in flight.
    bot = get_bot()
    if bot is None or bot.services is None:
        return private_reply("Channel balances are temporarily unavailable.")
    matches = []
    for row in rows:
        if not bound(row):
            continue
        channel = bot.services.broadcasters.get_broadcaster(row["broadcaster_id"])
        name = (channel.login or "").lower() if channel else ""
        if LOGIN.fullmatch(name) and (login is None or name == login):
            matches.append((row, name))
    if not matches:
        return private_reply("No matching community here. Try a server with Discord commands enabled.")
    if len(matches) != 1:
        return private_reply(usage)
    row, name = matches[0]
    if not row["user_id"]:
        return private_reply("Open My account on RatsBoomBot and confirm your Discord link first.")
    if not row["observed"]:
        return private_reply("No matching channel activity for your account.")
    profile = get_active_profile(row["broadcaster_id"])
    currency = (profile.points.display_name if profile else None) or "Points"
    currency = "".join(c for c in currency if c.isprintable() and c != "`")[:80] or "Points"
    prefix = ""
    if data["name"] == "profile":
        if not LOGIN.fullmatch(row["login"] or ""):
            return private_reply("Your Twitch profile is unavailable.")
        prefix = f"Twitch: {row['login']} · "
    return private_reply(f"`{prefix}{name} · {row['points']:,} {currency}`")


@router.post("/discord/interactions")
async def interactions(request: Request):
    try:
        # Discord requires the initial response within three seconds.
        async with asyncio.timeout(2):
            event = await verified_request(request)
            db = get_db()
            if db is None:
                raise HTTPException(503, "Interactions unavailable.")
            async with db.acquire() as conn:
                await conn.execute("DELETE FROM discord_interaction_receipts WHERE expires<=unixepoch()")
                # A single insert arbitrates retries across workers and restarts.
                # Retain even future-dated claims through the inclusive validity window.
                receipt = await conn.fetchone(
                    """INSERT INTO discord_interaction_receipts (interaction_id,expires)
                       VALUES (?,unixepoch()+?) ON CONFLICT DO NOTHING RETURNING interaction_id""",
                    (event["id"], MAX_AGE + FUTURE_SKEW + 1),
                )
                if not receipt:
                    raise HTTPException(409, "Duplicate Discord interaction.")
                if event["type"] == 1:
                    return JSONResponse({"type": 1}, headers=PRIVATE)
                return await loyalty(conn, event)
    except (TimeoutError, sqlite3.Error):
        raise HTTPException(503, "Interactions unavailable.") from None
