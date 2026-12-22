import re
import logging

import aiohttp
from yarl import URL
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from config.version import APP_VERSION
from config.settings import settings
from storage.patch_notes_repository import get_note, claim_announcement, finish_announcement
from storage.patch_notes_repository import list_notes, create_note, publish_note, update_note, delete_note
from web.admin.auth import require_admin, validate_csrf_token
from web.shared.common import build_admin_context, templates
from web.state import get_db

LOGGER = logging.getLogger("RatBoomBot")
router = APIRouter(prefix="/patch-notes")
def database():
    db = get_db()
    if db is None:
        raise HTTPException(503, "Patch note storage is unavailable.")
    return db


def fields(title, synopsis, body):
    values = tuple(value.strip() for value in (title, synopsis, body))
    if not all(values):
        raise HTTPException(422, "Title, synopsis and body must not be blank.")
    return values


@router.get("", response_class=HTMLResponse)
async def page(request: Request, edit: str | None = None):
    if redirect := await require_admin(request):
        return redirect
    db = database()
    editing_note = await get_note(db, edit) if edit else None
    if edit and editing_note is None:
        raise HTTPException(404, "Patch note not found.")
    return templates.TemplateResponse(
        request=request, name="admin/patch_notes.html",
        context=build_admin_context(request, active_page="patch_notes",
                                    notes=await list_notes(db), editing_note=editing_note,
                                    discord_enabled=bool(webhook_url())),
    )


@router.post("/save")
async def save(request: Request, csrf_token: str = Form(), title: str = Form(),
               synopsis: str = Form(), body: str = Form()):
    if redirect := await require_admin(request):
        return redirect
    validate_csrf_token(request, csrf_token)
    title, synopsis, body = fields(title, synopsis, body)
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    if not slug:
        raise HTTPException(422, "Title must include letters or numbers for its URL.")
    db = database()
    if not await create_note(db, slug, title, synopsis, body):
        raise HTTPException(409, "A note with this URL already exists. Use Edit to change it.")
    return RedirectResponse("/admin/patch-notes", 303)


@router.post("/{slug}/edit")
async def edit_note(request: Request, slug: str, csrf_token: str = Form(),
                    title: str = Form(), synopsis: str = Form(), body: str = Form()):
    if redirect := await require_admin(request):
        return redirect
    validate_csrf_token(request, csrf_token)
    values = fields(title, synopsis, body)
    if not await update_note(database(), slug, *values):
        raise HTTPException(404, "Patch note not found.")
    return RedirectResponse("/admin/patch-notes", 303)


@router.post("/{slug}/delete")
async def remove_note(request: Request, slug: str, csrf_token: str = Form()):
    if redirect := await require_admin(request):
        return redirect
    validate_csrf_token(request, csrf_token)
    if not await delete_note(database(), slug):
        raise HTTPException(404, "Patch note not found.")
    return RedirectResponse("/admin/patch-notes", 303)


def webhook_url():
    return (settings.DISCORD_PATCH_NOTES_WEBHOOK_URL or "").strip()


def announcement(note):
    url = f"{settings.PUBLIC_BASE_URL.rstrip('/')}/patch-notes/{note['slug']}"
    # Measure UTF-16 units conservatively, leaving the public link intact.
    suffix = f"\n\nRead the complete patch notes: <{url}>"
    budget = 4000 - len(suffix.encode("utf-16-le"))
    if budget < 4:
        return None
    text = f"**{note['title']}**\n{note['synopsis']}"
    raw = text.encode("utf-16-le")
    if len(raw) > budget:
        text = raw[:budget - 2].decode("utf-16-le", errors="ignore").rstrip() + "…"
    return {"username": "RatsBoomBot", "content": text + suffix, "allowed_mentions": {"parse": []}}


async def send_announcement(note):
    webhook = webhook_url()
    if not webhook:
        return "Skipped. Set DISCORD_PATCH_NOTES_WEBHOOK_URL in the running app and restart it."
    payload = announcement(note)
    if payload is None:
        return "Skipped. The public link is too long for Discord."
    try:
        url = URL(webhook).update_query(wait="true")
        if url.scheme != "https" or not url.host:
            return "Invalid Discord webhook URL. Check the app configuration."
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client:
            async with client.post(url, json=payload, allow_redirects=False) as response:
                if response.status == 429:
                    return "Rate limited (HTTP 429). Wait before retrying."
                if not 200 <= response.status < 300:
                    return f"Discord returned HTTP {response.status}. Check the webhook and channel."
                message = await response.json()
                if isinstance(message, dict) and message.get("id"):
                    return None
    except (aiohttp.ClientError, TimeoutError, ValueError):
        # Exception text and request URLs can contain the secret webhook token.
        pass
    return "Delivery unconfirmed. Check Discord before retrying."


async def announce(db, slug):
    note = await claim_announcement(db, slug)
    if note:
        error = await send_announcement(note)
        await finish_announcement(db, note, error)
        if error:
            LOGGER.warning("[Patch notes] Discord announcement for %s: %s", slug, error)
        else:
            LOGGER.info("[Patch notes] Discord confirmed announcement for %s.", slug)
    return RedirectResponse("/admin/patch-notes", 303)


@router.post("/{slug}/publish")
async def publish(request: Request, slug: str, csrf_token: str = Form()):
    if redirect := await require_admin(request):
        return redirect
    validate_csrf_token(request, csrf_token)
    db = database()
    if not await publish_note(db, slug, APP_VERSION):
        if not await get_note(db, slug):
            raise HTTPException(404, "Patch note not found.")
        return RedirectResponse("/admin/patch-notes", 303)
    return await announce(db, slug)


@router.post("/{slug}/announce")
async def retry_announcement(request: Request, slug: str, csrf_token: str = Form()):
    if redirect := await require_admin(request):
        return redirect
    validate_csrf_token(request, csrf_token)
    return await announce(database(), slug)
