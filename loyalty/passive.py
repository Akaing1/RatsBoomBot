import asyncio
import logging
import time

from twitchio.exceptions import HTTPException

from bot.profiles import FeatureName, get_active_profile
from config.settings import settings
from storage import recap_events
from storage.transactions import immediate_transaction

LOGGER = logging.getLogger("RatBoomBot")


class PassivePointsService:
    POINTS_PER_INTERVAL = 15
    INTERVAL_SECONDS = 120
    PERMISSION_RETRY_SECONDS = 900

    def __init__(self, bot, db, points, chat_identity, features):
        self.bot = bot
        self.db = db
        self.points = points
        self.chat_identity = chat_identity
        self.features = features
        self._lifecycle_lock = asyncio.Lock()
        self.tasks: dict[str, asyncio.Task] = {}
        self.permission_retry_at: dict[str, float] = {}

    async def setup(self) -> None:
        async with self.db.acquire() as connection:
            await connection.execute(
                """
                CREATE TABLE IF NOT EXISTS passive_point_payouts (
                    broadcaster_id TEXT NOT NULL,
                    stream_id TEXT NOT NULL,
                    interval_started_at INTEGER NOT NULL,
                    user_id TEXT NOT NULL,
                    points INTEGER NOT NULL,
                    awarded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (broadcaster_id, stream_id, interval_started_at, user_id)
                )
                """
            )

        LOGGER.info("[Passive Points] Passive earning storage is ready.")

    async def start_for_stream(self, broadcaster_id: str, stream_id: str) -> None:
        broadcaster_id = str(broadcaster_id)
        # Recap I/O yields before publication. Serialize starts with offline and
        # shutdown so no worker can be overwritten or published after a stop.
        async with self._lifecycle_lock:
            await self._stop_worker(broadcaster_id)
            await self._start_worker(broadcaster_id, stream_id)

    async def _start_worker(self, broadcaster_id: str, stream_id: str) -> None:
        self.permission_retry_at.pop(broadcaster_id, None)
        try:
            async with self.db.acquire() as connection:
                if await recap_events.enabled(connection):
                    await connection.execute("""
                        INSERT INTO recap_streams(broadcaster_id,stream_id) VALUES (?,?)
                        ON CONFLICT DO NOTHING
                    """, (broadcaster_id, stream_id))
        except Exception:
            LOGGER.exception("[Recap] Could not record stream start for %s.", broadcaster_id)
        self.tasks[broadcaster_id] = asyncio.create_task(
            self._run(broadcaster_id, str(stream_id)),
            name=f"passive-points-{broadcaster_id}"
        )
        LOGGER.info(
            "[Passive Points] Started passive earnings for broadcaster %s.",
            broadcaster_id,
            extra={"broadcaster_id": broadcaster_id, "category": "POINTS"}
        )

    async def stop_for_stream(self, broadcaster_id: str) -> None:
        async with self._lifecycle_lock:
            await self._stop_worker(str(broadcaster_id))

    async def _stop_worker(self, broadcaster_id: str) -> None:
        task = self.tasks.pop(broadcaster_id, None)

        if task is None:
            return

        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def stop(self) -> None:
        async with self._lifecycle_lock:
            tasks = tuple(self.tasks.values())
            self.tasks.clear()

            for task in tasks:
                task.cancel()

            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, broadcaster_id: str, stream_id: str) -> None:
        while True:
            await asyncio.sleep(self.INTERVAL_SECONDS)

            if time.monotonic() < self.permission_retry_at.get(broadcaster_id, 0):
                continue

            try:
                await self.award_interval(broadcaster_id, stream_id)
                if self.permission_retry_at.pop(broadcaster_id, None) is not None:
                    LOGGER.info("[Passive Points] Chatter access restored for broadcaster %s.", broadcaster_id)
            except asyncio.CancelledError:
                raise
            except HTTPException as error:
                if error.status != 403:
                    LOGGER.exception("[Passive Points] Failed to award a passive interval for broadcaster %s.", broadcaster_id)
                    continue
                self.permission_retry_at[broadcaster_id] = time.monotonic() + self.PERMISSION_RETRY_SECONDS
                LOGGER.warning(
                    "[Passive Points] Chat identity %s cannot view chatters for broadcaster %s. "
                    "Grant that account moderator access; passive points will retry in %d minutes.",
                    self.chat_identity.sender_id(broadcaster_id), broadcaster_id,
                    self.PERMISSION_RETRY_SECONDS // 60,
                    extra={"broadcaster_id": broadcaster_id, "category": "POINTS"}
                )
            except Exception:
                LOGGER.exception(
                    "[Passive Points] Failed to award a passive interval for broadcaster %s.",
                    broadcaster_id,
                    extra={"broadcaster_id": broadcaster_id, "category": "POINTS"}
                )

    async def award_interval(
        self,
        broadcaster_id: str,
        stream_id: str,
        *,
        interval_started_at: int | None = None
    ) -> int:
        broadcaster_id = str(broadcaster_id)
        profile = get_active_profile(broadcaster_id)

        if profile is None or not self.features.is_enabled(broadcaster_id, FeatureName.POINTS):
            return 0

        moderator_id = str(self.chat_identity.sender_id(broadcaster_id))
        broadcaster = self.bot.create_partialuser(broadcaster_id)
        chatters = await broadcaster.fetch_chatters(moderator=moderator_id, first=1000, max_results=None)
        excluded_ids = {str(self.bot.bot_id)}
        eligible = []

        async for chatter in chatters.users:
            user_id = str(chatter.id)
            username = str(chatter.name)

            if (
                user_id in excluded_ids
                or self.chat_identity.is_custom_bot(user_id)
                or username.lower() in settings.IGNORED_USERS
            ):
                continue

            eligible.append((user_id, username))

        if not eligible:
            return 0

        window = interval_started_at
        if window is None:
            window = int(time.time()) // self.INTERVAL_SECONDS * self.INTERVAL_SECONDS

        awarded = 0

        async with self.db.acquire() as connection:
            broadcasters = getattr(getattr(self.bot, "services", None), "broadcasters", None)
            if broadcasters is not None:
                category = broadcasters.current_category(broadcaster_id, str(stream_id))
                if category:
                    await connection.execute("""
                        INSERT INTO recap_categories VALUES (?,?,?,?) ON CONFLICT DO NOTHING
                    """, (broadcaster_id, stream_id, window, category))
            for user_id, username in eligible:
                async with immediate_transaction(connection):
                    payout_key = (broadcaster_id, str(stream_id), int(window), user_id)
                    if await connection.fetchone("""
                        SELECT 1 FROM passive_point_payouts WHERE broadcaster_id = ?
                        AND stream_id = ? AND interval_started_at = ? AND user_id = ?
                    """, payout_key):
                        continue
                    apply_earned_bonus = getattr(self.points, "apply_earned_bonus", None)
                    awarded_points = (
                        await apply_earned_bonus(broadcaster_id, user_id, self.POINTS_PER_INTERVAL, connection)
                        if callable(apply_earned_bonus)
                        else self.POINTS_PER_INTERVAL
                    )
                    await connection.execute(
                        """
                        INSERT INTO passive_point_payouts (
                            broadcaster_id, stream_id, interval_started_at, user_id, points
                        )
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (*payout_key, awarded_points)
                    )

                    await connection.execute(
                        """
                        INSERT INTO viewers (broadcaster_id, user_id, username, points, messages)
                        VALUES (?, ?, ?, ?, 0)
                        ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET
                            username = excluded.username,
                            points = points + excluded.points
                        """,
                        (broadcaster_id, user_id, username, awarded_points)
                    )

                    if self.points.chatter_stats is not None:
                        await self.points.chatter_stats.record_points_earned(
                            broadcaster_id,
                            user_id,
                            awarded_points,
                            connection
                        )

                    if self.points.pets is not None:
                        await self.points.pets.award_watch_xp(user_id, int(window), connection)

                    awarded += 1

        if awarded:
            LOGGER.info(
                "[Passive Points] Awarded %d points to %d connected chatter(s).",
                self.POINTS_PER_INTERVAL,
                awarded,
                extra={"broadcaster_id": broadcaster_id, "category": "POINTS"}
            )

        return awarded
