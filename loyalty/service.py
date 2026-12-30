from storage import recap_events
import asyncio
from contextlib import nullcontext
import logging
import time
from weakref import WeakValueDictionary
from dataclasses import dataclass

from config.settings import settings
from pets.service import GambleBenefits
from storage.transactions import immediate_transaction

from bot.profiles import FeatureName, get_active_profile

LOGGER = logging.getLogger("RatBoomBot")


@dataclass
class PendingDuel:
    broadcaster_id: str
    challenger_id: str
    challenger_name: str
    opponent_id: str
    opponent_name: str
    amount: int
    expiration_seconds: int
    created_at: float


class PointsService:
    LEGACY_BROADCASTER_ID = "shared"
    BOT_USERNAME = "RatsBoomBot"

    def __init__(self, bot, db, chatter_stats=None, pets=None):
        self.bot = bot
        self.db = db
        self.chatter_stats = chatter_stats
        self.pets = pets
        self.cooldowns: dict[str, float] = {}
        self.message_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._max_cooldown = 60
        self._next_prune = 0
        self.pending_duels: dict[str, PendingDuel] = {}

    async def setup(self) -> None:
        LOGGER.info("[Points] Preparing points storage.")

        try:
            await self._migrate_viewers_table_if_needed()

            query = """
            CREATE TABLE IF NOT EXISTS viewers (
                broadcaster_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                username TEXT NOT NULL,
                points INTEGER NOT NULL DEFAULT 0,
                messages INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (broadcaster_id, user_id)
            )
            """

            async with self.db.acquire() as connection:
                await connection.execute(query)
                await connection.execute("""
                    CREATE TABLE IF NOT EXISTS viewer_gambling_totals (
                        broadcaster_id TEXT NOT NULL, user_id TEXT NOT NULL,
                        winnings INTEGER NOT NULL DEFAULT 0 CHECK(winnings >= 0),
                        losses INTEGER NOT NULL DEFAULT 0 CHECK(losses >= 0),
                        PRIMARY KEY (broadcaster_id, user_id)
                    )
                """)
                await connection.execute("""
                CREATE TABLE IF NOT EXISTS gambling_loss_totals (
                    broadcaster_id TEXT PRIMARY KEY,
                    points_lost INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """)
                await connection.execute("""
                CREATE TABLE IF NOT EXISTS point_reward_events (
                    broadcaster_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    points INTEGER NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (broadcaster_id, source, event_id)
                )
                """)
        except Exception:
            LOGGER.exception("[Points] Failed to prepare points storage.")
            raise

        LOGGER.info("[Points] Points storage ready.")

    async def _migrate_viewers_table_if_needed(self) -> None:
        async with self.db.acquire() as connection:
            table = await connection.fetchone(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                  AND name = 'viewers'
                """
            )

            if table is None:
                LOGGER.debug(
                    "[Points] No existing viewers table found. Migration is not required."
                )
                return

            columns = await connection.fetchall("PRAGMA table_info(viewers)")
            column_names = {column["name"] for column in columns}
            primary_key_columns = [
                column["name"]
                for column in sorted(columns, key=lambda column: column["pk"])
                if column["pk"]
            ]

            expected_columns = {
                "broadcaster_id",
                "user_id",
                "username",
                "points",
                "messages"
            }

            already_per_broadcaster = (
                column_names == expected_columns
                and primary_key_columns == ["broadcaster_id", "user_id"]
            )

            if already_per_broadcaster:
                LOGGER.debug(
                    "[Points] Viewers table already uses per-broadcaster balances."
                )
                return

            LOGGER.warning(
                "[Points] Migrating shared viewer balances to per-broadcaster storage under broadcaster %s.",
                self.LEGACY_BROADCASTER_ID
            )

            await connection.execute("DROP TABLE IF EXISTS viewers_legacy")
            await connection.execute("ALTER TABLE viewers RENAME TO viewers_legacy")

            await connection.execute(
                """
                CREATE TABLE viewers (
                    broadcaster_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    username TEXT NOT NULL,
                    points INTEGER NOT NULL DEFAULT 0,
                    messages INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (broadcaster_id, user_id)
                )
                """
            )

            await connection.execute(
                """
                INSERT INTO viewers (
                    broadcaster_id,
                    user_id,
                    username,
                    points,
                    messages
                )
                SELECT
                    ?,
                    user_id,
                    username,
                    points,
                    messages
                FROM viewers_legacy
                """,
                (self.LEGACY_BROADCASTER_ID,)
            )

        LOGGER.info("[Points] Legacy viewer balances migrated successfully.")

    def prune_expired(self, now=None):
        now = time.time() if now is None else now
        self._next_prune = now + 60
        cutoff = now - self._max_cooldown
        self.cooldowns = {key: stamp for key, stamp in self.cooldowns.items() if stamp > cutoff}
        for key, pending in list(self.pending_duels.items()):
            if now - pending.created_at > pending.expiration_seconds:
                del self.pending_duels[key]

    async def track_message(self, payload) -> None:
        broadcaster_id = str(payload.broadcaster.id)
        user_id = str(payload.chatter.id)
        username = payload.chatter.name
        username_key = username.lower()
        profile = get_active_profile(broadcaster_id)
        services = self.bot.services

        if profile is None:
            return

        if services is None:
            return

        if not services.features.is_enabled(broadcaster_id, FeatureName.POINTS):
            return

        if username_key in settings.IGNORED_USERS:
            LOGGER.debug(
                "[Points] Ignored message-point tracking for user %s in broadcaster %s.",
                username,
                broadcaster_id
            )
            return

        points_config = profile.points
        cooldown_key = self._user_key(broadcaster_id, user_id)
        message_lock = self.message_locks.setdefault(cooldown_key, asyncio.Lock())

        async with message_lock:
            now = time.time()
            self._max_cooldown = max(self._max_cooldown, points_config.message_cooldown_seconds)
            if now >= self._next_prune:
                self.prune_expired(now)
            last_message = self.cooldowns.get(cooldown_key, 0)

            if now - last_message < points_config.message_cooldown_seconds:
                return

            query = """
            INSERT INTO viewers (
                broadcaster_id,
                user_id,
                username,
                points,
                messages
            )
            VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET
                username = excluded.username,
                points = points + excluded.points,
                messages = messages + 1
            """

            try:
                async with self.db.acquire() as connection, immediate_transaction(connection):
                    awarded_points = await self.apply_earned_bonus(
                        broadcaster_id, user_id,
                        points_config.points_per_message,
                        connection
                    )
                    values = (broadcaster_id, user_id, username, awarded_points)
                    await connection.execute(query, values)

                    if self.chatter_stats is not None:
                        await self.chatter_stats.record_points_earned(broadcaster_id, user_id, awarded_points, connection)
            except Exception:
                LOGGER.exception(
                    "[Points] Failed to award message points to %s for broadcaster %s.",
                    username,
                    broadcaster_id
                )
                raise

            self.cooldowns[cooldown_key] = now

        LOGGER.debug(
            "[Points] Awarded %d message points to %s for broadcaster %s.",
            awarded_points,
            username,
            broadcaster_id
        )

    async def apply_earned_bonus(self, broadcaster_id: str, user_id: str, base_amount: int, connection) -> int:
        base_amount = int(base_amount)

        if base_amount <= 0 or self.pets is None:
            return base_amount

        bonus = await self.pets.loyalty_bonus(broadcaster_id, str(user_id), base_amount, connection)
        return base_amount + bonus

    async def get_points(self, broadcaster_id: str, user_id: str) -> int:
        broadcaster_id = str(broadcaster_id)
        user_id = str(user_id)

        query = """
        SELECT points
        FROM viewers
        WHERE broadcaster_id = ?
          AND user_id = ?
        """

        try:
            async with self.db.acquire() as connection:
                row = await connection.fetchone(query, (broadcaster_id, user_id))
        except Exception:
            LOGGER.exception(
                "[Points] Failed to load points for user %s in broadcaster %s.",
                user_id,
                broadcaster_id
            )
            raise

        if not row:
            return 0

        return int(row["points"])

    async def get_gambling_loss_total(self, broadcaster_id: str) -> int:
        async with self.db.acquire() as connection:
            row = await connection.fetchone("SELECT points_lost FROM gambling_loss_totals WHERE broadcaster_id = ?", (str(broadcaster_id),))

        return int(row["points_lost"]) if row else 0

    async def add_points(self, broadcaster_id: str, user_id: str, username: str, amount: int, earned: bool = True, *, connection=None) -> None:
        broadcaster_id = str(broadcaster_id)
        user_id = str(user_id)

        query = """
        INSERT INTO viewers (
            broadcaster_id,
            user_id,
            username,
            points,
            messages
        )
        VALUES (?, ?, ?, ?, 0)
        ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET
            username = excluded.username,
            points = points + excluded.points
        """

        try:
            # A caller supplying a connection owns its transaction (e.g. a redemption).
            own = connection is None
            async with (
                (self.db.acquire() if own else nullcontext(connection)) as connection,
                (immediate_transaction(connection) if own else nullcontext()),
            ):
                awarded_amount = await self.apply_earned_bonus(broadcaster_id, user_id, amount, connection) if earned else amount
                values = (broadcaster_id, user_id, username, awarded_amount)
                await connection.execute(query, values)

                if earned and self.chatter_stats is not None:
                    await self.chatter_stats.record_points_earned(broadcaster_id, user_id, awarded_amount, connection)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to add %d points to %s for broadcaster %s.",
                amount,
                username,
                broadcaster_id
            )
            raise

        LOGGER.info(
            "[Points] Added %d points to %s for broadcaster %s.",
            awarded_amount,
            username,
            broadcaster_id
        )


    async def add_points_once(self, broadcaster_id: str, user_id: str, username: str, amount: int, *, source: str, event_id: str, earned: bool = True) -> bool:
        broadcaster_id = str(broadcaster_id)
        user_id = str(user_id)

        if amount <= 0 or not source or not event_id:
            return False

        try:
            async with self.db.acquire() as connection, immediate_transaction(connection):
                # Claim under the writer lock before advancing fractional pet bonuses.
                if await connection.fetchone(
                    "SELECT 1 FROM point_reward_events WHERE broadcaster_id=? AND source=? AND event_id=?",
                    (broadcaster_id, source, event_id),
                ):
                    return False
                awarded_amount = await self.apply_earned_bonus(broadcaster_id, user_id, amount, connection) if earned else amount
                await connection.execute(
                    """
                    INSERT INTO point_reward_events (
                        broadcaster_id,
                        source,
                        event_id,
                        user_id,
                        points
                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (broadcaster_id, source, event_id, user_id, awarded_amount)
                )
                await connection.execute(
                    """
                    INSERT INTO viewers (broadcaster_id, user_id, username, points, messages)
                    VALUES (?, ?, ?, ?, 0)
                    ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET
                        username = excluded.username,
                        points = points + excluded.points
                    """,
                    (broadcaster_id, user_id, username, awarded_amount)
                )

                if earned and self.chatter_stats is not None:
                    await self.chatter_stats.record_points_earned(broadcaster_id, user_id, awarded_amount, connection)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to add a one-time %s reward of %d points to %s for broadcaster %s.",
                source,
                amount,
                username,
                broadcaster_id
            )
            raise

        LOGGER.info(
            "[Points] Added a one-time %s reward of %d points to %s for broadcaster %s.",
            source,
            awarded_amount,
            username,
            broadcaster_id
        )
        return True

    async def transfer_points(self, broadcaster_id: str, sender_id: str, recipient_id: str, recipient_name: str, amount: int, *, duel: bool = False) -> int | None:
        broadcaster_id = str(broadcaster_id)
        sender_id = str(sender_id)
        recipient_id = str(recipient_id)
        debit_query = """
        UPDATE viewers
        SET points = points - ?
        WHERE broadcaster_id = ?
          AND user_id = ?
          AND points >= ?
        """
        credit_query = """
        INSERT INTO viewers (broadcaster_id, user_id, username, points, messages)
        VALUES (?, ?, ?, ?, 0)
        ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET
            username = excluded.username,
            points = points + excluded.points
        """

        try:
            async with self.db.acquire() as connection, immediate_transaction(connection):
                if duel and not await connection.fetchone(
                    "SELECT 1 FROM viewers WHERE broadcaster_id = ? AND user_id = ? AND points >= ?",
                    (broadcaster_id, recipient_id, amount),
                ):
                    return None
                await connection.execute(debit_query, (amount, broadcaster_id, sender_id, amount))
                changed = await connection.fetchone("SELECT changes() AS count")

                if int(changed["count"]) == 0:
                    return None

                await connection.execute(credit_query, (broadcaster_id, recipient_id, recipient_name, amount))
                # Standalone points stores may not have the application migrations.
                if await recap_events.enabled(connection):
                    if duel:
                        await recap_events.count(connection, sender_id, broadcaster_id, "duel_loss", recipient_id)
                        await recap_events.count(connection, recipient_id, broadcaster_id, "duel_win", sender_id)
                    else:
                        await recap_events.count(connection, sender_id, broadcaster_id, "gift", recipient_id, amount)
                        await connection.execute("""
                            INSERT INTO recap_daily (user_id, day, broadcaster_id, points_given, points_received)
                            VALUES (?, date('now'), ?, ?, 0), (?, date('now'), ?, 0, ?)
                            ON CONFLICT(user_id, day, broadcaster_id) DO UPDATE SET
                                points_given = points_given + excluded.points_given,
                                points_received = points_received + excluded.points_received
                        """, (sender_id, broadcaster_id, amount, recipient_id, broadcaster_id, amount))
                balance = await connection.fetchone("SELECT points FROM viewers WHERE broadcaster_id = ? AND user_id = ?", (broadcaster_id, sender_id))
        except Exception:
            LOGGER.exception(
                "[Points] Failed to transfer %d points from user %s to %s for broadcaster %s.",
                amount,
                sender_id,
                recipient_name,
                broadcaster_id
            )
            raise

        remaining_points = int(balance["points"])

        LOGGER.info(
            "[Points] Transferred %d points from user %s to %s for broadcaster %s. Remaining balance: %d.",
            amount,
            sender_id,
            recipient_name,
            broadcaster_id,
            remaining_points
        )

        return remaining_points

    async def settle_wager(
        self, broadcaster_id: str, user_id: str, username: str, bet: int, payout: int,
        game: str | None = None, channel_name: str | None = None, *, color: str | None = None,
        with_refund: bool = False, gamble_benefits: GambleBenefits | None = None,
    ) -> int | tuple[int, int] | None:
        broadcaster_id = str(broadcaster_id)
        user_id = str(user_id)

        if bet <= 0 or payout < 0:
            raise ValueError("Bet must be positive and payout cannot be negative.")

        try:
            async with self.db.acquire() as connection, immediate_transaction(connection):
                before = await connection.fetchone(
                    "SELECT points FROM viewers WHERE broadcaster_id = ? AND user_id = ?",
                    (broadcaster_id, user_id)
                )
                if before is None or before["points"] < bet:
                    return None

                refund = 0
                if game == "gamble" and payout == 0:
                    if gamble_benefits is not None:
                        refund = gamble_benefits.loss_refund(bet)
                    elif self.pets is not None:
                        # Direct settlement callers may not have rolled through chat or the dashboard.
                        refund = await self.pets.gamble_loss_refund(user_id, bet, connection)
                # A single balance transition prevents transient zeroes on all-in wins and refunds.
                ending = before["points"] - bet + payout + refund
                await connection.execute("""
                    UPDATE viewers SET points = ?, username = CASE WHEN ? THEN ? ELSE username END
                    WHERE broadcaster_id = ? AND user_id = ?
                """, (ending, payout, username, broadcaster_id, user_id))
                if await recap_events.enabled(connection):
                    await recap_events.wager(connection, user_id, broadcaster_id, bet, before["points"], ending, color)

                loss = max(bet - payout - refund, 0)

                if loss:
                    await connection.execute(
                        """
                        INSERT INTO gambling_loss_totals (broadcaster_id, points_lost)
                        VALUES (?, ?)
                        ON CONFLICT(broadcaster_id) DO UPDATE SET
                            points_lost = points_lost + excluded.points_lost,
                            updated_at = CURRENT_TIMESTAMP
                        """,
                        (broadcaster_id, loss)
                    )

                    if settings.BOT_ID:
                        await connection.execute(
                            """
                            INSERT INTO viewers (broadcaster_id, user_id, username, points, messages)
                            VALUES (?, ?, ?, ?, 0)
                            ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET
                                username = excluded.username,
                                points = points + excluded.points
                            """,
                            (broadcaster_id, str(settings.BOT_ID), self.BOT_USERNAME, loss)
                        )

                profit = max(payout - bet, 0)
                await connection.execute("""
                    INSERT INTO viewer_gambling_totals (broadcaster_id, user_id, winnings, losses)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET
                        winnings = winnings + excluded.winnings,
                        losses = losses + excluded.losses
                """, (broadcaster_id, user_id, profit, loss))

                if profit and self.chatter_stats is not None:
                    await self.chatter_stats.record_points_earned(broadcaster_id, user_id, profit, connection)

                if game == "gamble":
                    outcome = "win" if payout > bet else "loss"
                    await connection.execute(
                        """
                        INSERT INTO viewer_gamble_outcomes (broadcaster_id, user_id, wins, losses)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET
                            wins = wins + excluded.wins,
                            losses = losses + excluded.losses
                        """,
                        (broadcaster_id, user_id, int(outcome == "win"), int(outcome == "loss"))
                    )
                    await connection.execute("""
                        INSERT INTO gamble_streaks (broadcaster_id,user_id,outcome,length,channel_name)
                        VALUES (?,?,?,1,?)
                        ON CONFLICT(broadcaster_id,user_id) DO UPDATE SET
                            length=CASE WHEN outcome=excluded.outcome THEN MIN(length+1,10) ELSE 1 END,
                            outcome=excluded.outcome,
                            channel_name=excluded.channel_name
                    """, (broadcaster_id,user_id,outcome,channel_name or broadcaster_id))

                balance = await connection.fetchone(
                    "SELECT points FROM viewers WHERE broadcaster_id = ? AND user_id = ?",
                    (broadcaster_id, user_id)
                )
        except Exception:
            LOGGER.exception(
                "[Points] Failed to settle a wager of %d points for user %s in broadcaster %s.",
                bet,
                user_id,
                broadcaster_id
            )
            raise

        new_balance = int(balance["points"])

        LOGGER.info(
            "[Points] Settled a wager of %d with a %d-point payout for %s in broadcaster %s. New balance: %d.",
            bet,
            payout,
            username,
            broadcaster_id,
            new_balance,
            extra={"broadcaster_id": broadcaster_id, "category": "POINTS"}
        )

        return (new_balance, refund) if with_refund else new_balance

    async def remove_points(self, broadcaster_id: str, user_id: str, amount: int) -> None:
        broadcaster_id = str(broadcaster_id)
        user_id = str(user_id)

        query = """
        UPDATE viewers
        SET points = MAX(points - ?, 0)
        WHERE broadcaster_id = ?
          AND user_id = ?
        """

        values = (amount, broadcaster_id, user_id)

        try:
            async with self.db.acquire() as connection:
                await connection.execute(query, values)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to remove %d points from user %s for broadcaster %s.",
                amount,
                user_id,
                broadcaster_id
            )
            raise

        LOGGER.info(
            "[Points] Removed up to %d points from user %s for broadcaster %s.",
            amount,
            user_id,
            broadcaster_id
        )

    async def set_points(self, broadcaster_id: str, user_id: str, amount: int) -> None:
        broadcaster_id = str(broadcaster_id)
        user_id = str(user_id)

        query = """
        UPDATE viewers
        SET points = ?
        WHERE broadcaster_id = ?
          AND user_id = ?
        """

        values = (amount, broadcaster_id, user_id)

        try:
            async with self.db.acquire() as connection:
                await connection.execute(query, values)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to set points for user %s in broadcaster %s.",
                user_id,
                broadcaster_id
            )
            raise

        LOGGER.info(
            "[Points] Set user %s to %d points for broadcaster %s.",
            user_id,
            amount,
            broadcaster_id
        )

    async def reset_all_points(self, broadcaster_id: str) -> None:
        broadcaster_id = str(broadcaster_id)

        query = """
        UPDATE viewers
        SET points = 0
        WHERE broadcaster_id = ?
        """

        try:
            async with self.db.acquire() as connection:
                await connection.execute(query, (broadcaster_id,))
        except Exception:
            LOGGER.exception(
                "[Points] Failed to reset points for broadcaster %s.",
                broadcaster_id
            )
            raise

        LOGGER.warning(
            "[Points] Reset all viewer points for broadcaster %s.",
            broadcaster_id
        )

    async def get_leaderboard(self, broadcaster_id: str, limit: int = 5):
        broadcaster_id = str(broadcaster_id)

        query = """
        SELECT username, points
        FROM viewers
        WHERE broadcaster_id = ?
          AND user_id != ?
        ORDER BY points DESC
        LIMIT ?
        """

        try:
            async with self.db.acquire() as connection:
                rows = await connection.fetchall(query, (broadcaster_id, str(settings.BOT_ID or ""), limit))
        except Exception:
            LOGGER.exception(
                "[Points] Failed to load leaderboard for broadcaster %s.",
                broadcaster_id
            )
            raise

        LOGGER.debug(
            "[Points] Loaded %d leaderboard entries for broadcaster %s.",
            len(rows),
            broadcaster_id
        )

        return rows

    def create_duel(self, broadcaster_id: str, challenger_id: str, challenger_name: str, opponent_id: str, opponent_name: str, amount: int, expiration_seconds: int) -> None:
        broadcaster_id = str(broadcaster_id)
        challenger_id = str(challenger_id)
        opponent_id = str(opponent_id)
        duel_key = self._user_key(broadcaster_id, opponent_id)

        now = time.time()
        if now >= self._next_prune:
            self.prune_expired(now)

        self.pending_duels[duel_key] = PendingDuel(
            broadcaster_id=broadcaster_id,
            challenger_id=challenger_id,
            challenger_name=challenger_name,
            opponent_id=opponent_id,
            opponent_name=opponent_name,
            amount=amount,
            expiration_seconds=expiration_seconds,
            created_at=now
        )

        LOGGER.info(
            "[Points] Created duel between %s and %s for %d points in broadcaster %s.",
            challenger_name,
            opponent_name,
            amount,
            broadcaster_id
        )

    def get_duel_for_user(self, broadcaster_id: str, user_id: str) -> PendingDuel | None:
        broadcaster_id = str(broadcaster_id)
        user_id = str(user_id)
        duel_key = self._user_key(broadcaster_id, user_id)
        duel = self.pending_duels.get(duel_key)

        if duel is None:
            return None

        if time.time() - duel.created_at > duel.expiration_seconds:
            self.pending_duels.pop(duel_key, None)

            LOGGER.info(
                "[Points] Duel for %s expired in broadcaster %s.",
                duel.opponent_name,
                broadcaster_id
            )

            return None

        return duel

    def claim_duel(self, broadcaster_id: str, user_id: str, *, expected: PendingDuel | None) -> PendingDuel | None:
        # No await between checking expiry and consuming this specific invitation.
        duel = self.get_duel_for_user(broadcaster_id, user_id)
        if duel is None or duel is not expected:
            return None
        self.pending_duels.pop(self._user_key(broadcaster_id, user_id))
        return duel

    def remove_duel_for_user(self, broadcaster_id: str, user_id: str) -> None:
        broadcaster_id = str(broadcaster_id)
        user_id = str(user_id)
        duel_key = self._user_key(broadcaster_id, user_id)
        duel = self.pending_duels.pop(duel_key, None)

        if duel is None:
            LOGGER.debug(
                "[Points] No pending duel found for user %s in broadcaster %s.",
                user_id,
                broadcaster_id
            )
            return

        LOGGER.info(
            "[Points] Removed duel between %s and %s for broadcaster %s.",
            duel.challenger_name,
            duel.opponent_name,
            broadcaster_id
        )

    @staticmethod
    def _user_key(broadcaster_id: str, user_id: str) -> str:
        return f"{str(broadcaster_id)}:{str(user_id)}"
    
