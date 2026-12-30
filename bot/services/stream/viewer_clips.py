"""Unscheduled, one-owner Get Clips adapter. No transport or historical backfill."""

import asyncio
import logging
import re
import time
from datetime import UTC, datetime, timedelta

from bot.services.stream.discord import ID
from config.settings import settings


class ViewerClipTick:
    """Reuse one instance per owner. The injected lookup must issue at most one request."""

    def __init__(self, services, sender, owner, get_clips, *, now=lambda: datetime.now(UTC),
                 monotonic=time.monotonic):
        self.services, self.sender, self.owner = services, sender, owner
        self.get_clips, self.now, self.monotonic = get_clips, now, monotonic
        self._broadcaster = None
        self._since = {}
        self._continuation = None
        self._next = 0
        self._lock = asyncio.Lock()

    async def tick(self):
        if self._lock.locked():
            return
        async with self._lock:
            try:
                await self._sample()
            except Exception:
                logging.getLogger("RatBoomBot").warning("[Discord] Viewer clip check deferred.")

    async def _sample(self):
        owner, bot = self.owner, settings.BOT_ID
        if (not settings.DISCORD_MEDIA_ENABLED or not settings.DISCORD_WEBHOOK_KEY
                or not callable(self.get_clips) or not self.sender
                or not all(isinstance(v, str) and ID.fullmatch(v) for v in (owner, bot))):
            self._continuation = None
            self._since.clear()
            self._broadcaster = None
            return
        roster = self.services.broadcasters
        broadcaster = roster.get_broadcaster(owner)
        if self._broadcaster is not broadcaster:
            self._continuation = None
            self._since.clear()
            self._broadcaster = broadcaster
        if broadcaster is None:
            return

        def current():
            return (settings.DISCORD_MEDIA_ENABLED and bool(settings.DISCORD_WEBHOOK_KEY)
                    and settings.BOT_ID == bot and roster.get_broadcaster(owner) is broadcaster)

        if self.monotonic() < self._next:
            return
        async with self.services.db.acquire() as db:
            rows = await db.fetchall("""
                SELECT id, revision, guild_id, channel_id, webhook_id FROM discord_destinations
                WHERE broadcaster_id=? AND revoking=0 AND json_type(events,'$.viewer_clip.enabled')='true'
                ORDER BY id LIMIT 32
            """, (owner,))
        now = end = self.now()
        previous = self._since
        self._since = {tuple(row): self._since.get(tuple(row), end) for row in rows}
        continuation, self._continuation = self._continuation, None
        if not self._since or not current():
            return
        start = max(min(self._since.values()), end - timedelta(minutes=5))
        if start >= end:
            return
        # Spend the next normal tick on at most one extra page. Never reuse a
        # cursor for different consent, or keep chasing a busy window forever.
        query = {"broadcaster_id": owner, "first": 50}
        if continuation and previous == self._since and now - timedelta(minutes=2) <= continuation[1] < end:
            start, end, query["after"] = continuation
        query.update(started_at=start.isoformat(), ended_at=end.isoformat())
        self._next = self.monotonic() + 60
        async with asyncio.timeout(10):
            page = await self.get_clips(query)
        clips = page.get("data") if isinstance(page, dict) else None
        if not isinstance(clips, list) or len(clips) > 50:
            return
        pagination = page.get("pagination")
        cursor = pagination.get("cursor") if isinstance(pagination, dict) else None
        if cursor:
            if "after" not in query and isinstance(cursor, str) and len(cursor) <= 2048:
                self._continuation = (start, end, cursor)
            else:
                logging.getLogger("RatBoomBot").warning("[Discord] Viewer clip window truncated.")
        for clip in clips:
            if not current():
                return
            if not isinstance(clip, dict) or clip.get("broadcaster_id") != owner:
                continue
            creator, slug = clip.get("creator_id"), clip.get("id")
            if (not isinstance(creator, str) or not ID.fullmatch(creator) or creator in (bot, owner)
                    or not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", slug)
                    or clip.get("url") != "https://clips.twitch.tv/" + slug
                    or not isinstance(clip.get("created_at"), str)):
                continue
            try:
                created = datetime.fromisoformat(clip["created_at"])
                if not max(start, now - timedelta(minutes=5)) < created <= end:
                    continue
            except (ValueError, TypeError):
                continue
            routes = {key for key, since in self._since.items() if created > since}
            if routes:
                await self.sender.published_clip(self.services, owner, clip, routes=routes, is_current=current)
