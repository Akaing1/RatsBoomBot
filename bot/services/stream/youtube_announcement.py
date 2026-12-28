"""Offline adapter for a fresh, quota-authorized liveBroadcasts.list result.

No listener or API requests. The discovery caller must supply a synchronous
generation guard covering the enabled discovery session and broadcast.
"""
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from config.settings import settings


@dataclass(frozen=True)
class LiveBinding:
    broadcaster_id: str
    channel_id: str
    connected_at: str


async def verified_live(sender, services, link, item, *, is_current):
    def enabled():
        return settings.DISCORD_MEDIA_ENABLED and is_current()

    if (not isinstance(link.channel_id, str) or not link.connected_at or not isinstance(item, dict) or not enabled()
            or not re.fullmatch(r"UC[\w-]{22}", link.channel_id, re.ASCII)):
        return
    snippet, status = item.get("snippet"), item.get("status")
    video = item.get("id")
    if (not isinstance(snippet, dict) or not isinstance(status, dict)
            or not isinstance(video, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video)
            or snippet.get("channelId") != link.channel_id
            or status.get("lifeCycleStatus") != "live" or status.get("privacyStatus") != "public"
            or "actualEndTime" in snippet):
        return
    try:
        started = datetime.fromisoformat(snippet["actualStartTime"])
        connected = datetime.fromisoformat(link.connected_at)
        if not connected <= started <= datetime.now(UTC):
            return
    except (KeyError, ValueError, TypeError):
        return
    owner = services.broadcasters.get_broadcasters().get(link.broadcaster_id)
    if owner is None:
        return
    await sender._media(services, link.broadcaster_id, "youtube_live",
                        [(video, getattr(owner, "login", None) or "Streamer", snippet.get("title"))],
                        "https://www.youtube.com/watch?v=", link=link, is_current=enabled)
