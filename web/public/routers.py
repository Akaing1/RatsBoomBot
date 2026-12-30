from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from bot.command_registry import build_enabled_command_help_groups
from bot.profiles import FeatureName, get_active_profile
from rpg_minigame import CRAFTING_RECIPES, OVERCLOCKED_WEAPON_TYPES, SELLABLE_WEAPON_TYPES, RaidBossService
from config.settings import settings
from storage.patch_notes_repository import get_note, list_notes
from web.admin.auth import get_csrf_token
from web.channel.auth import CHANNEL_USER_ID_KEY
from web.shared.common import templates
from web.shared.live_chat import stream_chat_events
from web.shared.markdown import render_markdown
from web.state import get_bot, get_db
from web.viewer.auth import GAMBLE_RESULT_KEY, viewer_user_id
from web.viewer.moderation import mod_bar_channels
from web.viewer.routers import (
    SHOP_RESULTS, SHOP_WEAPONS, profile_pets, profile_viewer_id, streamer_dashboard_url, verified_activity,
)

router = APIRouter()


@router.get("/widgets/chat/{token}", response_class=HTMLResponse)
async def chat_widget(request: Request, token: str, view: str = "both"):
    runtime_bot = get_bot()

    if runtime_bot is None or runtime_bot.services is None:
        return HTMLResponse("Widget unavailable", status_code=503)

    broadcaster_id = runtime_bot.services.live_chat.resolve_widget_token(token)

    if broadcaster_id is None:
        return HTMLResponse("Widget not found", status_code=404)

    broadcaster = runtime_bot.services.broadcasters.get_broadcasters().get(str(broadcaster_id))
    return templates.TemplateResponse(
        request=request,
        name="public/chat_widget.html",
        context={
            "token": token,
            "view": "chat",
            "broadcaster": broadcaster,
            "can_send": str(request.session.get(CHANNEL_USER_ID_KEY, "")) == str(broadcaster_id),
            "csrf_token": get_csrf_token(request),
        },
        headers={"Cache-Control": "no-store"}
    )


@router.get("/widgets/chat/{token}/events")
async def chat_widget_events(request: Request, token: str, view: str = "both"):
    runtime_bot = get_bot()

    if runtime_bot is None or runtime_bot.services is None:
        return JSONResponse({"detail": "Widget unavailable."}, status_code=503)

    broadcaster_id = runtime_bot.services.live_chat.resolve_widget_token(token)

    if broadcaster_id is None:
        return JSONResponse({"detail": "Widget not found."}, status_code=404)

    async def check_widget_access():
        if runtime_bot.services.live_chat.resolve_widget_token(token) != broadcaster_id:
            raise PermissionError("Dock URL revoked.")
    request.state.check_channel_access = check_widget_access

    return StreamingResponse(
        stream_chat_events(request, runtime_bot.services.live_chat, broadcaster_id, "both", mirror_preferences=True),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Access-Control-Allow-Origin": "*"}
    )


@router.post("/widgets/chat/{token}/send")
async def chat_widget_send(request: Request, token: str, message: str = Form(...),
                           target: str = Form("twitch"), csrf_token: str = Form(...)):
    runtime_bot = get_bot()
    if runtime_bot is None or runtime_bot.services is None:
        return JSONResponse({"detail": "Bot runtime unavailable."}, status_code=503)
    broadcaster_id = runtime_bot.services.live_chat.resolve_widget_token(token)
    if broadcaster_id is None:
        return JSONResponse({"detail": "Dock URL revoked."}, status_code=404)
    if str(request.session.get(CHANNEL_USER_ID_KEY, "")) != str(broadcaster_id):
        return JSONResponse({"detail": "Sign in as this channel's streamer to send messages."}, status_code=401)
    from web.channel.routers.dashboard import channel_send_chat_message
    return await channel_send_chat_message(request, message, target, csrf_token, "")



# Keep this intentionally curated. Homepage highlights change for minor and major
# releases; patch-level fixes remain in the complete public patch-note history.
HOME_RELEASE_HIGHLIGHTS = (
    {
        "version": "v16",
        "title": "Your dashboard, shared with your team",
        "summary": "A refreshed workspace for streamers, moderators, and the communities they look after.",
        "highlights": (
            "Give moderators access to your channel and assign extra controls to super moderators.",
            "Manage polls, predictions, followers, and chat from the dashboard.",
            "Find settings quickly with category navigation, search, and individual timer and redeem switches."
        )
    },
    {
        "version": "v15–16",
        "title": "Discover, save, and revisit",
        "summary": "Raid discovery and your For You workspace bring more of the stream into one place.",
        "highlights": (
            "Browse live raid targets with filters and previews, then start a raid from the dashboard.",
            "Keep notes and quotes together, and browse or download channel clips.",
            "Filter clips from the last 24 hours through all time, with instant search and sorting of loaded clips."
        )
    },
    {
        "version": "v14–16",
        "title": "Pets and a home for your community profile",
        "summary": "Collect animated companions and explore your achievements, Boss Hunt history, and channel activity.",
        "highlights": (
            "Summon and equip pets with passives that follow you across channels.",
            "Use !me for your account and !stats for your profile in the current community.",
            "Explore refreshed achievements, pet collections, Boss Hunt guides, and the combined Activity tab."
        )
    }
)
PUBLIC_RELEASE_HISTORY_URL = "/patch-notes"


@router.get("/chatters", response_class=HTMLResponse)
async def public_chatter_search(request: Request, q: str = ""):
    runtime_bot = get_bot()

    if runtime_bot is None or runtime_bot.services is None:
        return templates.TemplateResponse(request=request, name="public/chatter_not_found.html", context={"query": q, "unavailable": True}, status_code=503)

    identity = await runtime_bot.services.chatter_stats.resolve_identity(q)

    if identity is None:
        return templates.TemplateResponse(request=request, name="public/chatter_not_found.html", context={"query": q}, status_code=404)

    return RedirectResponse(url=f"/chatters/{identity['login']}", status_code=303)


@router.get("/chatters/{chatter_name}", response_class=HTMLResponse)
async def public_chatter_profile(request: Request, chatter_name: str):
    runtime_bot = get_bot()

    if runtime_bot is None or runtime_bot.services is None:
        return templates.TemplateResponse(request=request, name="public/chatter_not_found.html", context={"query": chatter_name, "unavailable": True}, status_code=503)

    profile = await runtime_bot.services.chatter_stats.get_global_profile(chatter_name)

    if profile is None:
        return templates.TemplateResponse(request=request, name="public/chatter_not_found.html", context={"query": chatter_name}, status_code=404)

    signed_in_user_id = await profile_viewer_id(request)
    is_owner = signed_in_user_id == str(profile["identity"]["user_id"])
    profile = await profile_pets(runtime_bot.services, profile, owner=is_owner)
    return templates.TemplateResponse(
        request=request,
        name="public/chatter_profile.html",
        context={
            "profile": profile,
            "public_base_url": settings.PUBLIC_BASE_URL.rstrip("/"),
            "viewer_user_id": signed_in_user_id,
            "account_mode": is_owner,
            "streamer_dashboard_url": await streamer_dashboard_url(request, runtime_bot.services, signed_in_user_id) if is_owner else None,
            "mod_channels": await mod_bar_channels(request) if is_owner else [],
            "csrf_token": get_csrf_token(request) if is_owner else None,
            "viewer_activity": await verified_activity(request, runtime_bot.services, profile, signed_in_user_id) if is_owner else None,
        },
        headers={"Cache-Control": "no-store"} if is_owner else None,
    )


@router.get("/chatters/{chatter_name}/channels/{channel_name}", response_class=HTMLResponse)
async def public_chatter_channel_profile(request: Request, chatter_name: str, channel_name: str):
    runtime_bot = get_bot()

    if runtime_bot is None or runtime_bot.services is None:
        return templates.TemplateResponse(request=request, name="public/chatter_not_found.html", context={"query": chatter_name, "unavailable": True}, status_code=503)

    profile = await runtime_bot.services.chatter_stats.get_channel_profile(chatter_name, channel_name)

    if profile is None:
        return templates.TemplateResponse(request=request, name="public/chatter_not_found.html", context={"query": chatter_name, "channel_name": channel_name}, status_code=404)

    signed_in_user_id = await profile_viewer_id(request)
    is_owner = signed_in_user_id == str(profile["identity"]["user_id"])
    broadcaster_id = str(profile["channel"]["id"])
    channel_profile = get_active_profile(broadcaster_id)
    features = getattr(runtime_bot.services, "features", None)
    gamble_available = bool(
        is_owner and channel_profile is not None and features is not None
        and features.is_enabled(broadcaster_id, FeatureName.POINTS)
    )
    shop_available = bool(gamble_available
                          and features.is_enabled(broadcaster_id, FeatureName.RAID_BOSSES))
    actions_signed_in = gamble_available
    shop_signed_in = shop_available
    gamble_result = request.session.get(GAMBLE_RESULT_KEY) if actions_signed_in and request.query_params.get("tab") in {"activity", "gamble"} else None
    if gamble_result is not None and (
        not isinstance(gamble_result, dict) or gamble_result.get("viewer_id") != signed_in_user_id
    ):
        # Discard results from another viewer or older cookies without an owner.
        request.session.pop(GAMBLE_RESULT_KEY, None)
        gamble_result = None
    elif gamble_result is not None and gamble_result.get("channel_id") == broadcaster_id:
        request.session.pop(GAMBLE_RESULT_KEY, None)
    else:
        gamble_result = None
    raid_config = channel_profile.raid_bosses if shop_available else None
    # Profile inventory also displays legacy global copies. Transactions only
    # consume copies owned in the selected channel.
    shop_inventory = {
        item["item_id"]: item for item in profile["inventory"]
        if item["broadcaster_id"] == broadcaster_id and item["item_id"] in SELLABLE_WEAPON_TYPES
    } if shop_signed_in else {}
    return templates.TemplateResponse(
        request=request,
        name="public/chatter_channel_profile.html",
        context={
            "profile": profile,
            "public_base_url": settings.PUBLIC_BASE_URL.rstrip("/"),
            "viewer_user_id": signed_in_user_id,
            "owner_mode": is_owner,
            "community_login": profile["channel"]["login"],
            "community_name": profile["channel"]["display_name"],
            "community_image": profile["channel"].get("profile_image_url", ""),
            "community_page": "profile",
            "community_boss_enabled": bool(channel_profile and features and features.is_enabled(broadcaster_id, FeatureName.RAID_BOSSES)),
            "shop_available": shop_available,
            "gamble_available": gamble_available,
            "gamble_signed_in": actions_signed_in,
            "gamble_chance": (
                await runtime_bot.services.pets.gamble_win_chance(signed_in_user_id, channel_profile.points.gamble_win_chance)
                if actions_signed_in and getattr(runtime_bot.services, "pets", None) is not None
                else channel_profile.points.gamble_win_chance if gamble_available else None
            ),
            "gamble_result": gamble_result,
            "shop_signed_in": shop_signed_in,
            "shop_weapons": [(item, raid_config.weapon_names.display(item), raid_config.overclocked_weapon_cost if item in OVERCLOCKED_WEAPON_TYPES else raid_config.weapon_cost) for item in SHOP_WEAPONS] if shop_signed_in else [],
            "shop_recipes": [
                (
                    item, raid_config.weapon_names.display(item), raid_config.weapon_names.display(ingredient),
                    shop_inventory.get(ingredient, {}).get("quantity", 0),
                    raid_config.masterwork_crafting_cost if item.startswith(("masterwork_", "archmage_")) else raid_config.refined_crafting_cost,
                )
                for item, ingredient in CRAFTING_RECIPES.items()
            ] if shop_signed_in else [],
            "shop_sellable": [(item, RaidBossService.weapon_sale_value(item_id, raid_config)) for item_id, item in shop_inventory.items()],
            "shop_message": SHOP_RESULTS.get(request.query_params.get("result")) if shop_signed_in else None,
            "csrf_token": get_csrf_token(request) if is_owner else None,
            "viewer_activity": await verified_activity(request, runtime_bot.services, profile, signed_in_user_id) if is_owner else None,
        },
        headers={"Cache-Control": "no-store"} if is_owner else None,
    )


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def landing_page(request: Request):
    is_authenticated = bool(request.session.get(CHANNEL_USER_ID_KEY))
    destination = "/channel" if is_authenticated else "/connect/twitch"
    dashboard_url = f"{settings.DASHBOARD_BASE_URL.rstrip('/')}{destination}"
    viewer_authenticated = viewer_user_id(request) is not None

    return templates.TemplateResponse(
        request=request,
        name="public/home.html",
        context={
            "dashboard_url": dashboard_url,
            "is_authenticated": is_authenticated,
            "viewer_url": "/me" if viewer_authenticated else "/me/connect",
            "viewer_authenticated": viewer_authenticated,
            "public_base_url": settings.PUBLIC_BASE_URL.rstrip("/"),
            "release_highlights": HOME_RELEASE_HIGHLIGHTS,
            "release_history_url": PUBLIC_RELEASE_HISTORY_URL
        }
    )


@router.get("/patch-notes", response_class=HTMLResponse)
async def public_patch_notes(request: Request):
    return templates.TemplateResponse(request=request, name="public/patch_notes.html", context={"patch_notes": await list_notes(get_db(), True), "public_base_url": settings.PUBLIC_BASE_URL.rstrip("/")})


@router.get("/patch-notes/{slug}", response_class=HTMLResponse)
async def public_patch_note(request: Request, slug: str):
    note = await get_note(get_db(), slug)
    if note is None or note["published_at"] is None: return templates.TemplateResponse(request=request, name="public/patch_notes.html", context={"patch_notes": await list_notes(get_db(), True), "note_not_found": True, "public_base_url": settings.PUBLIC_BASE_URL.rstrip("/")}, status_code=404)
    return templates.TemplateResponse(request=request, name="public/patch_note.html", context={"note": note, "body_html": render_markdown(note["body"]), "public_base_url": settings.PUBLIC_BASE_URL.rstrip("/")})


@router.get("/commands/{channel_name}", include_in_schema=False)
async def legacy_public_channel_commands(channel_name: str):
    return RedirectResponse(url=f"/help/{channel_name}", status_code=308)


@router.get("/help/{channel_name}", response_class=HTMLResponse)
async def public_channel_commands(request: Request, channel_name: str):
    runtime_bot = get_bot()

    if runtime_bot is None or runtime_bot.services is None:
        return templates.TemplateResponse(request=request, name="public/channel_commands_unavailable.html", context={"channel_name": channel_name}, status_code=503)

    services = runtime_bot.services
    broadcaster = next((item for item in services.broadcasters.get_broadcasters().values() if channel_name.lower() in {str(item.login or "").lower(), str(item.display_name or "").lower()}), None)

    if broadcaster is None:
        return templates.TemplateResponse(request=request, name="public/channel_commands_unavailable.html", context={"channel_name": channel_name, "not_found": True}, status_code=404)

    profile = get_active_profile(broadcaster.id)

    if profile is None:
        return templates.TemplateResponse(request=request, name="public/channel_commands_unavailable.html", context={"channel_name": channel_name, "not_found": True}, status_code=404)

    command_groups = build_enabled_command_help_groups(services.features, broadcaster.id, profile)

    return templates.TemplateResponse(
        request=request,
        name="public/channel_commands.html",
        context={
            "broadcaster": broadcaster,
            "community_login": broadcaster.login or broadcaster.id,
            "community_name": broadcaster.name or broadcaster.id,
            "community_image": broadcaster.profile_image_url,
            "community_page": "help",
            "community_boss_enabled": services.features.is_enabled(broadcaster.id, FeatureName.RAID_BOSSES),
            "command_groups": command_groups,
            "command_count": sum(len(group.commands) for group in command_groups),
            "public_base_url": settings.PUBLIC_BASE_URL.rstrip("/")
        }
    )



def find_public_broadcaster(services, channel_name: str):
    return next((item for item in services.broadcasters.get_broadcasters().values() if channel_name.lower() in {str(item.login or "").lower(), str(item.display_name or "").lower()}), None)


async def get_public_raid_state(services, broadcaster_id: str) -> dict[str, object]:
    metrics = await services.raid_bosses.get_dashboard_metrics(broadcaster_id)
    contributors = await services.raid_bosses.get_contributors(broadcaster_id) if metrics and metrics["status"] == "active" else []
    return {
        "metrics": metrics,
        "contributors": [
            {"rank": rank, "username": username, "damage": damage}
            for rank, (username, damage) in enumerate(contributors, start=1)
        ]
    }


@router.get("/api/raid/{channel_name}", response_class=JSONResponse)
async def public_raid_state(channel_name: str):
    runtime_bot = get_bot()

    if runtime_bot is None or runtime_bot.services is None:
        return JSONResponse({"detail": "Bot runtime unavailable."}, status_code=503)

    services = runtime_bot.services
    broadcaster = find_public_broadcaster(services, channel_name)

    if broadcaster is None:
        return JSONResponse({"detail": "Channel not found."}, status_code=404)

    profile = get_active_profile(broadcaster.id)

    if profile is None or not services.features.is_enabled(broadcaster.id, FeatureName.RAID_BOSSES):
        return JSONResponse({"detail": "Raid bosses are not enabled for this channel."}, status_code=404)

    return JSONResponse(await get_public_raid_state(services, broadcaster.id))


@router.get("/raid/{channel_name}", response_class=HTMLResponse)
async def public_channel_raid_page(request: Request, channel_name: str):
    runtime_bot = get_bot()

    if runtime_bot is None or runtime_bot.services is None:
        return templates.TemplateResponse(request=request, name="public/channel_commands_unavailable.html", context={"channel_name": channel_name}, status_code=503)

    services = runtime_bot.services
    broadcaster = find_public_broadcaster(services, channel_name)

    if broadcaster is None:
        return templates.TemplateResponse(request=request, name="public/channel_commands_unavailable.html", context={"channel_name": channel_name, "not_found": True}, status_code=404)

    profile = get_active_profile(broadcaster.id)

    if profile is None or not services.features.is_enabled(broadcaster.id, FeatureName.RAID_BOSSES):
        return templates.TemplateResponse(request=request, name="public/channel_commands_unavailable.html", context={"channel_name": channel_name, "not_found": True}, status_code=404)

    config = profile.raid_bosses
    raid_state = await get_public_raid_state(services, broadcaster.id)
    if request.query_params.get("panel") == "encounter":
        return templates.TemplateResponse(
            request=request, name="public/_raid_encounter.html",
            context={"raid_metrics": raid_state["metrics"], "raid_contributors": raid_state["contributors"]},
            headers={"Cache-Control": "no-store"},
        )
    recent_events = await services.raid_bosses.get_recent_events(broadcaster.id)
    shop_items = (
        {"name": config.weapon_names.basic_sword, "item_id": "sword", "type": "Melee", "cost": config.weapon_cost},
        {"name": config.weapon_names.basic_bow, "item_id": "bow", "type": "Ranged", "cost": config.weapon_cost},
        {"name": config.weapon_names.apprentice_tome, "item_id": "tome", "type": "Magic", "cost": config.weapon_cost}
    )
    weapon_prices = [
        (tier, acquisition, RaidBossService.weapon_sale_value(weapon, config),
         RaidBossService.weapon_repair_cost(weapon, config))
        for tier, weapon, acquisition in (
            ("Basic", "basic_sword", f"{config.weapon_cost:,}"),
            ("Refined", "refined_sword", f"2 matching Basic + {config.refined_crafting_cost:,}"),
            ("Masterwork", "masterwork_sword", f"2 matching Refined + {config.masterwork_crafting_cost:,}"),
            ("Overclocked", "overclocked_sword", f"{config.overclocked_weapon_cost:,}"),
            ("Mythical", "mythical_blade", "Boss drop"),
            ("Blessed Unique", "heavens_judgement", "Boss drop"),
        )
    ]
    raid_commands = (
        {"syntax": "!raid", "description": "Show the current encounter status."},
        {"syntax": "!raid attack", "description": "Attack once during the current stream."},
        {"syntax": "!raid help", "description": "Open this complete raid guide."},
        {"syntax": "!raid shop", "description": "Show Basic weapons and the Power Potion in chat."},
        {"syntax": "!raid buy <item>", "description": "Purchase a weapon or consumable with loyalty points."},
        {"syntax": "!raid craft <sword|bow|tome>", "description": "Craft the highest available next tier using two matching weapons and the crafting fee."},
        {"syntax": "!raid sell <item>", "description": "Sell one eligible weapon or unused personal consumable for half its value."},
        {"syntax": "!raid inventory", "description": "View your weapons, equipped item, durability, and potion attacks."},
        {"syntax": "!raid equip <weapon>", "description": "Equip an owned weapon."},
        {"syntax": "!raid unequip", "description": "Remove your equipped weapon and return to base attack damage."},
        {"syntax": "!raid repair <weapon>", "description": "Restore an owned weapon to full durability."},
        {"syntax": "!raid leaderboard", "description": "Show the leading contributors in chat."},
        {"syntax": "!raid loot", "description": "Show your rewards from the most recently completed raid."}
    )

    return templates.TemplateResponse(
        request=request,
        name="public/channel_raid.html",
        context={
            "broadcaster": broadcaster,
            "config": config,
            "community_login": broadcaster.login or broadcaster.id,
            "community_name": broadcaster.name or broadcaster.id,
            "community_image": broadcaster.profile_image_url,
            "community_page": "raid",
            "community_boss_enabled": True,
            "raid_metrics": raid_state["metrics"],
            "raid_contributors": raid_state["contributors"],
            "recent_events": recent_events,
            "shop_items": shop_items,
            "weapon_prices": weapon_prices,
            "raid_commands": raid_commands,
            "public_base_url": settings.PUBLIC_BASE_URL.rstrip("/")
        }
    )
