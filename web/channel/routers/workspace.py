"""Authenticated personal dashboard tools, scoped only by the signed-in channel."""
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from storage.streamer_workspace import get_workspace, update_workspace
from web.admin.auth import validate_csrf_token, get_csrf_token
from web.channel.auth import CHANNEL_USER_ID_KEY, current_channel_id, settings_actor
from web.state import get_db, get_bot
from web.shared.common import templates
from storage.for_you import notes_page, quotes_page, change_quote, manage_note
from bot.services.channels.quotes import QuoteService

router = APIRouter()


def workspace_context(request):
    broadcaster_id = current_channel_id(request)
    if not broadcaster_id:
        raise HTTPException(status_code=401, detail="Channel authentication required.")
    db = get_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable. Please try again shortly.")
    return db, str(broadcaster_id)


@router.get("/channel/api/for-you")
async def workspace(request: Request):
    db, broadcaster_id = workspace_context(request)
    return JSONResponse(await get_workspace(db, broadcaster_id, current_note_key(broadcaster_id)), headers={"Cache-Control": "no-store"})


@router.post("/channel/api/for-you")
async def save_workspace(
    request: Request,
    csrf_token: str = Form(...),
    action: str = Form(...),
    notes: str = Form("", max_length=20000),
    title: str | None = Form(None, max_length=120),
    revision: int = Form(0, ge=0),
    label: str = Form("", max_length=200),
    minutes: int = Form(0, ge=0, le=10080),
    seconds: int = Form(0, ge=0, le=59),
    timer_id: str = Form("", max_length=32),
):
    db, broadcaster_id = workspace_context(request)
    validate_csrf_token(request, csrf_token)
    if getattr(getattr(request, "state", None), "channel_access", None) and action != "notes":
        raise HTTPException(status_code=403, detail="Only notes can be updated from this page.")
    if action not in {"notes", "start", "clear"}:
        raise HTTPException(status_code=400, detail="Unknown workspace action.")
    if action == "start" and not 1 <= minutes * 60 + seconds <= 604800:
        raise HTTPException(status_code=400, detail="Set a timer between 1 second and 7 days.")
    if "title" in await request.form() and title is None:
        title = ""
    try:
        state = await update_workspace(
            db, broadcaster_id, action, notes=notes, title=title, revision=revision,
            note_key=current_note_key(broadcaster_id), label=label.strip() or "Timer", minutes=minutes, seconds=seconds, timer_id=timer_id,
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return JSONResponse(state, headers={"Cache-Control": "no-store"})


def current_note_key(channel):
    bot = get_bot()
    services = getattr(bot, 'services', None)
    logs = getattr(services, 'stream_logs', None)
    session = logs.get_active_session(channel) if logs else None
    if session:
        return 'stream:' + str(session.stream_id)
    broadcasters = getattr(services, 'broadcasters', None)
    broadcaster = broadcasters.get_broadcasters().get(channel) if broadcasters else None
    if broadcaster and broadcaster.is_live:
        raise HTTPException(status_code=503, detail="Stream is starting. Please try saving again shortly.")
    return None  # Offline notes are grouped by UTC date.


@router.get('/channel/for-you')
async def for_you_page(request: Request):
    if not current_channel_id(request):
        return RedirectResponse('/connect', status_code=303)
    return templates.TemplateResponse(request=request, name='channel/workspace.html', context={
        'active_page': 'for-you', 'csrf_token': get_csrf_token(request),
    }, headers={'Cache-Control': 'no-store'})


@router.get('/channel/api/for-you/notes')
async def archive(request: Request, offset: int = 0):
    db, channel = workspace_context(request)
    return JSONResponse(await notes_page(db, channel, max(0, offset)), headers={'Cache-Control': 'no-store'})


@router.get('/channel/api/for-you/quotes')
async def quotes(request: Request, search: str = '', offset: int = 0):
    db, channel = workspace_context(request)
    return JSONResponse(await quotes_page(db, channel, search[:500], max(0, offset)), headers={'Cache-Control': 'no-store'})


@router.post('/channel/api/for-you/quotes')
async def save_quote(request: Request, csrf_token: str = Form(...), action: str = Form(...),
                     identity: str = Form('', max_length=32), original: str = Form('', max_length=500),
                     message: str = Form('', max_length=350)):
    db, channel = workspace_context(request)
    validate_csrf_token(request, csrf_token)
    if action not in ('add', 'edit', 'delete'):
        raise HTTPException(status_code=400, detail='Unknown quote action.')
    message = message.strip()
    if action != 'delete' and not message:
        raise HTTPException(status_code=400, detail='Enter a quote first.')
    try:
        if action == 'add':
            await QuoteService(db).add(channel, message, settings_actor(request))
        else:
            await change_quote(db, channel, identity, original, message if action == 'edit' else None)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return JSONResponse({'saved': True}, headers={'Cache-Control': 'no-store'})


@router.post('/channel/api/for-you/notes')
async def save_note(request: Request, csrf_token: str = Form(...), action: str = Form(...),
                    identity: str = Form('', max_length=32), revision: int = Form(0, ge=0),
                    title: str = Form('', max_length=120), notes: str = Form('', max_length=20000)):
    db, channel = workspace_context(request)
    validate_csrf_token(request, csrf_token)
    if action not in ('create', 'save', 'delete', 'up', 'down'):
        raise HTTPException(status_code=400, detail='Unknown note action.')
    try:
        result = await manage_note(db, channel, action, identity, revision, title, notes)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return JSONResponse({'item': result}, headers={'Cache-Control': 'no-store'})


@router.get('/channel/api/for-you/notes/{identity}')
async def get_note(request: Request, identity: str):
    from storage.for_you import NOTE_SELECT
    db, channel = workspace_context(request)
    async with db.acquire() as connection:
        row = await connection.fetchone(NOTE_SELECT + " WHERE n.broadcaster_id = ? AND n.note_id = ?", (channel, identity))
    if row is None:
        raise HTTPException(status_code=404, detail='This note was deleted. Refresh the note list.')
    return JSONResponse(dict(row), headers={'Cache-Control': 'no-store'})


@router.get("/channel/api/for-you/clips")
async def channel_clips(request: Request, days: int = 0, after: str = "", sort: str = "views"):
    from datetime import datetime, timedelta, timezone
    import asyncio
    import logging
    from web.channel.routers.dashboard import raid_browser_cached_request

    _, channel = workspace_context(request)
    if days not in {0, 1, 7, 30} or len(after) > 2048 or sort not in {"views", "newest"}:
        raise HTTPException(400, "Invalid clip filters.")
    bot = get_bot()
    if bot is None:
        raise HTTPException(503, "Bot unavailable. Try again shortly.")
    # Round to the hour so identical requests can share the bounded existing cache.
    start = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(days=days)
    params = {"broadcaster_id": channel, "first": 50}
    if days:
        params["started_at"] = start.strftime("%Y-%m-%dT%H:%M:%SZ")
    if after:
        params["after"] = after
    if sort == "newest":
        from web.channel.clip_order import latest_clips
        try:
            payload = await asyncio.wait_for(latest_clips(
                lambda values: raid_browser_cached_request(bot, channel, "clips", values),
                channel, days, after), timeout=15)
        except ValueError as error:
            raise HTTPException(400, "Invalid clip cursor.") from error
        except Exception as error:
            raise HTTPException(502, "Could not load latest clips. Please try again.") from error
    try:
        if sort != "newest":
            payload = await asyncio.wait_for(raid_browser_cached_request(bot, channel, "clips", params), timeout=15)
    except Exception as error:
        extra = getattr(error, "extra", {})
        message = str(extra.get("message", ""))[:300] if isinstance(extra, dict) else ""
        logging.getLogger("RatBoomBot").warning(
            "[Clips] Clip request failed (%s), upstream_status=%s, message=%s.",
            type(error).__name__, getattr(error, "status", None), message.replace("\n", " ").replace("\r", " ")
        )
        raise HTTPException(502, "Could not load Twitch clips. Please try again.") from error
    fields = ("id", "title", "creator_name", "view_count", "created_at", "duration", "thumbnail_url")
    return JSONResponse({
        "clips": [{key: row.get(key) for key in fields} for row in payload.get("data", [])],
        "cursor": payload.get("pagination", {}).get("cursor", ""),
    }, headers={"Cache-Control": "no-store"})


@router.post("/channel/api/for-you/clips/download")
async def clip_download(request: Request, clip_id: str = Form(..., min_length=1, max_length=200),
                        csrf_token: str = Form(...)):
    import asyncio
    import logging
    import re
    from urllib.parse import urlsplit
    from twitchio.http import Route
    from twitchio.exceptions import HTTPException as TwitchHTTPException
    from web.channel.routers.dashboard import raid_browser_cached_request

    _, channel = workspace_context(request)
    validate_csrf_token(request, csrf_token)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", clip_id):
        raise HTTPException(400, "Invalid clip ID.")
    bot = get_bot()
    if bot is None:
        raise HTTPException(503, "Bot unavailable. Please try again.")
    try:
        # Never trust a supplied clip ID to belong to the signed-in broadcaster.
        metadata = await asyncio.wait_for(
            raid_browser_cached_request(bot, channel, "clips", {"id": clip_id}), timeout=15)
        if not any(str(row.get("broadcaster_id")) == channel and row.get("id") == clip_id
                   for row in metadata.get("data", [])):
            raise HTTPException(404, "This clip is unavailable or does not belong to your channel.")
        payload = await asyncio.wait_for(bot._http.request_json(Route(
            "GET", "clips/downloads", token_for=channel,
            params={"broadcaster_id": channel, "editor_id": channel, "clip_id": clip_id}
        )), timeout=15)
    except TwitchHTTPException as error:
        logging.getLogger("RatBoomBot").warning("[Clips] Download link request failed, upstream_status=%s.", error.status)
        if error.status in {401, 403}:
            raise HTTPException(403, "Ask the streamer to reconnect Twitch in Settings to grant clip download permission." if getattr(getattr(request, "state", None), "channel_access", None) else "Reconnect your channel in Settings to grant clip download permission.") from error
        if error.status == 429:
            raise HTTPException(429, "Twitch download limit reached. Please wait a minute and retry.") from error
        raise HTTPException(502, "Twitch could not prepare this download. Please try again.") from error
    except (asyncio.TimeoutError, OSError) as error:
        raise HTTPException(504, "Preparing the download timed out. Please try again.") from error
    rows = payload.get("data", [])
    row = next((item for item in rows if item.get("clip_id") == clip_id), {})
    url = row.get("landscape_download_url") or row.get("portrait_download_url")
    parsed = urlsplit(url or "")
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise HTTPException(404, "Twitch has no download available for this clip.")
    # Signed URLs are temporary: return only on demand and never persist/cache them.
    return JSONResponse({"url": url}, headers={"Cache-Control": "no-store"})


@router.get('/channel/api/for-you/commands')
async def custom_commands(request: Request):
    from storage.custom_commands import list_commands, list_counters
    db, channel = workspace_context(request)
    return JSONResponse({'items': await list_commands(db, channel), 'counters': await list_counters(db, channel)}, headers={'Cache-Control': 'no-store'})


@router.get('/channel/api/for-you/commands/counters')
async def custom_command_counters(request: Request):
    from storage.custom_commands import list_counters
    db, channel = workspace_context(request)
    return JSONResponse({'counters': await list_counters(db, channel)}, headers={'Cache-Control': 'no-store'})


@router.post('/channel/api/for-you/commands/counters')
async def update_custom_command_counter(request: Request, csrf_token: str = Form(...),
                                        name: str = Form(..., max_length=32),
                                        value: int = Form(...)):
    from storage.custom_commands import set_counter
    db, channel = workspace_context(request)
    validate_csrf_token(request, csrf_token)
    try:
        await set_counter(db, channel, name, value)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return JSONResponse({'name': name, 'value': value}, headers={'Cache-Control': 'no-store'})


@router.post('/channel/api/for-you/commands')
async def save_custom_command(request: Request, csrf_token: str = Form(...),
                              action: str = Form(...), definition: str = Form(..., max_length=32000),
                              revision: int = Form(0, ge=0), args: str = Form('', max_length=500),
                              role: str = Form('everyone'), test_user: str = Form('TestViewer', max_length=25), original_name: str = Form('', max_length=32)):
    import json
    from bot.command_blocks import validate_command, execute
    from storage.custom_commands import change_command, run_command
    db, channel = workspace_context(request)
    validate_csrf_token(request, csrf_token)
    if action not in {'save', 'delete', 'test'} or role not in {'everyone', 'moderator', 'broadcaster'}:
        raise HTTPException(status_code=400, detail='Invalid command action or test role.')
    try:
        command = validate_command(json.loads(definition), check_random_order=action != 'delete')
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except (TypeError, RecursionError) as error:
        raise HTTPException(status_code=400, detail='Invalid block data.') from error
    if action == 'test':
        try:
            result = await run_command(db, channel, command, preview=True, user=test_user if isinstance(test_user, str) else 'TestViewer', channel_name='YourChannel', args=args, role=role)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})
    if action == 'save':
        runtime_bot = get_bot()
        from bot.profiles import get_active_profile
        profile = get_active_profile(channel)
        get_command = getattr(runtime_bot, 'get_command', None)
        if (get_command and get_command(command['name']) is not None) or (
            profile is not None and command['name'] == profile.points.command_alias
        ):
            raise HTTPException(status_code=400, detail='This name is already used by a built-in command. Choose another name.')
    try:
        next_revision = await change_command(db, channel, command, revision, delete=action == 'delete',
                                             original_name=original_name or None)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    runtime = getattr(getattr(get_bot(), 'services', None), 'custom_commands', None)
    if runtime is not None:
        await runtime.reload(channel)
    return JSONResponse({'revision': next_revision}, headers={'Cache-Control': 'no-store'})
