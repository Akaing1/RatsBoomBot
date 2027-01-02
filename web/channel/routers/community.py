"""Private, opt-in channel listings. No audience or activity data."""
import hmac
import json
import re
import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from storage.transactions import immediate_transaction
from storage.viewer_sessions import viewer_session_hash
from web.admin.auth import get_csrf_token, validate_csrf_token
from web.shared.common import templates
from web.state import get_bot, get_db
from web.viewer.auth import VIEWER_SERVER_TOKEN_KEY, viewer_user_id
from web.viewer.routers import streamer_dashboard_url

router = APIRouter()
ENABLED = False
PATH = "/me/analytics/community"
PRIVATE = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}
PAGE = 24
LOGIN = re.compile(r"[a-zA-Z0-9_]{1,25}")
ELIGIBLE = """ FROM analytics_visibility v
    JOIN streamer_setup s ON s.broadcaster_id=v.owner AND s.status='finished'
    JOIN tokens t ON t.user_id=v.owner WHERE v.listed=1 """
def roster(services):
    # Use a read-only lookup on the current runtime registry without copying it per card.
    service = services.broadcasters
    if isinstance(getattr(service, "broadcasters", None), dict):
        return service.broadcasters
    return service.get_broadcasters()


def login_for(channels, owner):
    channel = channels.get(owner)
    login = getattr(channel, "login", None)
    if (str(getattr(channel, "id", "")) == owner and isinstance(login, str) and LOGIN.fullmatch(login)):
        return login
    return None


async def access(request):
    if not ENABLED:
        raise HTTPException(404)
    owner = viewer_user_id(request)
    if not owner:
        raise HTTPException(401)
    bot, db = get_bot(), get_db()
    if not bot or not bot.services or db is None:
        raise HTTPException(503)
    if (getattr(request.state, "channel_access", None) is not None
            or not await streamer_dashboard_url(request, bot.services, owner)):
        raise HTTPException(403)
    return owner, bot.services, db


async def check(conn, request, services, owner, entries=(), favorites=False):
    token = request.session[VIEWER_SERVER_TOKEN_KEY]
    row = await conn.fetchone("""
        SELECT coalesce(v.revision,'new') AS revision, v.listed, a.directory_epoch,
            (SELECT json_group_array(l.revision) FROM json_each(?) AS picked
             CROSS JOIN analytics_visibility l ON l.revision=picked.value AND l.listed=1
             CROSS JOIN tokens lt ON lt.user_id=l.owner
             CROSS JOIN streamer_setup ls ON ls.broadcaster_id=l.owner AND ls.status='finished'
             WHERE (?=0 OR EXISTS (SELECT 1 FROM analytics_favorites f
                    WHERE f.viewer=a.user_id AND f.target=l.owner AND f.revision=l.revision))
            ) AS current_listings
        FROM viewer_sessions a JOIN tokens t ON t.user_id=a.user_id
        JOIN streamer_setup s ON s.broadcaster_id=a.user_id AND s.status='finished'
        LEFT JOIN analytics_visibility v ON v.owner=a.user_id
        WHERE a.token_hash=? AND a.user_id=? AND a.expires_at>unixepoch()
    """, (json.dumps([e["listing"] for e in entries]), favorites, viewer_session_hash(token), owner))
    if not row or not login_for(roster(services), owner):
        raise HTTPException(403)
    binding = hmac.digest(token.encode(), f"analytics-directory:{row['directory_epoch']}".encode(), "sha256").hex()
    return row, binding


# Each request examines a fixed window, even for a rare substring or inactive roster.
# The extra row is a lookahead only. Never fetch a live roster or serialize all logins.
WINDOW = 128
WINDOW_SQL = {
    False: """SELECT owner,revision FROM analytics_visibility INDEXED BY analytics_listed
              WHERE listed=1 AND revision>? ORDER BY revision LIMIT ?""",
    True: """SELECT target AS owner,revision FROM analytics_favorites INDEXED BY analytics_saved_page
             WHERE viewer=? AND revision>? ORDER BY revision LIMIT ?""",
}
# Recheck consent and eligibility after filtering the bounded runtime window.
RESULT_SQL = """
        SELECT v.owner, v.revision, f.target IS NOT NULL AS saved
        FROM json_each(?) AS picked
        CROSS JOIN analytics_visibility AS v ON v.revision=picked.value
        CROSS JOIN streamer_setup AS s ON s.broadcaster_id=v.owner AND s.status='finished'
        CROSS JOIN tokens AS t ON t.user_id=v.owner
        LEFT JOIN analytics_favorites AS f ON f.viewer=? AND f.target=v.owner AND f.revision=v.revision
        WHERE v.listed=1 AND v.owner<>? AND (?=0 OR f.target IS NOT NULL)
        ORDER BY v.revision LIMIT ?
"""


async def listings(conn, services, owner, favorites, q, after):
    params = (owner, after, WINDOW + 1) if favorites else (after, WINDOW + 1)
    candidates = await conn.fetchall(WINDOW_SQL[favorites], params)
    channels = roster(services)
    matched = [item["revision"] for item in candidates[:WINDOW]
               if item["owner"] != owner and (login := login_for(channels, item["owner"]))
               and q in login.casefold()]
    rows = await conn.fetchall(RESULT_SQL, (json.dumps(matched), owner, owner, favorites, PAGE))
    channels = roster(services)
    entries = [dict(login=login, listing=item["revision"], display=getattr(channels[item["owner"]], "display_name", None) or login, saved=item["saved"])
               for item in rows if (login := login_for(channels, item["owner"])) and q in login.casefold()]
    cursor = None
    if len(rows) == PAGE and (len(candidates) > WINDOW or matched[-1] != rows[-1]["revision"]):
        cursor = rows[-1]["revision"]
    elif len(candidates) > WINDOW:
        cursor = candidates[WINDOW-1]["revision"]
    next_url = PATH + "?" + urlencode(dict(q=q, favorites=int(favorites), after=cursor)) if cursor else None
    return entries, next_url


@router.get(PATH)
async def directory(request: Request, q: str = "", favorites: bool = False, after: str = ""):
    owner, services, db = await access(request)
    if len(q) > 32 or (after and not re.fullmatch("[0-9a-f]{32}", after)):
        raise HTTPException(400)
    q = q.strip().lstrip("@").casefold()
    async with db.acquire() as conn:
        entries, next_url = await listings(conn, services, owner, favorites, q, after)
        row, binding = await check(conn, request, services, owner, entries, favorites)
        current = set(json.loads(row["current_listings"]))
        entries = [e for e in entries if e["listing"] in current]
        channels = roster(services)
        if not login_for(channels, owner):
            raise HTTPException(403)
    # Only completed writes can generate a success message. Never trust a query parameter.
    flash = request.session.pop("directory_notice", None)
    notice = flash[1] if isinstance(flash, list) and len(flash) == 2 and flash[0] == binding else None
    return templates.TemplateResponse(request=request, name="channel/community.html", headers=PRIVATE,
        context=dict(entries=entries, own_login=login_for(channels, owner),
                     listed=row["listed"], revision=row["revision"],
                     csrf=get_csrf_token(request), binding=binding, q=q, favorites=favorites, next_url=next_url,
                     notice={"save":"Saved privately.", "remove":"Removed from Favorites.",
                             "publish":"Listing enabled.", "revoke":"Listing removed."}.get(notice, "")))


@router.post(PATH)
async def update(request: Request):
    owner, services, db = await access(request)
    form = await request.form()
    allowed = {"csrf", "binding", "revision", "action", "listing", "consent", "q", "favorites"}
    if any(k not in allowed or not isinstance(v, str) or len(form.getlist(k)) != 1 or len(v)>128
           for k, v in form.multi_items()):
        raise HTTPException(400)
    if not form.get("csrf", "").isascii():
        raise HTTPException(403)
    validate_csrf_token(request, form.get("csrf", ""))
    action = form.get("action")
    async with db.acquire() as conn, immediate_transaction(conn):
        row, binding = await check(conn, request, services, owner)
        if form.get("binding") != binding or form.get("revision") != row["revision"]:
            raise HTTPException(409, "Account or settings changed. Reload this page.")
        if action in ("publish", "revoke"):
            publish = action == "publish"
            if publish == bool(row["listed"]) or (publish and form.get("consent") != "yes"):
                raise HTTPException(400)
            await conn.execute("""INSERT INTO analytics_visibility(owner,revision,listed)
                VALUES (?,?,?) ON CONFLICT(owner) DO UPDATE SET revision=excluded.revision,
                listed=excluded.listed""",
                (owner, secrets.token_hex(16), publish))
        elif action in ("save", "remove"):
            target = await conn.fetchone("SELECT v.owner" + ELIGIBLE + " AND v.revision=? AND v.owner<>?",
                                          (form.get("listing"), owner))
            if not target or not login_for(roster(services), target["owner"]):
                raise HTTPException(409, "Listing unavailable. Reload Discover.")
            if action == "save":
                await conn.execute("INSERT OR IGNORE INTO analytics_favorites VALUES (?,?,?)", (owner, target["owner"], form["listing"]))
            else:
                await conn.execute("DELETE FROM analytics_favorites WHERE viewer=? AND target=?", (owner, target["owner"]))
        else:
            raise HTTPException(400)
    request.session["directory_notice"] = [binding, action]
    params = urlencode(dict(favorites=form.get("favorites", "0") in ("1", "true"), q=form.get("q", "")[:32]))
    return RedirectResponse(PATH + "?" + params, status_code=303, headers=PRIVATE)
