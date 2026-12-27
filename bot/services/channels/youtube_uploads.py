"""Staged WebSub upload verifier. No listener, subscription or transport registration.

Use one trigger with the chat project's DiscoveryBudget. Enrollment must enable
budget_key(link) separately from live discovery. The trusted lookup returns the
current immutable subscription synchronously, or None on disconnect/revocation.
Only isolated fixtures install youtube_websub.INBOX_SCHEMA until rollout.
"""

import asyncio
from datetime import UTC, datetime

from bot.services.channels import youtube_websub as feed
from config.settings import settings
from storage.transactions import immediate_transaction


def budget_key(link: feed.Subscription) -> str:
    return f"upload:{link.broadcaster_id}:{link.channel_id}:{link.connected_at}"


class InvalidHint(ValueError):
    """Only invalid subscriber input maps to a client error."""


class UploadQuotaExceeded(Exception):
    """Transport signals a provider daily quota error rather than returning a page."""


class UploadTrigger:
    def __init__(self, services, discord, budget, lookup, videos_list, *, now=lambda: datetime.now(UTC)):
        self.services = services
        self.discord = discord
        self.budget = budget
        self.lookup = lookup
        self.videos_list = videos_list
        self.now = now
        self.lock = asyncio.Lock()

    async def notify(self, owner: str, body: bytes, signature: str) -> int:
        """Process only IDs in this signed hint. Return settled IDs, not message count.

        Invalid hints raise ValueError. Retry transport failures by replaying the
        original hint. Each videos_list(link, query) call must issue one request.
        """
        if not settings.DISCORD_MEDIA_ENABLED or not self.budget or not settings.DISCORD_WEBHOOK_KEY:
            return 0
        link = self.lookup(owner)
        broadcaster = self.services.broadcasters.get_broadcasters().get(owner)
        if not link or link.broadcaster_id != owner or not link.connected_at or broadcaster is None:
            return 0
        try:
            ids = feed.notification_ids(link, self.now(), body, signature)
        except ValueError:
            raise InvalidHint("Invalid upload hint") from None
        if not ids:
            return 0

        def current():
            return (settings.DISCORD_MEDIA_ENABLED and self.lookup(owner) == link
                    and self.services.broadcasters.get_broadcasters().get(owner) is broadcaster
                    and link.enabled_at <= self.now() < link.expires_at)

        async with self.lock:
            routes = await self._routes(link)
            if not routes or not current():
                return 0
            pending = await self._stage(link, ids)
            settled = 0
            for start in range(0, len(pending), 50):
                batch = pending[start:start + 50]
                if not current() or routes != await self._routes(link):
                    break
                permit = await asyncio.to_thread(self.budget.reserve, budget_key(link), "videos.list",
                                                 int(self.now().timestamp()), videos=batch)
                if not permit or not await asyncio.to_thread(self.budget.current, permit) or not current():
                    break
                try:
                    async with asyncio.timeout(10):
                        page = await self.videos_list(link, feed.videos_query(batch))
                except UploadQuotaExceeded:
                    await asyncio.to_thread(self.budget.quota_exceeded, int(self.now().timestamp()))
                    break
                if (not await asyncio.to_thread(self.budget.current, permit)
                        or routes != await self._routes(link) or not current()):
                    break
                now = self.now()
                candidates = feed.verified_candidates(link, now, batch, page)
                if candidates:
                    await self.discord.verified_uploads(self.services, link, now, batch, page, is_current=current)
                # Missing or unprocessed videos can become visible later. A live
                # broadcast is never an upload. Do not seal an unconfirmed send.
                broadcasts = {
                    item["id"] for item in page["items"] if "liveStreamingDetails" in item
                    and isinstance(item.get("snippet"), dict) and item["snippet"].get("channelId") == link.channel_id
                }
                settled += await self._settle(link, routes, candidates, broadcasts)
            return settled

    async def _routes(self, link):
        async with self.services.db.acquire() as db:
            rows = await db.fetchall("""
                SELECT d.id, d.revision, d.guild_id, d.channel_id FROM discord_destinations d
                JOIN youtube_chat_connections y ON y.broadcaster_id=d.broadcaster_id
                WHERE d.broadcaster_id=? AND y.youtube_channel_id=? AND y.connected_at=?
                  AND d.revoking=0 AND json_type(d.events, '$.upload.enabled')='true'
            """, (link.broadcaster_id, link.channel_id, link.connected_at))
        return {tuple(row) for row in rows}

    async def _stage(self, link, ids):
        # Scope retries to this authenticated hint, never drain another lease's queue.
        key = (link.broadcaster_id, link.channel_id)
        async with self.services.db.acquire() as db, immediate_transaction(db):
            await db.executemany("""
                INSERT OR IGNORE INTO youtube_upload_inbox (broadcaster_id, channel_id, video_id)
                VALUES (?, ?, ?)
            """, [(*key, video) for video in ids])
            marks = ",".join("?" for _ in ids)
            rows = await db.fetchall(f"""
                SELECT video_id FROM youtube_upload_inbox
                WHERE broadcaster_id=? AND channel_id=? AND completed=0 AND video_id IN ({marks})
                ORDER BY rowid
            """, (*key, *ids))
        return tuple(row[0] for row in rows)

    async def _settle(self, link, routes, candidates, done):
        targets = {(guild, channel) for _, _, guild, channel in routes}
        async with self.services.db.acquire() as db, immediate_transaction(db):
            for video in candidates:
                rows = await db.fetchall("""
                    SELECT guild_id, channel_id FROM discord_stream_posts
                    WHERE broadcaster_id=? AND stream_id=? AND message_id IS NOT NULL
                """, (link.broadcaster_id, "upload:" + video))
                if targets.issubset(tuple(row) for row in rows):
                    done.add(video)
            if done:
                await db.executemany("""
                    UPDATE youtube_upload_inbox SET completed=1
                    WHERE broadcaster_id=? AND channel_id=? AND video_id=?
                """, [(link.broadcaster_id, link.channel_id, video) for video in done])
        return len(done)
