import logging
import secrets
import asyncio
import httpx
from urllib.parse import quote_plus

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, JSONResponse

from config.settings import settings
from web.admin.auth import validate_csrf_token
from web.channel.auth import CHANNEL_USER_ID_KEY, YOUTUBE_OAUTH_STATE_KEY, YOUTUBE_OAUTH_OWNER_KEY
from web.shared.youtube_oauth import build_youtube_oauth_url, exchange_youtube_code, fetch_youtube_channel
from web.state import get_bot

router = APIRouter()
LOGGER = logging.getLogger("RatBoomBot")


@router.get("/channel/api/youtube/authorization")
async def youtube_authorization_status(request: Request, cached: bool = False):
    broadcaster_id = request.session.get(CHANNEL_USER_ID_KEY)
    headers = {"Cache-Control": "no-store"}
    if not broadcaster_id:
        return JSONResponse({"detail": "Sign in to your channel."}, status_code=401, headers=headers)
    runtime_bot = get_bot()
    if runtime_bot is None or runtime_bot.services is None:
        return JSONResponse({"detail": "Authorization check unavailable."}, status_code=503, headers=headers)
    if cached:
        state = runtime_bot.services.live_chat.get_youtube_delivery_state(str(broadcaster_id))
        return JSONResponse({"required": state["reauth_required"], "state": state}, headers=headers)
    try:
        async with asyncio.timeout(8):
            required = await runtime_bot.services.live_chat.check_youtube_authorization(str(broadcaster_id))
    except (httpx.HTTPError, ValueError, TypeError, RuntimeError, TimeoutError):
        return JSONResponse({"detail": "Could not check YouTube permissions. Please retry."}, status_code=503, headers=headers)
    return JSONResponse({"required": required}, headers=headers)


def youtube_redirect(result: str, message: str) -> RedirectResponse:
    url = f"/channel/settings?section=general&youtube_result={result}&youtube_message={quote_plus(message)}&social_tab=youtube#youtube-integration"
    return RedirectResponse(url=url, status_code=303)


@router.get("/channel/youtube/connect")
async def connect_youtube(request: Request, generation: str | None = None):
    broadcaster_id = request.session.get(CHANNEL_USER_ID_KEY)

    if not broadcaster_id:
        return RedirectResponse(url="/connect", status_code=303)

    if not settings.YOUTUBE_CONFIGURED:
        return youtube_redirect("error", "YouTube integration has not been configured on this deployment.")

    state = secrets.token_urlsafe(32)
    if settings.YOUTUBE_OPENID_ENABLED:
        runtime_bot = get_bot()
        if runtime_bot is None or runtime_bot.services is None:
            return youtube_redirect("error", "The bot runtime is unavailable.")
        current = runtime_bot.services.live_chat.youtube_generation(str(broadcaster_id))
        if generation != current:
            return youtube_redirect("error", "The YouTube connection changed. Reload Settings and try again.")
        state = current + "." + state
    request.session[YOUTUBE_OAUTH_STATE_KEY] = state
    request.session[YOUTUBE_OAUTH_OWNER_KEY] = str(broadcaster_id)
    return RedirectResponse(build_youtube_oauth_url(state))


@router.get("/oauth/youtube/connect")
async def youtube_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None):
    broadcaster_id = request.session.get(CHANNEL_USER_ID_KEY)
    read_state = request.session.get if settings.YOUTUBE_OPENID_ENABLED else request.session.pop
    expected_state = read_state(YOUTUBE_OAUTH_STATE_KEY, None)
    expected_owner = read_state(YOUTUBE_OAUTH_OWNER_KEY, None)

    if not broadcaster_id:
        return RedirectResponse(url="/connect", status_code=303)

    if expected_owner != str(broadcaster_id):
        request.session.pop(YOUTUBE_OAUTH_STATE_KEY, None)
        request.session.pop(YOUTUBE_OAUTH_OWNER_KEY, None)
        return youtube_redirect("error", "Your signed-in account changed. Start YouTube authorization again.")

    if not state or not expected_state or not state.isascii() or not secrets.compare_digest(state, expected_state):
        return youtube_redirect("error", "The YouTube authorization request could not be verified.")

    request.session.pop(YOUTUBE_OAUTH_STATE_KEY, None)
    request.session.pop(YOUTUBE_OAUTH_OWNER_KEY, None)
    if error:
        if not settings.YOUTUBE_OPENID_ENABLED:
            return youtube_redirect("error", f"YouTube authorization was cancelled: {error}")
        return youtube_redirect("error", "YouTube authorization was cancelled.")

    if not code:
        return youtube_redirect("error", "Google did not provide an authorization code.")

    runtime_bot = get_bot()

    if runtime_bot is None or runtime_bot.services is None:
        return youtube_redirect("error", "The bot runtime is unavailable.")

    service = runtime_bot.services.live_chat
    if settings.YOUTUBE_OPENID_ENABLED:
        generation, separator, _ = expected_state.partition(".")
        if not separator or generation != service.youtube_generation(str(broadcaster_id)):
            return youtube_redirect("error", "The YouTube connection changed. Start authorization again.")
    elif "." in expected_state:
        return youtube_redirect("error", "The YouTube connection changed. Start authorization again.")
    try:
        if settings.YOUTUBE_OPENID_ENABLED:
            token = await exchange_youtube_code(code, expected_state)
        else:
            token = await exchange_youtube_code(code)
        if getattr(service, "reserve_youtube_lookup", None) is not None:
            await service.reserve_youtube_lookup(str(broadcaster_id))
        channel = await fetch_youtube_channel(token.access_token)
        if settings.YOUTUBE_OPENID_ENABLED:
            await service.connect_youtube(str(broadcaster_id), channel, token, expected_generation=generation)
        else:
            await service.connect_youtube(str(broadcaster_id), channel, token)
    except ValueError as authorization_error:
        if not settings.YOUTUBE_OPENID_ENABLED:
            return youtube_redirect("error", str(authorization_error))
        return youtube_redirect("error", "Unable to verify the link. Reload Settings and reconnect with the original Google account, or disconnect before switching accounts.")
    except Exception:
        LOGGER.warning("[YouTube OAuth] Authorization failed.")
        return youtube_redirect("error", "The YouTube channel could not be connected. Please try again.")

    return youtube_redirect("success", f"Connected YouTube channel {channel.title}.")


@router.post("/channel/youtube/discovery")
async def youtube_discovery(request: Request, action: str = Form(...), channel_id: str = Form(...),
                            csrf_token: str = Form(...)):
    owner = request.session.get(CHANNEL_USER_ID_KEY)
    if getattr(request.state, "channel_access", None):
        return youtube_redirect("error", "Only the broadcaster can manage YouTube discovery.")
    if not owner:
        return RedirectResponse(url="/connect", status_code=303)
    validate_csrf_token(request, csrf_token)
    runtime = get_bot()
    if runtime is None or runtime.services is None:
        return youtube_redirect("error", "The bot runtime is unavailable.")
    service = runtime.services.live_chat
    try:
        if action == "check":
            await service.recheck_youtube(str(owner), expected_channel_id=channel_id)
            message = "YouTube live check requested."
        elif action in {"enable", "disable"}:
            await service.set_youtube_discovery(str(owner), action == "enable", expected_channel_id=channel_id)
            message = "Independent YouTube checks enabled." if action == "enable" else "Independent YouTube checks disabled."
        else:
            return youtube_redirect("error", "Unknown discovery action.")
    except ValueError as error:
        return youtube_redirect("error", str(error))
    return youtube_redirect("success", message)


@router.post("/channel/youtube/disconnect")
async def disconnect_youtube(request: Request, csrf_token: str = Form(...), generation: str = Form("")):
    broadcaster_id = request.session.get(CHANNEL_USER_ID_KEY)

    if not broadcaster_id:
        return RedirectResponse(url="/connect", status_code=303)

    validate_csrf_token(request, csrf_token)
    runtime_bot = get_bot()

    if runtime_bot is None or runtime_bot.services is None:
        return youtube_redirect("error", "The bot runtime is unavailable.")

    if not settings.YOUTUBE_OPENID_ENABLED:
        await runtime_bot.services.live_chat.disconnect_youtube(str(broadcaster_id))
        return youtube_redirect("success", "The YouTube channel was disconnected.")

    try:
        await runtime_bot.services.live_chat.disconnect_youtube(str(broadcaster_id), expected_generation=generation)
    except ValueError:
        return youtube_redirect("error", "The YouTube connection changed. Reload Settings and try again.")
    request.session.pop(YOUTUBE_OAUTH_STATE_KEY, None)
    request.session.pop(YOUTUBE_OAUTH_OWNER_KEY, None)
    return youtube_redirect("success", "Disconnected locally. Google access remains until you remove it in your Google Account.")


@router.post("/channel/widgets/regenerate")
async def regenerate_widget_urls(request: Request, csrf_token: str = Form(...)):
    broadcaster_id = request.session.get(CHANNEL_USER_ID_KEY)

    if not broadcaster_id:
        return RedirectResponse(url="/connect", status_code=303)

    validate_csrf_token(request, csrf_token)
    runtime_bot = get_bot()

    if runtime_bot is None or runtime_bot.services is None:
        return youtube_redirect("error", "The bot runtime is unavailable.")

    await runtime_bot.services.live_chat.regenerate_widget_token(str(broadcaster_id))
    return youtube_redirect("success", "A new OBS dock URL was generated. The previous URLs no longer work.")
