"""Signed Discord interactions. No bot token, registration, follow-up calls or account mutations."""
import asyncio
import json
import re
import sqlite3
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from bot.profiles import get_active_profile
from bot.services.stream.discord import ID
from config.settings import settings
from web.state import get_bot, get_db

router = APIRouter()
LOGIN = re.compile(r"[a-zA-Z0-9_]{1,25}")
PRIVATE = {"Cache-Control": "no-store"}
MAX_AGE = 300
FUTURE_SKEW = 30


def snowflake(value):
    return isinstance(value, str) and ID.fullmatch(value) and int(value) < 2**64


async def verified_request(request):
    key = settings.DISCORD_PUBLIC_KEY
    if (settings.DISCORD_INTERACTIONS_ENABLED is not True or not snowflake(settings.DISCORD_CLIENT_ID)
            or not isinstance(key, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", key) or not int(key, 16)):
        raise HTTPException(404, "Not found.")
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


async def loyalty(conn, event):
    discord_id = caller(event)
    data = event.get("data")
    usage = "Use /loyalty channel:<Twitch login> to view your balance in that channel."
    if (not discord_id or not isinstance(data, dict) or data.get("name") != "loyalty"
            or type(data.get("type")) is not int or data["type"] != 1 or "target_id" in data):
        return private_reply(usage)
    options = data.get("options")
    if not isinstance(options, list) or len(options) != 1 or not isinstance(options[0], dict):
        return private_reply(usage)
    option = options[0]
    login = option.get("value")
    if (option.get("name") != "channel" or option.get("type") != 3
            or not isinstance(login, str) or not LOGIN.fullmatch(login)):
        return private_reply(usage)
    bot = get_bot()
    if bot is None or bot.services is None:
        return private_reply("Channel balances are temporarily unavailable.")
    connected = bot.services.broadcasters.get_broadcasters()
    matches = [key for key, channel in connected.items() if (channel.login or "").lower() == login.lower()]
    channel_id = matches[0] if len(matches) == 1 else None
    # Join against the current link in the same read. Never resolve viewers by
    # mutable names, interaction options, message authors or installation owner.
    row = await conn.fetchone(
        """SELECT o.broadcaster_id, COALESCE(v.points,0) AS points FROM discord_viewer_links l
           LEFT JOIN chatter_channel_observations o ON o.user_id=l.user_id AND o.broadcaster_id=?
           LEFT JOIN viewers v ON v.user_id=l.user_id AND v.broadcaster_id=o.broadcaster_id
           WHERE l.discord_id=?""", (channel_id, discord_id),
    )
    if not row:
        return private_reply("Open My account on RatsBoomBot and confirm your Discord link first.")
    if row["broadcaster_id"] is None:
        return private_reply("No matching channel activity for your account.")
    profile = get_active_profile(channel_id)
    currency = (profile.points.display_name if profile else None) or "Points"
    # Keep custom currency inside an inline-code span, even for unusual names.
    currency = "".join(c for c in currency if c.isprintable() and c != "`")[:80] or "Points"
    return private_reply(f"`{login.lower()} · {row['points']:,} {currency}`")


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
