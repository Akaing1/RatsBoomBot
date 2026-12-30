import asyncio
import json
import time
from datetime import UTC, datetime, timedelta

from bot.services.channels.live_chat import message_matches_view, normalize_chat_view


def clear_stale_chat_on_refresh(service, broadcaster, *, now=None):
    """Clear stale Twitch history without interrupting an attached YouTube chat."""
    offline_since = getattr(broadcaster, "offline_since", None)
    if getattr(broadcaster, "is_live", False) or offline_since is None:
        return False
    if (now or datetime.now(UTC)) - offline_since < timedelta(hours=1):
        return False
    channel = str(broadcaster.id)
    # Twitch offline_since says nothing about an independently live YouTube stream.
    # An attached chat may temporarily be reconnecting rather than receiving.
    platform = "twitch" if service.active_youtube_chat_ids.get(channel) else "both"
    service.clear_chat(channel, platform=platform)
    return True


async def stream_chat_events(request, service, broadcaster_id: str, view: str, *, mirror_preferences=False,
                             include_dashboard_notices=False, notice_settings_root=None):
    broadcaster_id = str(broadcaster_id)
    view = normalize_chat_view(view)
    check_access = getattr(getattr(request, "state", None), "check_channel_access", None)
    if check_access:
        await check_access()
    queue = service.subscribe(broadcaster_id)

    try:
        yield "retry: 2000\n\n"

        youtube_state = None
        def youtube_event():
            nonlocal youtube_state
            get_state = getattr(service, "get_youtube_delivery_state", None)
            if not get_state:
                return None
            current = get_state(broadcaster_id)
            if current == youtube_state or (youtube_state is None and not current["linked"]):
                return None
            youtube_state = current
            return f"event: youtube-status\ndata: {json.dumps(current)}\n\n"

        participants_snapshot = None
        roster_checked = 0
        async def participant_event():
            nonlocal participants_snapshot, roster_checked
            fetch = getattr(service, "shared_chat_participants", None)
            if mirror_preferences or view == "commands" or not fetch or time.monotonic() - roster_checked < 30:
                return None
            roster_checked = time.monotonic()
            current = await fetch(broadcaster_id)
            active = getattr(service, "shared_chat_active", {}).get(broadcaster_id, bool(current))
            host = getattr(service, "shared_chat_hosts", {}).get(broadcaster_id)
            snapshot = current, active, host
            if snapshot == participants_snapshot:
                return None
            participants_snapshot = snapshot
            return f"event: chat-participants\ndata: {json.dumps(current)}\n\n"

        event = await participant_event()
        if event:
            yield event

        if mirror_preferences:
            preferences = service.get_chat_preferences(broadcaster_id)
            yield f"event: chat-preferences\ndata: {json.dumps(preferences)}\n\n"

        for message in service.history(broadcaster_id, view):
            yield f"data: {json.dumps(message, separators=(',', ':'))}\n\n"

        yield "event: history-complete\ndata: {}\n\n"

        while not await request.is_disconnected():
            if check_access:
                try:
                    await check_access()
                except Exception:
                    yield "event: access-revoked\ndata: {}\n\n"
                    return
            event = youtube_event()
            if event:
                yield event
            event = await participant_event()
            if event:
                yield event
            if mirror_preferences:
                current_preferences = service.get_chat_preferences(broadcaster_id)
                if preferences != current_preferences:
                    preferences = current_preferences
                    yield f"event: chat-preferences\ndata: {json.dumps(preferences)}\n\n"
            try:
                message = await asyncio.wait_for(queue.get(), timeout=15)
            except TimeoutError:
                yield ": keep-alive\n\n"
                continue

            if check_access:
                try:
                    await check_access()
                except Exception:
                    yield "event: access-revoked\ndata: {}\n\n"
                    return
            if isinstance(message, dict):
                event_type = message.get("event")
                if event_type == "chat-clear":
                    yield f"event: chat-clear\ndata: {json.dumps(message, separators=(',', ':'))}\n\n"
                elif event_type == "dashboard-chat-notice" and include_dashboard_notices and view == "both":
                    notice = {"message": message["message"]}
                    if notice_settings_root:
                        notice["action"] = {"label": "Settings", "url": notice_settings_root + message["settings_path"]}
                    yield f"event: dashboard-chat-notice\ndata: {json.dumps(notice, separators=(',', ':'))}\n\n"
            elif message_matches_view(message, view):
                yield f"data: {json.dumps(message.as_dict(), separators=(',', ':'))}\n\n"
    finally:
        service.unsubscribe(broadcaster_id, queue)
