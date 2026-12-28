"""Owner-only Discord webhook authorization. Never return or log provider payloads."""
import hashlib
import json
import re
import secrets
from urllib.parse import urlencode, urlsplit

import aiohttp
from cryptography.fernet import Fernet
from fastapi import APIRouter, HTTPException, Path, Request, Response
from fastapi.responses import RedirectResponse

from bot.services.stream.discord import ID
from bot.services.stream.discord_settings import DEFAULTS, encrypt, hook_url, read_events, render, validate_events
from config.settings import settings
from web.admin.auth import validate_csrf_token
from web.channel.api_context import ChannelAPIContext, resolve_channel_api_context
from web.state import get_bot

router = APIRouter()
BASE = "/channel/api/discord"
TIMEOUT = aiohttp.ClientTimeout(total=10)


def configured():
    try:
        Fernet(settings.DISCORD_WEBHOOK_KEY)
        uri = urlsplit(settings.DISCORD_REDIRECT_URI)
        return bool(ID.fullmatch(settings.DISCORD_CLIENT_ID) and settings.DISCORD_CLIENT_SECRET
                    and uri.scheme == "https" and uri.hostname and uri.path == "/oauth/discord/connect"
                    and not uri.query and not uri.fragment)
    except (TypeError, ValueError):
        return False


def owner(request, body=None):
    if getattr(request.state, "channel_access", None):
        raise HTTPException(403, "Only the broadcaster can manage Discord.")
    context = resolve_channel_api_context(request, get_bot)
    if not isinstance(context, ChannelAPIContext):
        raise HTTPException(context.status_code, "Sign in to your connected channel.")
    if body is not None:
        csrf = body.get("csrf_token")
        if not isinstance(csrf, str) or not csrf.isascii():
            raise HTTPException(403, "CSRF token required.")
        validate_csrf_token(request, csrf)
    return str(context.broadcaster_id), context.services.db


@router.get(BASE)
async def destinations(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    channel, db = owner(request)
    async with db.acquire() as conn:
        rows = await conn.fetchall(
            "SELECT id,guild_id,channel_id,revoking,events,revision FROM discord_destinations WHERE broadcaster_id=? ORDER BY id",
            (channel,),
        )
    return {"configured": configured(), "destinations": [
        {**dict(row), "revoking": bool(row["revoking"]), "events": read_events(row["events"])} for row in rows
    ]}


@router.post(BASE + "/preview")
async def preview(request: Request, body: dict):
    owner(request, body)
    try:
        return {"content": render(body.get("event"), body.get("template"))}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post(BASE + "/{destination}/save")
async def save(request: Request, body: dict, destination: int = Path(ge=1, le=2**63 - 1)):
    channel, db = owner(request, body)
    revision = body.get("revision")
    if type(revision) is not int or not 0 <= revision < 2**63 - 1:
        raise HTTPException(422, "Reload Discord settings to get the current revision.")
    events = body.get("events")
    try:
        validate_events(events)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    async with db.acquire() as conn:
        row = await conn.fetchone(
            """UPDATE discord_destinations SET events=?,revision=revision+1
               WHERE broadcaster_id=? AND id=? AND revoking=0 AND revision=? RETURNING revision""",
            (json.dumps(events), channel, destination, revision),
        )
        if not row:
            active = await conn.fetchone(
                "SELECT 1 FROM discord_destinations WHERE broadcaster_id=? AND id=? AND revoking=0",
                (channel, destination),
            )
            if not active:
                raise HTTPException(404, "Active destination not found.")
            raise HTTPException(409, "Settings changed elsewhere. Reload this channel before editing again.")
    return {"ok": True, "revision": row["revision"]}


def digest(state):
    return hashlib.sha256(state.encode()).hexdigest()


@router.post(BASE + "/connect")
async def connect(request: Request, body: dict):
    channel, db = owner(request, body)
    if not configured():
        raise HTTPException(503, "Discord authorization is not configured.")
    state = secrets.token_urlsafe(32)
    async with db.acquire() as conn:
        await conn.execute("DELETE FROM discord_oauth_states WHERE expires<=unixepoch()")
        await conn.execute("INSERT INTO discord_oauth_states VALUES (?,?,unixepoch()+600)", (digest(state), channel))
    request.session["discord_state"] = digest(state)
    params = urlencode(dict(client_id=settings.DISCORD_CLIENT_ID, response_type="code",
                            redirect_uri=settings.DISCORD_REDIRECT_URI, scope="webhook.incoming", state=state))
    return {"url": f"https://discord.com/oauth2/authorize?{params}"}


def result(status):
    return RedirectResponse(f"/channel/settings?section=discord&discord_result={status}", 303,
                            headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


async def remove(url):
    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        async with session.delete(url, allow_redirects=False) as response:
            return response.status == 204 or (response.status == 404 and (await response.json()).get("code") == 10015)


def manual(webhook_id):
    patch = settings.DISCORD_PATCH_NOTES_WEBHOOK_URL or ""
    # A malformed sibling entry can disable the manual sender. It does not
    # make an otherwise protected webhook safe to delete.
    routes = settings.DISCORD_STREAM_ROUTES or "[]"
    needle = f"/webhooks/{webhook_id}/"
    try:
        routes = json.dumps(json.loads(routes))
    except (ValueError, RecursionError):
        routes = routes.replace(r"\/", "/")
    return needle in patch or needle in routes


async def cleanup_new_hook(db, webhook_id, url):
    # A failed INSERT may have committed. Require a fresh successful lookup
    # across all accounts, including pending revocations, before any deletion.
    if manual(webhook_id):
        return False
    async with db.acquire() as conn:
        existing = await conn.fetchone("SELECT 1 FROM discord_destinations WHERE webhook_id=?", (webhook_id,))
    return bool(existing) or await remove(url)


async def authorize(db, channel, code):
    params = dict(client_id=settings.DISCORD_CLIENT_ID, client_secret=settings.DISCORD_CLIENT_SECRET,
                  grant_type="authorization_code", code=code, redirect_uri=settings.DISCORD_REDIRECT_URI)
    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        async with session.post("https://discord.com/api/v10/oauth2/token", data=params,
                                allow_redirects=False) as response:
            if response.status != 200:
                return "error"
            grant = await response.json()
        hook = grant["webhook"]
        if (grant["scope"] != "webhook.incoming" or hook["application_id"] != settings.DISCORD_CLIENT_ID
                or hook["type"] != 1 or not all(ID.fullmatch(hook[k]) for k in ("id", "guild_id", "channel_id"))
                or not re.fullmatch(r"[a-zA-Z0-9_-]+", hook["token"]) or manual(hook["id"])):
            return "error"
        # The incoming webhook token is sufficient. Never persist OAuth access/refresh grants.
        url = f"https://discord.com/api/v10/webhooks/{hook['id']}/{hook['token']}"
        cleanup = True
        try:
            async with session.get(url, allow_redirects=False) as response:
                if response.status != 200:
                    # Respect rate limits, redirects and explicit access failures.
                    cleanup = response.status >= 500
                    return "error"
                verified = await response.json()
            if any(verified.get(k) != hook[k] for k in ("application_id", "id", "type")):
                # Conflicting identity evidence makes deletion unsafe.
                cleanup = False
                return "error"
            if any(verified.get(k) != hook[k] for k in ("guild_id", "channel_id")):
                return "error"
            events = {key: {"enabled": False, "template": value} for key, value in DEFAULTS.items()}
            async with db.acquire() as conn:
                row = await conn.fetchone(
                    """INSERT INTO discord_destinations
                       (broadcaster_id,guild_id,channel_id,webhook_id,credential,events)
                       VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING id""",
                    (channel, hook["guild_id"], hook["channel_id"], hook["id"],
                     encrypt(channel, hook["id"], hook["token"], hook["guild_id"], hook["channel_id"]), json.dumps(events)),
                )
                if row:
                    cleanup = False
                    return "connected"
        finally:
            if cleanup and not await cleanup_new_hook(db, hook["id"], url):
                raise RuntimeError("Discord webhook cleanup unconfirmed.")
        return "duplicate"


@router.get("/oauth/discord/connect")
async def callback(request: Request, state: str = "", code: str = "", error: str = ""):
    # Uvicorn constructs its access log from this scope when sending the response.
    request.scope["query_string"] = b""
    channel, db = owner(request)
    if not configured() or not state or not secrets.compare_digest(request.session.get("discord_state", ""), digest(state)):
        return result("error")
    request.session.pop("discord_state", None)
    async with db.acquire() as conn:
        consumed = await conn.fetchone(
            """DELETE FROM discord_oauth_states WHERE digest=? AND broadcaster_id=?
               AND expires>unixepoch() RETURNING digest""", (digest(state), channel),
        )
    if not consumed or error or not code:
        return result("error")
    try:
        return result(await authorize(db, channel, code))
    except Exception:
        return result("error")


@router.post(BASE + "/{destination}/disconnect")
async def disconnect(request: Request, body: dict, destination: int = Path(ge=1, le=2**63 - 1)):
    channel, db = owner(request, body)
    async with db.acquire() as conn:
        row = await conn.fetchone(
            """UPDATE discord_destinations SET revoking=1 WHERE broadcaster_id=? AND id=? RETURNING *""",
            (channel, destination),
        )
    if not row:
        raise HTTPException(404, "Destination not found.")
    try:
        removed = not manual(row["webhook_id"]) and await remove(hook_url(row))
    except Exception:
        removed = False
    if not removed:
        raise HTTPException(502, "Delivery disabled. Discord deletion unconfirmed. Retry disconnect.")
    async with db.acquire() as conn:
        await conn.execute("DELETE FROM discord_destinations WHERE broadcaster_id=? AND id=?", (channel, destination))
    return {"ok": True}
