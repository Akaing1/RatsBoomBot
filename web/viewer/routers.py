import random
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from config.settings import settings
from pets.service import GambleBenefits
from bot.profiles import FeatureName, get_active_profile
from rpg_minigame import BASIC_WEAPON_TYPES, CRAFTING_RECIPES, OVERCLOCKED_WEAPON_TYPES, SELLABLE_WEAPON_TYPES
from storage.viewer_sessions import claim_viewer_action, create_viewer_session, revoke_viewer_session, valid_viewer_session
from web.channel.auth import CHANNEL_USER_ID_KEY
from web.admin.auth import get_csrf_token, validate_csrf_token
from web.shared.common import templates
from web.shared.oauth import build_viewer_oauth_url, exchange_code_for_token, fetch_twitch_user
from web.state import get_bot, get_db
from web.viewer.moderation import mod_bar_channels
from web.viewer.activity import viewer_activity
from web.viewer.auth import (
    GAMBLE_RESULT_KEY,
    VIEWER_USER_DISPLAY_NAME_KEY,
    VIEWER_OAUTH_NEXT_KEY,
    VIEWER_SERVER_TOKEN_KEY,
    VIEWER_USER_ID_KEY,
    VIEWER_USER_LOGIN_KEY,
    consume_viewer_oauth_state,
    discord_viewer_binding,
    logout_viewer,
    start_viewer_oauth,
    viewer_user_id,
)

router = APIRouter()
PRIVATE_HEADERS = {"Cache-Control": "no-store"}
SHOP_WEAPONS = (*BASIC_WEAPON_TYPES, *OVERCLOCKED_WEAPON_TYPES)
SHOP_RESULTS = {
    "bought": "Weapon purchased. Your inventory and balance are updated.",
    "crafted": "Weapon crafted. Your inventory and balance are updated.",
    "sold": "Weapon sold. Your inventory and balance are updated.",
    "insufficient": "You do not have enough points for that action.",
    "materials": "You need two copies of the previous weapon tier to craft that item.",
    "not_owned": "You do not own that weapon in this channel.",
    "equipped": "Your last copy is equipped. Unequip it in chat before selling.",
    "invalid": "That item is not available for this action.",
    "unsellable": "That weapon cannot be sold.",
}


@router.get("/me/connect")
async def connect_viewer(request: Request, next: str = ""):
    state = start_viewer_oauth(request, next)
    return RedirectResponse(build_viewer_oauth_url(state), headers=PRIVATE_HEADERS)


@router.get("/oauth/viewer/connect")
async def viewer_oauth_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None):
    from web.viewer.twitch_actions import MOD_STATE, finish_authorization
    if MOD_STATE in request.session and state == request.session[MOD_STATE].get("state"):
        return await finish_authorization(request, state=state, code=code, error=error)
    if not consume_viewer_oauth_state(request, state):
        return HTMLResponse("Viewer sign-in could not be verified. Please try again.", status_code=400, headers=PRIVATE_HEADERS)

    destination = request.session.pop(VIEWER_OAUTH_NEXT_KEY, "/me")
    if error or not code:
        return RedirectResponse("/", status_code=303, headers=PRIVATE_HEADERS)

    try:
        token = await exchange_code_for_token(code=code, redirect_uri=settings.VIEWER_REDIRECT_URI)
        user = await fetch_twitch_user(token.access_token)
    except Exception:
        return HTMLResponse("Twitch sign-in is temporarily unavailable. Please try again.", status_code=503, headers=PRIVATE_HEADERS)

    runtime_db = get_db()
    if runtime_db is None:
        return HTMLResponse("Chatter sign-in is temporarily unavailable.", status_code=503, headers=PRIVATE_HEADERS)
    try:
        server_token = await create_viewer_session(runtime_db, user.user_id)
        await revoke_viewer_session(runtime_db, request.session.get(VIEWER_SERVER_TOKEN_KEY))
    except Exception:
        return HTMLResponse("Chatter sign-in is temporarily unavailable.", status_code=503, headers=PRIVATE_HEADERS)

    # Twitch tokens are used only for identity lookup, then discarded.
    logout_viewer(request)
    request.session[VIEWER_USER_ID_KEY] = user.user_id
    request.session[VIEWER_USER_LOGIN_KEY] = user.login
    request.session[VIEWER_USER_DISPLAY_NAME_KEY] = user.display_name
    request.session[VIEWER_SERVER_TOKEN_KEY] = server_token
    return RedirectResponse(destination, status_code=303, headers=PRIVATE_HEADERS)


async def streamer_dashboard_url(request: Request, services, user_id: str) -> str | None:
    """Offer navigation only. The channel dashboard still requires its own login."""
    channel_id = request.session.get(CHANNEL_USER_ID_KEY)
    if channel_id and str(channel_id) != user_id:
        return None
    service = getattr(services, "broadcasters", None)
    broadcaster = service.get_broadcasters().get(user_id) if service else None
    if broadcaster is None or str(broadcaster.id) != user_id:
        return None
    db = get_db()
    if db is None or not await valid_viewer_session(db, user_id, request.session.get(VIEWER_SERVER_TOKEN_KEY)):
        return None
    async with db.acquire() as connection:
        onboarded = await connection.fetchone(
            """SELECT 1 FROM streamer_setup s JOIN tokens t ON t.user_id = s.broadcaster_id
               WHERE s.broadcaster_id = ? AND s.status = 'finished'""", (user_id,)
        )
    if not onboarded:
        return None
    destination = "/channel" if channel_id else "/connect"
    return f"{settings.DASHBOARD_BASE_URL.rstrip('/')}{destination}"


async def profile_viewer_id(request: Request, *, private: bool = False) -> str | None:
    """A signed cookie can outlive its server-side viewer session."""
    user_id = viewer_user_id(request)
    if user_id is None:
        return None
    db = get_db()
    if db is None:
        if private:
            raise HTTPException(503, "Chatter profiles are temporarily unavailable.", headers=PRIVATE_HEADERS)
        return None
    if not await valid_viewer_session(db, user_id, request.session.get(VIEWER_SERVER_TOKEN_KEY)):
        logout_viewer(request)
        return None
    return user_id


async def profile_pets(services, profile: dict, *, owner: bool) -> dict:
    """Keep owner-only collection details out of the shared profile object."""
    user_id = profile["identity"]["user_id"]
    pets = getattr(services, "pets", None)
    collection = getattr(pets, "get_collection", None)
    rates = getattr(pets, "get_summon_rates", None)
    unobtained = getattr(pets, "get_unobtained_pets", None)
    return {
        **profile,
        "pet": await pets.get_equipped_pet(user_id) if pets is not None else None,
        "pets": await collection(user_id) if callable(collection) else [],
        "pet_rates": await rates() if callable(rates) else [],
        "unobtained_pets": await unobtained(user_id) if owner and callable(unobtained) else None,
    }


async def verified_activity(request, services, profile, owner):
    activity = await viewer_activity(getattr(services, "db", None), profile, owner)
    # A logout or expiry during the profile reads must invalidate the response.
    if await profile_viewer_id(request, private=True) != owner:
        raise HTTPException(401, "Please sign in again.", headers=PRIVATE_HEADERS)
    return activity


@router.get("/me", response_class=HTMLResponse)
async def my_account(request: Request):
    user_id = await profile_viewer_id(request, private=True)
    if user_id is None:
        return RedirectResponse("/me/connect", status_code=303, headers=PRIVATE_HEADERS)

    runtime_bot = get_bot()
    if runtime_bot is None or runtime_bot.services is None:
        return HTMLResponse("Chatter profiles are temporarily unavailable.", status_code=503, headers=PRIVATE_HEADERS)

    dashboard_url = await streamer_dashboard_url(request, runtime_bot.services, user_id)
    mod_channels = await mod_bar_channels(request)
    profile = await runtime_bot.services.chatter_stats.get_global_profile(user_id)
    if profile is not None and str(profile["identity"]["user_id"]) == user_id:
        profile = await profile_pets(runtime_bot.services, profile, owner=True)
        return templates.TemplateResponse(
            request=request,
            name="public/chatter_profile.html",
            context={
                "profile": profile,
                "viewer_activity": await verified_activity(request, runtime_bot.services, profile, user_id),
                "public_base_url": settings.PUBLIC_BASE_URL.rstrip("/"),
                "account_mode": True,
                "mod_channels": mod_channels,
                "streamer_dashboard_url": dashboard_url,
                "discord_link_enabled": settings.DISCORD_VIEWER_LINKING_ENABLED is True,
                "discord_viewer_binding": discord_viewer_binding(request),
                "viewer_user_id": user_id,
                "csrf_token": get_csrf_token(request),
            },
            headers=PRIVATE_HEADERS,
        )

    return templates.TemplateResponse(
        request=request,
        name="viewer/empty.html",
        context={
            "display_name": request.session.get(VIEWER_USER_DISPLAY_NAME_KEY, "Chatter"),
            "mod_channels": mod_channels,
            "streamer_dashboard_url": dashboard_url,
            "discord_link_enabled": settings.DISCORD_VIEWER_LINKING_ENABLED is True,
            "discord_viewer_binding": discord_viewer_binding(request),
            "csrf_token": get_csrf_token(request),
        },
        headers=PRIVATE_HEADERS,
    )


async def viewer_channel_context(request: Request, channel_name: str, destination: str):
    user_id = viewer_user_id(request)
    if user_id is None:
        return RedirectResponse(f"/me/connect?next=/me/channels/{channel_name}/{destination}", status_code=303, headers=PRIVATE_HEADERS)

    runtime_db = get_db()
    token = request.session.get(VIEWER_SERVER_TOKEN_KEY)
    if runtime_db is None:
        raise HTTPException(503, "Chatter actions are temporarily unavailable.")
    if not await valid_viewer_session(runtime_db, user_id, token):
        return RedirectResponse(f"/me/connect?next=/me/channels/{channel_name}/{destination}", status_code=303, headers=PRIVATE_HEADERS)

    runtime_bot = get_bot()
    if runtime_bot is None or runtime_bot.services is None:
        raise HTTPException(503, "Chatter actions are temporarily unavailable.")

    services = runtime_bot.services
    profile = await services.chatter_stats.get_channel_profile(user_id, channel_name)
    if profile is None or str(profile["identity"]["user_id"]) != user_id:
        raise HTTPException(404, "No channel activity found for this account.")

    broadcaster_id = str(profile["channel"]["id"])
    channel_profile = get_active_profile(broadcaster_id)
    return runtime_db, services, profile, channel_profile, token


@router.get("/me/channels/{channel_name}/profile")
async def viewer_community_profile(request: Request, channel_name: str):
    context = await viewer_channel_context(request, channel_name, "profile")
    if isinstance(context, RedirectResponse):
        return context
    _, _, profile, _, _ = context
    return RedirectResponse(
        f"/chatters/{profile['identity']['login']}/channels/{profile['channel']['login']}",
        status_code=303, headers=PRIVATE_HEADERS,
    )


async def shop_context(request: Request, channel_name: str):
    context = await viewer_channel_context(request, channel_name, "shop")
    if isinstance(context, RedirectResponse):
        return context

    runtime_db, services, profile, channel_profile, token = context
    broadcaster_id = str(profile["channel"]["id"])
    if (channel_profile is None
            or not services.features.is_enabled(broadcaster_id, FeatureName.RAID_BOSSES)
            or not services.features.is_enabled(broadcaster_id, FeatureName.POINTS)):
        raise HTTPException(404, "Raid shop is unavailable for this channel.")

    return runtime_db, services, profile, channel_profile.raid_bosses, token


async def gamble_context(request: Request, channel_name: str):
    context = await viewer_channel_context(request, channel_name, "gamble")
    if isinstance(context, RedirectResponse):
        return context

    runtime_db, services, profile, channel_profile, token = context
    if channel_profile is None or not services.features.is_enabled(str(profile["channel"]["id"]), FeatureName.POINTS):
        raise HTTPException(404, "Gambling is unavailable for this channel.")
    return runtime_db, services, profile, channel_profile.points, token


@router.get("/me/channels/{channel_name}/shop")
async def viewer_raid_shop(request: Request, channel_name: str):
    context = await shop_context(request, channel_name)
    if isinstance(context, RedirectResponse):
        return context

    _, _, profile, _, _ = context
    return RedirectResponse(f"/chatters/{profile['identity']['login']}/channels/{profile['channel']['login']}?tab=activity", status_code=303, headers=PRIVATE_HEADERS)


@router.post("/me/channels/{channel_name}/shop/{action}")
async def viewer_raid_action(request: Request, channel_name: str, action: str, item_id: str = Form(...), csrf_token: str = Form(...)):
    validate_csrf_token(request, csrf_token)
    context = await shop_context(request, channel_name)
    if isinstance(context, RedirectResponse):
        return context

    runtime_db, services, profile, config, token = context
    allowed = {"buy": SHOP_WEAPONS, "craft": CRAFTING_RECIPES, "sell": SELLABLE_WEAPON_TYPES}
    if action not in allowed or item_id not in allowed[action]:
        raise HTTPException(400, "That item is not available for this action.")
    user_id = str(profile["identity"]["user_id"])
    if not await claim_viewer_action(runtime_db, user_id, token):
        raise HTTPException(429, "Please wait before making another shop request.")

    broadcaster_id = str(profile["channel"]["id"])
    username = str(profile["identity"]["login"])
    raid_bosses = services.raid_bosses
    if action == "buy":
        outcome = await raid_bosses.buy(broadcaster_id, user_id, username, item_id, config)
        result = "bought" if outcome == "purchased" else outcome or "invalid"
    elif action == "craft":
        outcome = await raid_bosses.craft(broadcaster_id, user_id, username, item_id, config)
        result = "crafted" if outcome.startswith("crafted:") else outcome
    else:
        outcome = await raid_bosses.sell(broadcaster_id, user_id, username, item_id, config)
        result = "sold" if outcome.startswith("sold:") else outcome

    if result not in SHOP_RESULTS:
        result = "invalid"
    return RedirectResponse(f"/chatters/{profile['identity']['login']}/channels/{profile['channel']['login']}?tab=activity&result={result}", status_code=303, headers=PRIVATE_HEADERS)


@router.get("/me/channels/{channel_name}/gamble")
async def viewer_gamble_page(request: Request, channel_name: str):
    context = await gamble_context(request, channel_name)
    if isinstance(context, RedirectResponse):
        return context
    _, _, profile, _, _ = context
    return RedirectResponse(f"/chatters/{profile['identity']['login']}/channels/{profile['channel']['login']}?tab=activity", status_code=303, headers=PRIVATE_HEADERS)


@router.post("/me/channels/{channel_name}/gamble")
async def viewer_gamble(
    request: Request, channel_name: str, amount: str = Form(...), csrf_token: str = Form(...),
    confirmed_amount: Annotated[str | None, Form()] = None,
):
    validate_csrf_token(request, csrf_token)
    context = await gamble_context(request, channel_name)
    if isinstance(context, RedirectResponse):
        return context

    runtime_db, services, profile, config, token = context
    broadcaster_id = str(profile["channel"]["id"])
    user_id = str(profile["identity"]["user_id"])
    amount = amount.strip()
    if amount == "all":
        if not (
            confirmed_amount and len(confirmed_amount) <= 19
            and confirmed_amount.isascii() and confirmed_amount.isdecimal()
        ):
            raise HTTPException(400, "Refresh the page and confirm the exact bet amount.")
        bet = int(confirmed_amount)
    else:
        if not amount.isascii() or not amount.isdecimal() or len(amount) > 18:
            raise HTTPException(400, "Enter a positive whole number.")
        bet = int(amount)

    if not await claim_viewer_action(runtime_db, user_id, token, interval=5):
        raise HTTPException(429, "Please wait before gambling again.")

    balance = await services.points.get_points(broadcaster_id, user_id)
    if amount == "all" and bet != balance:
        result = {
            "message": "Your balance changed. No bet was placed. Review your balance and try again.",
        }
    elif bet <= 0 or bet > balance:
        message = "You have no points to gamble." if balance <= 0 else "Enter a bet within your current balance."
        result = {"message": message}
    else:
        pets = getattr(services, "pets", None)
        benefits = await pets.gamble_benefits(user_id) if pets is not None else GambleBenefits()
        won = random.random() < benefits.win_chance(config.gamble_win_chance)
        settlement = await services.points.settle_wager(
            broadcaster_id, user_id, str(profile["identity"]["login"]), bet,
            bet * 2 if won else 0, game="gamble", with_refund=True, gamble_benefits=benefits,
            channel_name=str(profile["channel"]["login"]),
        )
        result = (
            {"message": "Your balance changed before the bet was placed. Please try again."}
            if settlement is None else {
                "won": won, "bet": bet, "balance": settlement[0],
                "refund": settlement[1],
            }
        )

    request.session[GAMBLE_RESULT_KEY] = {"viewer_id": user_id, "channel_id": broadcaster_id, **result}
    return RedirectResponse(f"/chatters/{profile['identity']['login']}/channels/{profile['channel']['login']}?tab=activity", status_code=303, headers=PRIVATE_HEADERS)


@router.post("/me/logout")
async def sign_out_viewer(request: Request, csrf_token: str = Form(...)):
    validate_csrf_token(request, csrf_token)
    try:
        if (runtime_db := get_db()) is not None:
            await revoke_viewer_session(runtime_db, request.session.get(VIEWER_SERVER_TOKEN_KEY))
    finally:
        logout_viewer(request)
    return RedirectResponse("/", status_code=303, headers=PRIVATE_HEADERS)
