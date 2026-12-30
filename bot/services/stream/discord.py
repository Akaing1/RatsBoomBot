"""Opt-in incoming webhooks. Never log raw routes, response bodies or HTTP exceptions."""

import asyncio
import json
import logging
import math
import re
import time
from dataclasses import dataclass, field

import aiohttp

LOGGER = logging.getLogger("RatBoomBot")
# No environment override. Managed broadcaster consent is a separate release.
DEFAULT_ROUTES = "[]"
ID = re.compile(r"[1-9][0-9]{0,19}")
WEBHOOK = re.compile(r"https://discord\.com/api/(?:v10/)?webhooks/([1-9][0-9]{0,19})/([a-zA-Z0-9_-]+)")
KEY = "broadcaster_id=? AND stream_id=? AND guild_id=? AND channel_id=?"


@dataclass(frozen=True)
class Route:
    guild_id: str
    channel_id: str
    url: str = field(repr=False)
    destination: int | None = None
    revision: int = 0
    content: str | None = None


def parse_routes(raw: str) -> dict[str, list[Route]]:
    routes = {}
    seen = set()
    try:
        entries = json.loads(raw)
        if not isinstance(entries, list):
            raise ValueError
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"broadcaster_id", "guild_id", "channel_id", "webhook"}:
                raise ValueError
            key = entry["broadcaster_id"], entry["guild_id"], entry["channel_id"]
            match = WEBHOOK.fullmatch(entry["webhook"])
            if not match or not all(ID.fullmatch(value) for value in key) or key in seen:
                raise ValueError
            seen.add(key)
            broadcaster, guild, channel = key
            url = f"https://discord.com/api/v10/webhooks/{match[1]}/{match[2]}"
            routes.setdefault(broadcaster, []).append(Route(guild, channel, url))
    except (ValueError, TypeError, RecursionError):
        LOGGER.warning("[Discord] Invalid stream routes. Stream notifications disabled.")
        return {}
    return routes


def retry_delay(response, body):
    # Never round a fractional delay down or retry earlier than either hint.
    hints = (response.headers.get("Retry-After"), body.get("retry_after"))
    try:
        delays = [float(value) for value in hints if value is not None]
        if delays and all(math.isfinite(delay) and delay >= 0 for delay in delays):
            return max(delays)
    except (TypeError, ValueError, OverflowError):
        pass
    return 2.0


class DiscordStreams:
    def __init__(self, raw: str | None = None):
        self.routes = parse_routes(DEFAULT_ROUTES if raw is None else raw)
        # Serialize this small sender, conservatively applying global and route limits alike.
        self.lock = asyncio.Lock()
        self.resume_at = 0.0
        self.invalid_urls = set()

    async def managed(self, db, broadcaster, login, user):
        from config.settings import settings
        if not settings.DISCORD_WEBHOOK_KEY:
            return []
        from bot.services.stream.discord_settings import hook_url, render

        async with db.acquire() as connection:
            rows = await connection.fetchall(
                "SELECT * FROM discord_destinations WHERE broadcaster_id=? AND revoking=0", (broadcaster,)
            )
        routes = []
        info = None
        fetched = False
        for row in rows:
            try:
                event = json.loads(row["events"])["stream"]
                if not event["enabled"]:
                    continue
                if not fetched and any(token in event["template"] for token in ("{title}", "{category}")):
                    fetched = True
                    try:
                        async with asyncio.timeout(5):
                            info = await user.fetch_channel_info()
                    except Exception:
                        pass
                content = render("stream", event["template"], streamer=login, title=getattr(info, "title", None),
                                 category=getattr(info, "game_name", None), url=f"https://www.twitch.tv/{login}")
                routes.append(Route(row["guild_id"], row["channel_id"], hook_url(row),
                                    row["id"], row["revision"], content))
            except Exception:
                LOGGER.warning("[Discord] Cannot prepare destination %s.", row["id"])
        return routes

    async def online(self, db, broadcaster: str, stream: str, login: str, user=None) -> None:
        if not ID.fullmatch(stream) or not re.fullmatch(r"[a-zA-Z0-9_]{1,25}", login):
            return
        routes = list(self.routes.get(broadcaster, ()))
        if db is not None:
            try:
                routes.extend(await self.managed(db, broadcaster, login, user))
            except Exception:
                LOGGER.warning("[Discord] Managed routes unavailable.")
        for route in routes:
            try:
                async with self.lock:
                    if route.url in self.invalid_urls:
                        continue
                    await self._deliver(db, route, (broadcaster, stream, route.guild_id, route.channel_id), login)
            except Exception:
                LOGGER.warning("[Discord] Stream notification failed for channel %s.", route.channel_id)

    async def verified_uploads(self, services, link, now, batch, response, *, is_current=None, routes=None):
        """Staging only. Caller owns subscription validity and videos.list verification."""
        from bot.services.channels.youtube_websub import verified_candidates
        deadline = time.monotonic() + (link.expires_at - now).total_seconds()
        candidates = verified_candidates(link, now, batch, response)
        if not link.connected_at or not candidates:
            return
        # Freeze verified metadata and opted-in destinations before the first delivery.
        uploads = [(item["id"], item["snippet"].get("channelTitle") or "Streamer",
                    item["snippet"].get("title")) for item in response["items"] if item["id"] in candidates]
        await self._media(services, link.broadcaster_id, "upload", uploads,
                          "https://www.youtube.com/watch?v=", link, deadline, is_current, routes)

    async def published_clip(self, services, owner, clip, *, command_id=None, routes=None, is_current=None):
        """Accept a completed Get Clips result, never a create request or edit link."""
        from config.settings import settings
        creator = clip.get("creator_id")
        bot = settings.BOT_ID
        if not all(isinstance(value, str) and ID.fullmatch(value) for value in (creator, bot)):
            return
        slug = clip.get("id")
        # !clip uses the broadcaster token. Only the matching Create Clip receipt
        # distinguishes that result from an independently created owner clip.
        if command_id is not None:
            if command_id != slug or creator not in (owner, bot):
                return
            kind = "clip"
        elif creator == owner:
            return
        else:
            kind = "clip" if creator == bot else "viewer_clip"
        if not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
            return
        base = "https://clips.twitch.tv/"
        if clip.get("broadcaster_id") == owner and clip.get("url") == base + slug:
            # A command-generated Twitch title can contain the requester's login.
            title = "Stream highlight" if kind == "clip" else clip.get("title")
            guards = {}
            if routes is not None:
                if kind != "viewer_clip":
                    return
                guards = {"routes": routes, "is_current": is_current}
            await self._media(services, owner, kind,
                              [(slug, clip.get("broadcaster_name") or "Streamer", title)], base, **guards)

    async def _media(self, services, owner, kind, items, base, link=None, deadline=None, is_current=None, routes=None):
        from config.settings import settings
        from bot.services.stream.discord_settings import hook_url, render

        if not settings.DISCORD_MEDIA_ENABLED or not settings.DISCORD_WEBHOOK_KEY or not isinstance(owner, str) or not ID.fullmatch(owner):
            return
        broadcaster = services.broadcasters.get_broadcasters().get(owner)
        if broadcaster is None:
            return

        def active():
            return (settings.DISCORD_MEDIA_ENABLED and services.broadcasters.get_broadcasters().get(owner) is broadcaster
                    and (is_current is None or is_current())
                    and (deadline is None or time.monotonic() < deadline))

        db = services.db
        async with db.acquire() as connection:
            if link is not None and not await connection.fetchone(
                """SELECT 1 FROM youtube_chat_connections
                   WHERE broadcaster_id=? AND youtube_channel_id=? AND connected_at=?""",
                (owner, link.channel_id, link.connected_at),
            ):
                return
            rows = await connection.fetchall(
                "SELECT * FROM discord_destinations WHERE broadcaster_id=? AND revoking=0", (owner,))
        for row in rows:
            if routes is not None:
                identity = (row["id"], row["revision"], row["guild_id"], row["channel_id"])
                if kind == "viewer_clip":
                    identity += (row["webhook_id"],)
                if identity not in routes:
                    continue
            try:
                event = json.loads(row["events"]).get(kind, {})
                if event.get("enabled") is not True:
                    continue
                webhook = hook_url(row)
            except Exception:
                LOGGER.warning("[Discord] Cannot prepare destination %s.", row["id"])
                continue
            for identity, name, title in items:
                try:
                    content = render(kind, event["template"], streamer=name, title=title, url=base + identity)
                    route = Route(row["guild_id"], row["channel_id"], webhook,
                                  row["id"], row["revision"], content)
                    async with self.lock:
                        if webhook not in self.invalid_urls and active():
                            # Creator categorization affects consent, never the identity of a clip.
                            namespace = "clip" if kind == "viewer_clip" else kind
                            key = (owner, f"{namespace}:{identity}", route.guild_id, route.channel_id)
                            await self._deliver(db, route, key, name, active=active, link=link, snapshot=row)
                except Exception:
                    LOGGER.warning("[Discord] Cannot deliver %s to destination %s.", kind, row["id"])

    async def _ready(self):
        delay = self.resume_at - time.monotonic()
        if delay > 30:
            return False
        if delay > 0:
            await asyncio.sleep(delay)
        return True

    async def _deliver(self, db, route, key, login, *, active=None, link=None, snapshot=None):
        # Use identical conditions before each lookup and in the atomic send claim.
        checks = []
        bindings = ()
        if route.destination is not None:
            where = "broadcaster_id=? AND id=? AND revision=? AND revoking=0"
            bindings = (key[0], route.destination, route.revision)
            if snapshot is not None:
                where += " AND guild_id=? AND channel_id=? AND webhook_id=? AND credential=? AND events=?"
                bindings += (route.guild_id, route.channel_id, snapshot["webhook_id"],
                             snapshot["credential"], snapshot["events"])
            checks.append(f"EXISTS (SELECT 1 FROM discord_destinations WHERE {where})")
        if link is not None:
            checks.append("""EXISTS (SELECT 1 FROM youtube_chat_connections
                             WHERE broadcaster_id=? AND youtube_channel_id=? AND connected_at=?)""")
            bindings += (key[0], link.channel_id, link.connected_at)
        guard = " WHERE " + " AND ".join(checks) if checks else ""
        async with db.acquire() as connection:
            if await connection.fetchone(f"SELECT 1 FROM discord_stream_posts WHERE {KEY}", key):
                return

        payload = {"content": route.content or f"{login} is live! https://www.twitch.tv/{login}", "allowed_mentions": {"parse": []}}
        if key[1].startswith("clip:"):
            payload["flags"] = 4  # SUPPRESS_EMBEDS prevents a Twitch title preview.
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
            for attempt in range(3):
                if not await self._ready():
                    break
                if active is not None and not active():
                    return
                if guard:
                    async with db.acquire() as connection:
                        if not await connection.fetchone("SELECT 1" + guard, bindings):
                            return
                try:
                    status, data = await self._request(session, route.url)
                except (aiohttp.ClientError, TimeoutError, ValueError):
                    status, data = 503, {}
                if status == 429:
                    continue
                if status >= 500 and attempt < 2:
                    await asyncio.sleep(2 ** attempt)
                    continue
                if (status != 200 or data.get("type") != 1 or data.get("guild_id") != route.guild_id
                        or data.get("channel_id") != route.channel_id
                        or (snapshot is not None and data.get("id") != snapshot["webhook_id"])):
                    break

                if not await self._ready():
                    break
                # Claim immediately before POST. A cancellation, timeout or 5xx could
                # follow a successful send. Retain that claim rather than risk a duplicate.
                async with db.acquire() as connection:
                    claim = """INSERT OR IGNORE INTO discord_stream_posts
                               (broadcaster_id, stream_id, guild_id, channel_id) SELECT ?, ?, ?, ?"""
                    claimed = await connection.fetchone(claim + guard + " RETURNING stream_id", key + bindings)
                if not claimed:
                    return
                if active is not None and not active():
                    async with db.acquire() as connection:
                        await connection.execute(f"DELETE FROM discord_stream_posts WHERE {KEY}", key)
                    return
                try:
                    status, data = await self._request(session, route.url, payload)
                except aiohttp.ClientConnectorError:
                    # No connection was established, so the request did not reach Discord.
                    status, data = None, {}
                # Explicit rejections are safe to replay after correction. Leave
                # uncertain responses (timeouts, 5xx) claimed across restarts.
                if status in (None, 429) or (active is not None and status in (400, 401, 403, 404)):
                    async with db.acquire() as connection:
                        await connection.execute(f"DELETE FROM discord_stream_posts WHERE {KEY}", key)
                    if status not in (None, 429):
                        break
                    if status is None and attempt < 2:
                        await asyncio.sleep(2 ** attempt)
                    continue
                async with db.acquire() as connection:
                    message = data.get("id")
                    if status == 200 and isinstance(message, str) and ID.fullmatch(message):
                        await connection.execute(
                            f"UPDATE discord_stream_posts SET message_id=? WHERE {KEY}", (message, *key)
                        )
                        return
                break
        LOGGER.warning("[Discord] Stream notification unconfirmed for channel %s.", route.channel_id)

    async def _request(self, session, url, payload=None):
        if payload is None:
            request = session.get(url, allow_redirects=False)
        else:
            request = session.post(url, params={"wait": "true"}, json=payload, allow_redirects=False)
        async with request as response:
            if response.status in (401, 403, 404):
                self.invalid_urls.add(url)
            body = {}
            if response.status in (200, 429):
                try:
                    data = await response.json()
                    if isinstance(data, dict):
                        body = data
                except (aiohttp.ContentTypeError, ValueError):
                    pass
            if response.status == 429:
                self.resume_at = time.monotonic() + retry_delay(response, body)
            elif response.headers.get("X-RateLimit-Remaining") == "0":
                self.resume_at = time.monotonic() + retry_delay(response, {
                    "retry_after": response.headers.get("X-RateLimit-Reset-After")
                })
            return response.status, body
