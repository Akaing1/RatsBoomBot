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

    async def _ready(self):
        delay = self.resume_at - time.monotonic()
        if delay > 30:
            return False
        if delay > 0:
            await asyncio.sleep(delay)
        return True

    async def _deliver(self, db, route, key, login):
        async with db.acquire() as connection:
            if await connection.fetchone(f"SELECT 1 FROM discord_stream_posts WHERE {KEY}", key):
                return

        payload = {"content": route.content or f"{login} is live! https://www.twitch.tv/{login}", "allowed_mentions": {"parse": []}}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
            for attempt in range(3):
                if not await self._ready():
                    break
                if route.destination is not None:
                    async with db.acquire() as connection:
                        active = await connection.fetchone(
                            """SELECT 1 FROM discord_destinations
                               WHERE broadcaster_id=? AND id=? AND revision=? AND revoking=0""",
                            (key[0], route.destination, route.revision),
                        )
                    if not active:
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
                        or data.get("channel_id") != route.channel_id):
                    break

                if not await self._ready():
                    break
                # Claim immediately before POST. A cancellation, timeout or 5xx could
                # follow a successful send. Retain that claim rather than risk a duplicate.
                async with db.acquire() as connection:
                    claim = """INSERT OR IGNORE INTO discord_stream_posts
                               (broadcaster_id, stream_id, guild_id, channel_id) SELECT ?, ?, ?, ?"""
                    params = key
                    if route.destination is not None:
                        claim += """ WHERE EXISTS (SELECT 1 FROM discord_destinations
                                    WHERE broadcaster_id=? AND id=? AND revision=? AND revoking=0)"""
                        params += (key[0], route.destination, route.revision)
                    claimed = await connection.fetchone(claim + " RETURNING stream_id", params)
                if not claimed:
                    return
                try:
                    status, data = await self._request(session, route.url, payload)
                except aiohttp.ClientConnectorError:
                    # No connection was established, so the request did not reach Discord.
                    status, data = None, {}
                if status in (None, 429):
                    async with db.acquire() as connection:
                        await connection.execute(f"DELETE FROM discord_stream_posts WHERE {KEY}", key)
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
