import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from storage import recap_events
from bot.profiles import get_active_profile
from bot.services.channels.achievements import AchievementService
from bot.services.channels.chatter_levels import ChatterLevelService
from rpg_minigame import public_raid_status
from config.settings import settings

LOGGER = logging.getLogger("RatBoomBot")


class ChatterStatsService:

    PROFILE_IMAGE_TTL = timedelta(days=1)

    def __init__(self, bot, db, broadcasters):
        self.bot = bot
        self.db = db
        self.broadcasters = broadcasters

    async def setup(self) -> None:
        LOGGER.info("[Chatter Stats] Chatter profile storage is ready.")

    async def track_message(self, payload) -> None:
        broadcaster_id = str(payload.broadcaster.id)
        user_id = str(payload.chatter.id)
        username = str(payload.chatter.name).lower()

        if user_id == str(self.bot.bot_id) or username in settings.IGNORED_USERS:
            return

        services = getattr(self.bot, "services", None)

        if services is not None and services.chat_identity.is_custom_bot(user_id):
            return

        query = """
        INSERT INTO chatter_channel_stats (broadcaster_id, user_id, messages_sent, updated_at)
        VALUES (?, ?, 1, CURRENT_TIMESTAMP)
        ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET
            messages_sent = messages_sent + 1,
            updated_at = CURRENT_TIMESTAMP
        """

        async with self.db.acquire() as connection:
            await connection.execute(query, (broadcaster_id, user_id))
            stream_logs = getattr(services, "stream_logs", None) if services is not None else None
            if stream_logs is not None and stream_logs.is_active(broadcaster_id):
                await connection.execute(
                    """
                    INSERT INTO channel_live_messages (broadcaster_id,user_id,messages,updated_at)
                    VALUES (?,?,1,CURRENT_TIMESTAMP)
                    ON CONFLICT(broadcaster_id,user_id) DO UPDATE SET
                        messages=messages+1,updated_at=CURRENT_TIMESTAMP
                    """,
                    (broadcaster_id, user_id)
                )

            await recap_events.chat(connection, broadcaster_id, user_id, payload, getattr(services, "live_chat", None))

    async def record_command(self, ctx, name):
        async with self.db.acquire() as connection:
            await recap_events.count(connection, str(ctx.chatter.id), str(ctx.broadcaster.id), "command", name)

    async def record_points_earned(self, broadcaster_id: str, user_id: str, amount: int, connection=None) -> None:
        if amount <= 0:
            return

        query = """
        INSERT INTO chatter_channel_stats (broadcaster_id, user_id, lifetime_points_earned, updated_at)
        VALUES (?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET
            lifetime_points_earned = lifetime_points_earned + excluded.lifetime_points_earned,
            updated_at = CURRENT_TIMESTAMP
        """
        values = (str(broadcaster_id), str(user_id), int(amount))

        if connection is not None:
            await connection.execute(query, values)
            return

        async with self.db.acquire() as managed_connection:
            await managed_connection.execute(query, values)

    async def resolve_identity(self, value: str):
        value = value.strip().removeprefix("@").strip()

        if not value:
            return None

        query = """
        SELECT user_id, login, display_name, first_seen_at, last_seen_at,
               profile_image_url, profile_image_updated_at
        FROM chatter_identities
        WHERE user_id = ? OR login = ? COLLATE NOCASE OR display_name = ? COLLATE NOCASE
        LIMIT 1
        """

        async with self.db.acquire() as connection:
            return await connection.fetchone(query, (value, value, value))

    async def get_global_profile(self, value: str) -> dict[str, Any] | None:
        identity = await self.resolve_identity(value)

        if identity is None:
            return None

        user_id = str(identity["user_id"])
        identity = await self._identity_with_profile_image(identity)

        async with self.db.acquire() as connection:
            totals = await connection.fetchone(
                """
                SELECT COALESCE(SUM(stats.messages_sent), 0) AS messages_sent,
                       COALESCE(SUM(stats.lifetime_points_earned), 0) AS lifetime_points_earned,
                       (SELECT COUNT(*) FROM chatter_channel_observations WHERE user_id = ?) AS channels_interacted
                FROM chatter_channel_stats AS stats
                WHERE stats.user_id = ?
                """,
                (user_id, user_id)
            )
            gamble = await connection.fetchone(
                """
                SELECT COALESCE(SUM(wins), 0) AS wins, COALESCE(SUM(losses), 0) AS losses
                FROM viewer_gamble_outcomes WHERE user_id = ?
                """,
                (user_id,)
            )
            raid = await connection.fetchone(
                """
                SELECT COALESCE(SUM(attacks.damage), 0) AS damage_dealt,
                       COUNT(DISTINCT attacks.event_id) AS bosses_attacked,
                       COUNT(DISTINCT CASE WHEN events.status = 'defeated' THEN attacks.event_id END) AS bosses_defeated,
                       COUNT(DISTINCT CASE WHEN events.final_hitter_id = ? THEN events.id END) AS final_hits
                FROM raid_boss_contributions AS attacks
                JOIN raid_boss_events AS events ON events.id = attacks.event_id
                WHERE attacks.user_id = ?
                """,
                (user_id, user_id)
            )
            highest = await connection.fetchone(
                """
                SELECT COALESCE(MAX(event_damage), 0) AS highest_contribution
                FROM (
                    SELECT SUM(damage) AS event_damage
                    FROM raid_boss_contributions
                    WHERE user_id = ?
                    GROUP BY event_id
                )
                """,
                (user_id,)
            )
            claims = await connection.fetchone(
                """
                SELECT COALESCE(SUM(claim_count), 0) AS daily_check_ins
                FROM (
                    SELECT COUNT(*) AS claim_count FROM redeem_claims WHERE user_id = ? AND redeem_type = 'daily'
                    UNION ALL
                    SELECT COALESCE(SUM(claim_count), 0) FROM imported_redeem_totals WHERE user_id = ? AND redeem_type = 'daily'
                )
                """,
                (user_id, user_id)
            )
            rewards = await connection.fetchone(
                """
                SELECT COALESCE(SUM(contribution_points + final_hit_points + bonus_points), 0) AS points
                FROM raid_boss_reward_summaries
                WHERE user_id = ?
                """,
                (user_id,)
            )
            top_contributor = await connection.fetchone(
                """
                WITH contributions AS (
                    SELECT event_id, user_id, SUM(damage) AS damage
                    FROM raid_boss_contributions
                    GROUP BY event_id, user_id
                )
                SELECT COUNT(*) AS finishes
                FROM contributions AS mine
                JOIN raid_boss_events AS events ON events.id = mine.event_id
                WHERE mine.user_id = ?
                  AND events.status IN ('defeated', 'failed')
                  AND mine.damage = (SELECT MAX(others.damage) FROM contributions AS others WHERE others.event_id = mine.event_id)
                """,
                (user_id,)
            )
            recent_raids = await connection.fetchall(self._recent_raids_query(), (user_id, user_id, user_id))
            channels = await connection.fetchall(
                """
                SELECT observations.broadcaster_id,
                       COALESCE(stats.messages_sent, 0) AS messages_sent,
                       COALESCE(stats.lifetime_points_earned, 0) AS lifetime_points_earned,
                       COALESCE(viewers.points, 0) AS current_points,
                       COALESCE((SELECT SUM(damage) FROM raid_boss_contributions WHERE broadcaster_id = observations.broadcaster_id AND user_id = observations.user_id), 0) AS raid_damage
                FROM chatter_channel_observations AS observations
                LEFT JOIN chatter_channel_stats AS stats
                  ON stats.broadcaster_id = observations.broadcaster_id
                 AND stats.user_id = observations.user_id
                LEFT JOIN viewers
                  ON viewers.broadcaster_id = observations.broadcaster_id
                 AND viewers.user_id = observations.user_id
                WHERE observations.user_id = ?
                ORDER BY observations.last_seen_at DESC
                """,
                (user_id,)
            )

        connected_channels = self.broadcasters.get_broadcasters()
        channel_summaries = [self._channel_summary(row) for row in channels if str(row["broadcaster_id"]) in connected_channels]
        favorite_channel = max(channel_summaries, key=lambda channel: channel["messages_sent"], default=None)

        return {
            "identity": dict(identity),
            "level": await ChatterLevelService(self.db).get_global_level(user_id),
            "achievements": await AchievementService(self.db).get_collection(user_id, self._channel_metadata),
            "messages_sent": int(totals["messages_sent"]),
            "lifetime_points_earned": int(totals["lifetime_points_earned"]),
            "channels_interacted": int(totals["channels_interacted"]),
            "daily_check_ins": int(claims["daily_check_ins"]),
            "gamble_wins": int(gamble["wins"]),
            "gamble_total": int(gamble["wins"]) + int(gamble["losses"]),
            "gamble_win_rate": self._gamble_win_rate(gamble),
            "favorite_channel": favorite_channel,
            "damage_dealt": int(raid["damage_dealt"]),
            "highest_contribution": int(highest["highest_contribution"]),
            "bosses_attacked": int(raid["bosses_attacked"]),
            "bosses_defeated": int(raid["bosses_defeated"]),
            "final_hits": int(raid["final_hits"]),
            "raid_reward_points": int(rewards["points"]),
            "top_contributor_finishes": int(top_contributor["finishes"]),
            "recent_raids": [self._raid_history(row) for row in recent_raids],
            "channels": channel_summaries
        }

    async def _identity_with_profile_image(self, identity) -> dict[str, Any]:
        result = dict(identity)
        updated_at = self._parse_timestamp(result.get("profile_image_updated_at"))

        if updated_at is not None and datetime.now(UTC) - updated_at < self.PROFILE_IMAGE_TTL:
            return result

        fetch_user = getattr(self.bot, "fetch_user", None)

        if not callable(fetch_user):
            return result

        try:
            user = await fetch_user(id=str(result["user_id"]))
        except Exception:
            LOGGER.warning("[Chatter Stats] Could not refresh the Twitch profile image for user %s.", result["user_id"], exc_info=True)
            return result

        if user is None:
            return result

        refreshed_at = datetime.now(UTC).isoformat()
        profile_image = getattr(user, "profile_image", None)
        profile_image_url = str(profile_image) if profile_image else None

        async with self.db.acquire() as connection:
            await connection.execute("UPDATE chatter_identities SET profile_image_url = ?, profile_image_updated_at = ? WHERE user_id = ?", (profile_image_url, refreshed_at, str(result["user_id"])))

        result["profile_image_url"] = profile_image_url
        result["profile_image_updated_at"] = refreshed_at
        return result

    @staticmethod
    def _parse_timestamp(value) -> datetime | None:
        if not value:
            return None

        try:
            parsed = datetime.fromisoformat(str(value))
        except ValueError:
            return None

        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)

    @staticmethod
    def _gamble_win_rate(gamble) -> float | None:
        wins = int(gamble["wins"])
        total = wins + int(gamble["losses"])
        return 100 * wins / total if total else None

    async def get_channel_profile(self, chatter_value: str, channel_value: str) -> dict[str, Any] | None:
        identity = await self.resolve_identity(chatter_value)
        broadcaster = self._resolve_broadcaster(channel_value)

        if identity is None or broadcaster is None:
            return None

        user_id = str(identity["user_id"])
        broadcaster_id = str(broadcaster.id)

        async with self.db.acquire() as connection:
            observation = await connection.fetchone("SELECT 1 FROM chatter_channel_observations WHERE broadcaster_id = ? AND user_id = ?", (broadcaster_id, user_id))

            if observation is None:
                return None

            summary = await connection.fetchone(
                """
                SELECT COALESCE(stats.messages_sent, 0) AS messages_sent,
                       COALESCE(stats.lifetime_points_earned, 0) AS lifetime_points_earned,
                       COALESCE(viewers.points, 0) AS current_points
                FROM chatter_channel_observations AS observations
                LEFT JOIN chatter_channel_stats AS stats
                  ON stats.broadcaster_id = observations.broadcaster_id AND stats.user_id = observations.user_id
                LEFT JOIN viewers
                  ON viewers.broadcaster_id = observations.broadcaster_id AND viewers.user_id = observations.user_id
                WHERE observations.broadcaster_id = ? AND observations.user_id = ?
                """,
                (broadcaster_id, user_id)
            )
            gamble = await connection.fetchone(
                """
                SELECT COALESCE(wins, 0) AS wins, COALESCE(losses, 0) AS losses
                FROM viewer_gamble_outcomes
                WHERE broadcaster_id = ? AND user_id = ?
                """,
                (broadcaster_id, user_id)
            )
            gamble = gamble or {"wins": 0, "losses": 0}
            raid = await connection.fetchone(
                """
                SELECT COALESCE(SUM(attacks.damage), 0) AS damage_dealt,
                       COUNT(DISTINCT attacks.event_id) AS bosses_attacked,
                       COUNT(DISTINCT CASE WHEN events.status = 'defeated' THEN attacks.event_id END) AS bosses_defeated,
                       COUNT(DISTINCT CASE WHEN events.final_hitter_id = ? THEN events.id END) AS final_hits
                FROM raid_boss_contributions AS attacks
                JOIN raid_boss_events AS events ON events.id = attacks.event_id
                WHERE attacks.broadcaster_id = ? AND attacks.user_id = ?
                """,
                (user_id, broadcaster_id, user_id)
            )
            highest = await connection.fetchone(
                "SELECT COALESCE(MAX(event_damage), 0) AS highest_contribution FROM (SELECT SUM(damage) AS event_damage FROM raid_boss_contributions WHERE broadcaster_id = ? AND user_id = ? GROUP BY event_id)",
                (broadcaster_id, user_id)
            )
            claims = await connection.fetchall(
                """
                SELECT redeem_type, SUM(claim_count) AS claim_count
                FROM (
                    SELECT redeem_type, COUNT(*) AS claim_count
                    FROM redeem_claims
                    WHERE broadcaster_id = ? AND user_id = ?
                    GROUP BY redeem_type
                    UNION ALL
                    SELECT redeem_type, SUM(claim_count) AS claim_count
                    FROM imported_redeem_totals
                    WHERE broadcaster_id = ? AND user_id = ?
                    GROUP BY redeem_type
                )
                GROUP BY redeem_type
                """,
                (broadcaster_id, user_id, broadcaster_id, user_id)
            )
            inventory = await connection.fetchall(
                """
                SELECT inventory.broadcaster_id, inventory.item_id, inventory.quantity, inventory.durability,
                       CASE WHEN players.equipped_weapon = inventory.item_id THEN 1 ELSE 0 END AS equipped
                FROM raid_boss_inventory AS inventory
                LEFT JOIN raid_boss_players AS players
                  ON players.broadcaster_id = ? AND players.user_id = inventory.user_id
                WHERE inventory.broadcaster_id IN (?, '') AND inventory.user_id = ? AND inventory.quantity > 0
                ORDER BY equipped DESC, inventory.item_id
                """,
                (broadcaster_id, broadcaster_id, user_id)
            )
            consumables = await connection.fetchone(
                """
                SELECT potion_attacks_remaining, second_wind_charges, berserk_charges, lucky_dice_charges, fools_card_charges
                FROM raid_boss_players
                WHERE broadcaster_id = ? AND user_id = ?
                """,
                (broadcaster_id, user_id)
            )
            rewards = await connection.fetchone(
                """
                SELECT COALESCE(SUM(contribution_points + final_hit_points + bonus_points), 0) AS points,
                       COUNT(*) AS raids_rewarded
                FROM raid_boss_reward_summaries
                WHERE broadcaster_id = ? AND user_id = ?
                """,
                (broadcaster_id, user_id)
            )
            top_contributor = await connection.fetchone(
                """
                WITH contributions AS (
                    SELECT event_id, user_id, SUM(damage) AS damage
                    FROM raid_boss_contributions
                    WHERE broadcaster_id = ?
                    GROUP BY event_id, user_id
                )
                SELECT COUNT(*) AS finishes
                FROM contributions AS mine
                JOIN raid_boss_events AS events ON events.id = mine.event_id
                WHERE mine.user_id = ?
                  AND events.status IN ('defeated', 'failed')
                  AND mine.damage = (SELECT MAX(others.damage) FROM contributions AS others WHERE others.event_id = mine.event_id)
                """,
                (broadcaster_id, user_id)
            )
            recent_raids = await connection.fetchall(self._recent_raids_query(channel=True), (user_id, broadcaster_id, user_id, user_id))

        profile = get_active_profile(broadcaster_id)
        claim_counts = {str(row["redeem_type"]): int(row["claim_count"]) for row in claims}
        currency_name = (profile.points.display_name or "Points") if profile else "Points"
        achievements = await AchievementService(self.db).get_channel_collection(
            user_id,
            broadcaster_id,
            profile.achievement_names if profile else None,
            self._channel_metadata,
            currency_name
        ) if profile else None

        return {
            "identity": dict(identity),
            "channel": self._channel_metadata(broadcaster_id),
            "messages_sent": int(summary["messages_sent"]),
            "lifetime_points_earned": int(summary["lifetime_points_earned"]),
            "current_points": int(summary["current_points"]),
            "gamble_wins": int(gamble["wins"]),
            "gamble_total": int(gamble["wins"]) + int(gamble["losses"]),
            "gamble_win_rate": self._gamble_win_rate(gamble),
            "currency_name": currency_name,
            "achievements": achievements,
            "damage_dealt": int(raid["damage_dealt"]),
            "highest_contribution": int(highest["highest_contribution"]),
            "bosses_attacked": int(raid["bosses_attacked"]),
            "bosses_defeated": int(raid["bosses_defeated"]),
            "final_hits": int(raid["final_hits"]),
            "raid_reward_points": int(rewards["points"]),
            "raids_rewarded": int(rewards["raids_rewarded"]),
            "top_contributor_finishes": int(top_contributor["finishes"]),
            "recent_raids": [self._raid_history(row) for row in recent_raids],
            "daily_check_ins": claim_counts.get("daily", 0),
            "firsts": claim_counts.get("first", 0),
            "seconds": claim_counts.get("second", 0),
            "inventory": [dict(row) | {"display_name": profile.raid_bosses.weapon_names.display(str(row["item_id"])) if profile else str(row["item_id"]).replace("_", " ").title()} for row in inventory],
            "consumables": self._consumable_inventory(consumables, profile)
        }

    def _resolve_broadcaster(self, value: str):
        normalized = value.strip().casefold()
        return next((broadcaster for broadcaster in self.broadcasters.get_broadcasters().values() if normalized in {str(broadcaster.id), str(broadcaster.login or "").casefold(), str(broadcaster.display_name or "").casefold()}), None)

    def _channel_summary(self, row) -> dict[str, Any]:
        summary = self._channel_metadata(str(row["broadcaster_id"]))
        summary.update(messages_sent=int(row["messages_sent"]), lifetime_points_earned=int(row["lifetime_points_earned"]), current_points=int(row["current_points"]), raid_damage=int(row["raid_damage"]))
        return summary

    def _channel_metadata(self, broadcaster_id: str) -> dict[str, Any]:
        broadcaster = self.broadcasters.get_broadcasters().get(str(broadcaster_id))

        if broadcaster is None:
            return {"id": str(broadcaster_id), "login": str(broadcaster_id), "display_name": f"Channel {broadcaster_id}", "profile_image_url": None}

        return {
            "id": str(broadcaster.id),
            "login": broadcaster.login or str(broadcaster.id),
            "display_name": broadcaster.display_name or broadcaster.login or str(broadcaster.id),
            "profile_image_url": broadcaster.profile_image_url
        }

    @staticmethod
    def _recent_raids_query(channel: bool = False) -> str:
        # Limit events first. Ranking still needs every contributor in each selected event.
        channel_filter = "AND events.broadcaster_id = ?" if channel else ""
        return f"""
        WITH recent AS (
            SELECT DISTINCT events.id
            FROM raid_boss_contributions AS participation
            JOIN raid_boss_events AS events ON events.id = participation.event_id
            WHERE participation.user_id = ? {channel_filter}
              AND events.status IN ('defeated', 'failed')
            ORDER BY events.id DESC LIMIT 5
        ),
        contributions AS (
            SELECT event_id, user_id, SUM(damage) AS damage
            FROM raid_boss_contributions
            WHERE event_id IN (SELECT id FROM recent)
            GROUP BY event_id, user_id
        ),
        ranked AS (
            SELECT event_id, user_id, damage,
                   RANK() OVER (PARTITION BY event_id ORDER BY damage DESC) AS placement,
                   COUNT(*) OVER (PARTITION BY event_id) AS participant_count
            FROM contributions
        )
        SELECT events.id, events.broadcaster_id, events.boss_name, events.boss_tier, events.status, events.spawned_at,
               mine.damage, mine.placement, mine.participant_count,
               COALESCE(summaries.contribution_points + summaries.final_hit_points + summaries.bonus_points, 0) AS reward_points,
               CASE WHEN mine.placement = 1 THEN 1 ELSE 0 END AS top_contributor
        FROM raid_boss_events AS events
        JOIN ranked AS mine ON mine.event_id = events.id
        LEFT JOIN raid_boss_reward_summaries AS summaries ON summaries.event_id = events.id AND summaries.user_id = ?
        WHERE mine.user_id = ?
        ORDER BY events.id DESC
        LIMIT 5
        """

    def _raid_history(self, row) -> dict[str, Any]:
        return {
            "event_id": int(row["id"]),
            "channel": self._channel_metadata(str(row["broadcaster_id"])),
            "boss_name": str(row["boss_name"]),
            "boss_tier": str(row["boss_tier"]),
            "status": public_raid_status(str(row["boss_tier"]), str(row["status"])),
            "date": str(row["spawned_at"])[:10],
            "damage": int(row["damage"]),
            "reward_points": int(row["reward_points"]),
            "placement": int(row["placement"]),
            "participant_count": int(row["participant_count"]),
            "top_contributor": bool(row["top_contributor"])
        }

    @staticmethod
    def _consumable_inventory(row, profile=None) -> list[dict[str, Any]]:
        if row is None:
            return []

        names = profile.raid_bosses.item_names if profile is not None else None
        items = (
            ("power_potion", names.potion if names else "Power Potion", "potion_attacks_remaining"),
            ("second_wind", names.second_wind if names else "Second Wind", "second_wind_charges"),
            ("berserk", names.berserk if names else "Berserk", "berserk_charges"),
            ("lucky_dice", names.lucky_dice if names else "Lucky Dice", "lucky_dice_charges"),
            ("fools_card", names.fools_card if names else "The Fool's Card", "fools_card_charges")
        )
        return [{"item_id": item_id, "display_name": display_name, "quantity": int(row[column])} for item_id, display_name, column in items if int(row[column]) > 0]
