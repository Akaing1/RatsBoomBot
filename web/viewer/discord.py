"""Link a Discord identity to the current Twitch viewer without retaining OAuth grants."""
import hashlib
import secrets
from contextlib import asynccontextmanager, nullcontext
from urllib.parse import urlencode, urlsplit

import aiohttp
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from bot.profiles import get_active_profile
from bot.services.stream.discord import ID
from config.settings import settings
from storage.transactions import immediate_transaction
from storage.viewer_sessions import viewer_session_hash
from web.admin.auth import validate_csrf_token
from web.state import get_bot, get_db
from web.viewer.auth import (
    VIEWER_SERVER_TOKEN_KEY, VIEWER_USER_DISPLAY_NAME_KEY, VIEWER_USER_LOGIN_KEY,
    discord_viewer_binding, viewer_user_id,
)


async def require_enabled():
    if settings.DISCORD_VIEWER_LINKING_ENABLED is not True:
        raise HTTPException(404, "Not found.")


router = APIRouter(dependencies=[Depends(require_enabled)])
BASE = "/me/api/discord"
CALLBACK = "/oauth/discord/viewer"
PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def configured():
    if settings.DISCORD_VIEWER_LINKING_ENABLED is not True:
        return False
    try:
        uri = urlsplit(settings.DISCORD_VIEWER_REDIRECT_URI)
        return bool(ID.fullmatch(settings.DISCORD_CLIENT_ID) and settings.DISCORD_CLIENT_SECRET
                    and uri.scheme == "https" and uri.hostname and not uri.username
                    and settings.DISCORD_VIEWER_REDIRECT_URI == settings.PUBLIC_BASE_URL.rstrip("/") + CALLBACK
                    and uri.path == CALLBACK and not uri.query and not uri.fragment)
    except (ValueError, TypeError):
        return False


@asynccontextmanager
async def viewer(request, *, body=None, callback=False):
    user = viewer_user_id(request)
    token = request.session.get(VIEWER_SERVER_TOKEN_KEY)
    if not user or not token:
        raise HTTPException(401, "Sign in with Twitch to continue.")
    if not callback:
        binding = request.headers.get("X-Viewer-Binding", "")
        if not binding.isascii() or not secrets.compare_digest(binding, discord_viewer_binding(request)):
            raise HTTPException(409, "Your viewer session changed. Reload your account.")
    if body is not None:
        csrf = body.get("csrf_token")
        if not isinstance(csrf, str) or not csrf.isascii():
            raise HTTPException(403, "CSRF token required.")
        validate_csrf_token(request, csrf)
    db = get_db()
    if db is None:
        raise HTTPException(503, "Viewer accounts are temporarily unavailable.")
    session = viewer_session_hash(token)
    write = callback or body is not None
    async with db.acquire() as conn, immediate_transaction(conn) if write else nullcontext():
        # Check inside the same write transaction, including after provider I/O.
        await require_active_session(conn, session, user)
        yield conn, user, session
        if not write:
            # Reads do not hold a writer lock. Logout can commit during awaited queries.
            await require_active_session(conn, session, user)


async def require_active_session(conn, session, user):
    active = await conn.fetchone(
        "SELECT 1 FROM viewer_sessions WHERE token_hash=? AND user_id=? AND expires_at>unixepoch()",
        (session, user),
    )
    if not active:
        raise HTTPException(401, "Sign in with Twitch again to continue.")


@router.get(BASE)
async def status(request: Request):
    async with viewer(request) as (conn, user, session):
        linked = await conn.fetchone(
            "SELECT discord_id AS id,username,generation FROM discord_viewer_links WHERE user_id=?", (user,),
        )
        pending = await conn.fetchone(
            """SELECT discord_id AS id,username,confirmation FROM discord_viewer_attempts
               WHERE user_id=? AND session_hash=? AND discord_id IS NOT NULL AND expires>unixepoch()""",
            (user, session),
        )
    return JSONResponse({"configured": configured(), "binding": discord_viewer_binding(request),
                         "twitch_login": request.session[VIEWER_USER_LOGIN_KEY],
                         "linked": dict(linked) if linked else None,
                         "pending": dict(pending) if pending else None}, headers=PRIVATE)


@router.post(BASE + "/connect")
async def connect(request: Request, body: dict):
    async with viewer(request, body=body) as (conn, user, session):
        if not configured():
            raise HTTPException(503, "Discord linking is not configured.")
        if await conn.fetchone("SELECT 1 FROM discord_viewer_links WHERE user_id=?", (user,)):
            raise HTTPException(409, "Unlink your current Discord account first.")
        state = secrets.token_urlsafe(32)
        await conn.execute("DELETE FROM discord_viewer_attempts WHERE expires<=unixepoch() OR user_id=?", (user,))
        await conn.execute(
            """INSERT INTO discord_viewer_attempts (user_id,session_hash,state_hash,expires)
               VALUES (?,?,?,unixepoch()+600)""", (user, session, hashlib.sha256(state.encode()).hexdigest()),
        )
    params = urlencode(dict(client_id=settings.DISCORD_CLIENT_ID, response_type="code", scope="identify",
                            redirect_uri=settings.DISCORD_VIEWER_REDIRECT_URI, state=state, prompt="consent"))
    return JSONResponse({"url": f"https://discord.com/oauth2/authorize?{params}"}, headers=PRIVATE)


async def identify(code):
    params = dict(client_id=settings.DISCORD_CLIENT_ID, client_secret=settings.DISCORD_CLIENT_SECRET,
                  grant_type="authorization_code", code=code, redirect_uri=settings.DISCORD_VIEWER_REDIRECT_URI)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.post("https://discord.com/api/v10/oauth2/token", data=params,
                                allow_redirects=False) as response:
            if response.status != 200:
                return None
            grant = await response.json()
        token = grant["access_token"]
        if (grant["scope"] != "identify" or grant["token_type"].lower() != "bearer"
                or not isinstance(token, str) or not token or not token.isprintable()):
            return None
        async with session.get("https://discord.com/api/v10/users/@me", allow_redirects=False,
                               headers={"Authorization": f"Bearer {token}"}) as response:
            if response.status != 200:
                return None
            identity = await response.json()
        username = identity["username"]
        if (identity.get("bot") or not ID.fullmatch(identity["id"]) or not isinstance(username, str)
                or not username.strip() or len(username) > 32 or not username.isprintable()):
            return None
        return identity["id"], username


def result(status):
    return RedirectResponse(f"/me?discord_result={status}", 303, headers=PRIVATE)


@router.get(CALLBACK)
async def callback(request: Request, state: str = "", code: str = "", error: str = ""):
    request.scope["query_string"] = b""
    if not state:
        return result("error")
    # Claim once before external I/O. A new attempt, logout or expiry while waiting
    # must invalidate this response even if the provider ultimately approves it.
    confirmation = secrets.token_urlsafe(32)
    async with viewer(request, callback=True) as (conn, user, session):
        claimed = await conn.fetchone(
            """UPDATE discord_viewer_attempts SET state_hash=NULL,confirmation=?
               WHERE user_id=? AND session_hash=? AND state_hash=? AND expires>unixepoch() RETURNING user_id""",
            (confirmation, user, session, hashlib.sha256(state.encode()).hexdigest()),
        )
    if not claimed or not configured():
        return result("error")
    if error or not code:
        return result("cancelled" if error == "access_denied" else "error")
    try:
        identity = await identify(code)
    except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, KeyError, AttributeError):
        return result("error")
    if not identity:
        return result("error")
    async with viewer(request, callback=True) as (conn, user, session):
        pending = await conn.fetchone(
            """UPDATE discord_viewer_attempts SET discord_id=?,username=?
               WHERE user_id=? AND session_hash=? AND confirmation=? AND expires>unixepoch()
                 AND NOT EXISTS (SELECT 1 FROM discord_viewer_links WHERE discord_id=?)
               RETURNING user_id""", (*identity, user, session, confirmation, identity[0]),
        )
    return result("confirm" if pending else "error")


async def finish(request, body, *, confirm):
    confirmation = body.get("confirmation")
    if not isinstance(confirmation, str) or not confirmation or not confirmation.isascii():
        raise HTTPException(400, "Missing Discord confirmation.")
    async with viewer(request, body=body) as (conn, user, session):
        pending = await conn.fetchone(
            """DELETE FROM discord_viewer_attempts WHERE user_id=? AND session_hash=? AND confirmation=?
               AND discord_id IS NOT NULL AND expires>unixepoch() RETURNING discord_id,username""",
            (user, session, confirmation),
        )
        if not pending:
            raise HTTPException(409, "Discord confirmation expired or changed. Start again.")
        if confirm:
            if not configured():
                raise HTTPException(503, "Discord linking is not configured.")
            linked = await conn.fetchone(
                """INSERT INTO discord_viewer_links (user_id,discord_id,username)
                   VALUES (?,?,?) ON CONFLICT DO NOTHING RETURNING user_id""",
                (user, pending["discord_id"], pending["username"]),
            )
            if not linked:
                raise HTTPException(409, "That account is already linked.")
            await conn.execute("DELETE FROM discord_viewer_attempts WHERE discord_id=?", (pending["discord_id"],))
    return JSONResponse({"ok": True}, headers=PRIVATE)


@router.post(BASE + "/confirm")
async def confirm(request: Request, body: dict):
    return await finish(request, body, confirm=True)


@router.post(BASE + "/cancel")
async def cancel(request: Request, body: dict):
    return await finish(request, body, confirm=False)


@router.post(BASE + "/unlink")
async def unlink(request: Request, body: dict):
    async with viewer(request, body=body) as (conn, user, _):
        discord_id = body.get("id")
        if not isinstance(discord_id, str) or not ID.fullmatch(discord_id):
            raise HTTPException(400, "Missing Discord account.")
        generation = body.get("generation")
        if not isinstance(generation, str) or len(generation) != 32 or not generation.isascii():
            raise HTTPException(409, "Discord link changed. Refresh your account.")
        removed = await conn.fetchone(
            "DELETE FROM discord_viewer_links WHERE user_id=? AND discord_id=? AND generation=? RETURNING user_id",
            (user, discord_id, generation),
        )
        if not removed:
            raise HTTPException(409, "Discord link changed. Refresh your account.")
    return JSONResponse({"ok": True}, headers=PRIVATE)


@router.get(BASE + "/profile")
async def profile(request: Request):
    # Resolve by exact Twitch ID, never a caller-supplied Discord ID, login or channel.
    # Read balances directly so viewing a profile cannot enroll or reward a viewer.
    async with viewer(request) as (conn, user, _):
        rows = await conn.fetchall(
            """SELECT l.discord_id, o.broadcaster_id, COALESCE(v.points,0) AS points FROM discord_viewer_links l
               LEFT JOIN chatter_channel_observations o ON o.user_id=l.user_id
               LEFT JOIN viewers v ON v.user_id=l.user_id AND v.broadcaster_id=o.broadcaster_id
               WHERE l.user_id=? ORDER BY o.last_seen_at DESC, o.broadcaster_id""", (user,),
        )
    if not rows:
        raise HTTPException(403, "Confirm a Discord link first.")
    bot = get_bot()
    if bot is None or bot.services is None:
        raise HTTPException(503, "Viewer profiles are temporarily unavailable.")
    channels = []
    for row in rows:
        channel = bot.services.broadcasters.get_broadcaster(row["broadcaster_id"])
        if channel is None:
            continue
        active = get_active_profile(row["broadcaster_id"])
        currency = (active.points.display_name if active else None) or "Points"
        channels.append({"login": channel.login or str(channel.id), "points": row["points"], "currency": currency})
    return JSONResponse({"discord_id": rows[0]["discord_id"], "login": request.session[VIEWER_USER_LOGIN_KEY],
                         "display_name": request.session[VIEWER_USER_DISPLAY_NAME_KEY],
                         "channels": channels}, headers=PRIVATE)
