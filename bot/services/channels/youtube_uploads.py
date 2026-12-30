"""Staged WebSub upload verifier. No listener, subscription or transport registration.

Use one trigger with the chat project's DiscoveryBudget. Enrollment must enable
budget_key(link) separately from live discovery. The trusted lookup returns the
current immutable subscription synchronously, or None on disconnect/revocation.
Migration 104 installs the inbox independently of transport activation.
"""

import asyncio
import hashlib
import json
import logging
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
    def __init__(self, services, discord, budget, lookup, videos_list, *, now=lambda: datetime.now(UTC),
                 sleep=asyncio.sleep):
        self.services = services
        self.discord = discord
        self.budget = budget
        self.lookup = lookup
        self.videos_list = videos_list
        self.now = now
        self.lock = asyncio.Lock()
        self._sleep = sleep
        self._worker = None
        self._lifecycle = asyncio.Lock()

    def _enabled(self):
        chat = getattr(self.services, "live_chat", None)
        return bool(getattr(self.services, "upload_trigger", self) is self
                    and not getattr(chat, "_youtube_budget_failed", False)
                    and getattr(chat, "discovery_budget", self.budget) is self.budget
                    and settings.DISCORD_MEDIA_ENABLED and settings.DISCORD_WEBHOOK_KEY
                    and self.budget and callable(self.lookup) and callable(self.videos_list)
                    and callable(getattr(self.discord, "verified_uploads", None))
                    and getattr(self.services, "db", None)
                    and callable(getattr(getattr(self.services, "broadcasters", None), "get_broadcaster", None)))

    async def start(self):
        async with self._lifecycle:
            if self._enabled() and (self._worker is None or self._worker.done()):
                self._worker = asyncio.create_task(self._run(), name="youtube-upload-retry")

    async def stop(self):
        async with self._lifecycle:
            if self._worker is not None:
                self._worker.cancel()
                await asyncio.gather(self._worker, return_exceptions=True)
                self._worker = None

    async def _run(self):
        while self._enabled():
            try:
                await self.retry_pending()
            except Exception:
                logging.getLogger("RatBoomBot").warning("[Discord] Upload retry tick deferred.")
            if self._enabled():
                await self._sleep(60)

    async def notify(self, owner: str, body: bytes, signature: str) -> int:
        """Process only IDs in this signed hint. Return settled IDs, not message count.

        Invalid hints raise ValueError. Retries use the same durable queue as signed replays. Each videos_list(link, query) call must issue one request.
        """
        if not self._enabled():
            return 0
        link = self.lookup(owner)
        broadcaster = self.services.broadcasters.get_broadcaster(owner)
        if not link or link.broadcaster_id != owner or not link.connected_at or broadcaster is None:
            return 0
        try:
            ids = feed.notification_ids(link, self.now(), body, signature)
        except ValueError:
            raise InvalidHint("Invalid upload hint") from None
        if not ids:
            return 0

        async with self.lock:
            return await self._process(link, broadcaster, ids)

    async def retry_pending(self):
        """One bounded tick. No task scheduled or callback registered by default."""
        if not self._enabled():
            return 0
        async with self.lock:
            now = int(self.now().timestamp())
            async with self.services.db.acquire() as db:
                rows = await db.fetchall("""
                    SELECT broadcaster_id, channel_id, binding, video_id FROM youtube_upload_inbox
                    WHERE completed=0 AND binding IS NOT NULL AND retry_at<=? AND retry_until>?
                    ORDER BY retry_at, rowid LIMIT 100
                """, (now, now))
            groups = {}
            for owner, channel, binding, video in rows:
                groups.setdefault((owner, channel, binding), []).append(video)
            settled = 0
            for (owner, channel, binding), ids in groups.items():
                if not self._enabled():
                    break
                try:
                    link = self.lookup(owner)
                    broadcaster = self.services.broadcasters.get_broadcaster(owner)
                    if (link and link.broadcaster_id == owner and link.channel_id == channel
                            and link.connected_at and broadcaster is not None
                            and link.enabled_at <= self.now() < link.expires_at):
                        settled += await self._process(link, broadcaster, ids, binding)
                except Exception:
                    logging.getLogger("RatBoomBot").warning("[Discord] Upload verification deferred.")
                # Defer obsolete bindings too, so inactive owners cannot starve the next page.
                async with self.services.db.acquire() as db:
                    await db.executemany("""
                        UPDATE youtube_upload_inbox SET retry_at=?
                        WHERE broadcaster_id=? AND channel_id=? AND binding=? AND video_id=? AND retry_at<=?
                    """, [(now + 3600, owner, channel, binding, video, now) for video in ids])
            return settled

    async def _process(self, link, broadcaster, ids, expected=None):
        owner = link.broadcaster_id

        def current():
            return (self._enabled() and self.lookup(owner) == link
                    and self.services.broadcasters.get_broadcaster(owner) is broadcaster
                    and link.enabled_at <= self.now() < link.expires_at)

        routes = await self._routes(link)
        if not routes or not current():
            return 0
        # Never transfer pending work across new consent, another lease or edited routes.
        binding = hashlib.sha256(json.dumps([
            link.connected_at, link.enabled_at.isoformat(), sorted(routes),
            hashlib.sha256(link.secret).hexdigest(),
        ]).encode()).hexdigest()
        if expected is not None and expected != binding:
            return 0
        pending = await self._claim(link, ids, binding, stage=expected is None)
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
                await self.discord.verified_uploads(self.services, link, now, batch, page, is_current=current, routes=routes)
            # Missing or unprocessed videos can become visible later. A live
            # broadcast is never an upload. Ambiguous POSTs stay claimed in the ledger.
            broadcasts = {
                item["id"] for item in page["items"] if "liveStreamingDetails" in item
                and isinstance(item.get("snippet"), dict) and item["snippet"].get("channelId") == link.channel_id
            }
            settled += await self._settle(link, routes, candidates, broadcasts, binding)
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

    async def _claim(self, link, ids, binding, *, stage):
        # A durable lease covers cancellation/process death. Discord's delivery
        # ledger remains authoritative if a POST outcome is unknown.
        key = (link.broadcaster_id, link.channel_id, binding)
        now = int(self.now().timestamp())
        async with self.services.db.acquire() as db, immediate_transaction(db):
            if stage:
                await db.executemany("""
                    INSERT OR IGNORE INTO youtube_upload_inbox (broadcaster_id, channel_id, binding, video_id, retry_until)
                    VALUES (?, ?, ?, ?, ?)
                """, [(*key, video, now + 48 * 3600) for video in ids])
            marks = ",".join("?" for _ in ids)
            rows = await db.fetchall(f"""
                UPDATE youtube_upload_inbox SET attempts=attempts+1, retry_at=?+MIN(3600, 60 << MIN(attempts,6))
                WHERE broadcaster_id=? AND channel_id=? AND binding=? AND completed=0
                  AND retry_at<=? AND retry_until>? AND video_id IN ({marks})
                RETURNING video_id
            """, (now, *key, now, now, *ids))
        claimed = {row[0] for row in rows}
        return tuple(video for video in ids if video in claimed)

    async def _settle(self, link, routes, candidates, done, binding):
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
                    WHERE broadcaster_id=? AND channel_id=? AND video_id=? AND binding=?
                """, [(link.broadcaster_id, link.channel_id, video, binding) for video in done])
        return len(done)
