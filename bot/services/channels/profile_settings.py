import asyncio
import json
import logging
import re
from dataclasses import dataclass, fields, replace
from string import Formatter

from bot.profiles import DEFAULT_OUTGOING_RAID_MESSAGE, ChannelProfile, LeagueConfig, PointsMessages
from bot.timer_messages import format_timers, parse_timers

LOGGER = logging.getLogger("RatBoomBot")


@dataclass(frozen=True)
class ProfileSettingDefinition:
    key: str
    group: str
    label: str
    description: str
    value_type: str = "text"
    maximum_length: int = 500
    minimum: int | None = None
    maximum: int | None = None
    rows: int = 3
    choices: tuple[str, ...] = ()
    preserve_empty: bool = False
    placeholder: str | None = None


@dataclass(frozen=True)
class ProfileSettingState:
    definition: ProfileSettingDefinition
    default_value: str | int
    override_value: str | int | None
    effective_value: str | int

    @property
    def timer_entries(self):
        return parse_timers(str(self.effective_value))


@dataclass(frozen=True)
class ProtectedUser:
    user_id: str
    login: str
    display_name: str


PROFILE_SETTING_DEFINITIONS = (
    ProfileSettingDefinition("stream_start_messages", "Stream start messages", "Opening messages",
        "The bot posts these in Twitch chat when you go live. Enter up to three messages, one per line. Pin the one you want in chat. Leave blank to turn off.",
        maximum_length=1502, rows=3),
    ProfileSettingDefinition("ad_announcement_message", "Ad announcements", "Ad message", "Sent before a scheduled ad break. Use {time} for the remaining time in minutes:seconds.", maximum_length=450),
    ProfileSettingDefinition("ad_warning_seconds", "Ad announcements", "Seconds before the ad", "Send the warning this many seconds before a scheduled ad. Timing is checked every 5 seconds.", value_type="integer", minimum=5, maximum=1800, rows=1),
    ProfileSettingDefinition("ad_message_type", "Ad announcements", "Send as", "Choose a normal chat message or a Twitch announcement.", value_type="choice", choices=("message", "announcement")),
    ProfileSettingDefinition("ad_announcement_color", "Ad announcements", "Announcement color", "Used only when Send as is Announcement.", value_type="choice", choices=("primary", "blue", "green", "orange", "purple")),
    ProfileSettingDefinition("timer_messages", "Timers", "Timer messages", "Add, edit, or remove automated messages and their individual schedules.", value_type="lines", maximum_length=10000, rows=6),
    ProfileSettingDefinition("lurk_message", "Commands", "Lurk message", "Sent when a viewer uses !lurk. Use {username} for the viewer name."),
    ProfileSettingDefinition("community_messages.follow", "Community messages", "Follow message", "Sent when a viewer follows. Leave empty to send nothing."),
    ProfileSettingDefinition("community_messages.subscription", "Community messages", "Subscription message", "Sent for a new subscription. Use {username} for the subscriber. Leave empty to send nothing."),
    ProfileSettingDefinition("community_messages.resubscription", "Community messages", "Resubscription message", "Sent for a returning subscription. Use {username} and {months}. Leave empty to send nothing."),
    ProfileSettingDefinition("community_messages.gifted_subscription", "Community messages", "Gifted subscription message", "Sent once per gift batch, without recipient names. Use {username}, {count}, and {subscription_word}. Leave empty to send nothing."),
    ProfileSettingDefinition("raid_messages.outgoing", "Outgoing raid messages", "Non-subscriber raid message",
        "Leave blank to send the default message when you start a raid.", preserve_empty=True, placeholder=DEFAULT_OUTGOING_RAID_MESSAGE),
    ProfileSettingDefinition("raid_messages.outgoing_subscriber", "Outgoing raid messages", "Subscriber raid message",
        "Leave blank to skip the subscriber message.", preserve_empty=True, placeholder=""),
    ProfileSettingDefinition("shoutout_messages.with_game", "Shoutouts", "Shoutout with game", "Shoutout used when Twitch provides the target's last game."),
    ProfileSettingDefinition("shoutout_messages.without_game", "Shoutouts", "Shoutout without game", "Shoutout used when no game is available."),
    ProfileSettingDefinition("redeems.daily_title", "Redeems", "Daily redeem", "Exact Twitch reward title used for the daily claim.", maximum_length=100, rows=1),
    ProfileSettingDefinition("redeems.first_title", "Redeems", "First redeem", "Exact Twitch reward title used for first place.", maximum_length=100, rows=1),
    ProfileSettingDefinition("redeems.second_title", "Redeems", "Second redeem", "Exact Twitch reward title used for second place.", maximum_length=100, rows=1),
    ProfileSettingDefinition("redeems.vip_title", "Redeems", "VIP redeem", "Exact Twitch reward title that permanently grants VIP status.", maximum_length=100, rows=1),
    ProfileSettingDefinition("league.game_name", "League of Legends", "Riot game name", "Saved in the database. If blank or cleared after an account lookup failure, enter the current Riot game name and verify the tag and region.", maximum_length=100, rows=1),
    ProfileSettingDefinition("league.tag_line", "League of Legends", "Riot tag line", "The tag-line portion of your Riot ID.", maximum_length=20, rows=1),
    ProfileSettingDefinition("league.region", "League of Legends", "Region", "The OP.GG region code, such as NA or EUW.", maximum_length=12, rows=1),
    ProfileSettingDefinition("league.display_name", "League of Legends", "League display name", "Name used when presenting your League statistics.", maximum_length=100, rows=1),
    ProfileSettingDefinition("overwatch.player_id", "Overwatch", "BattleTag", "Your Overwatch BattleTag.", maximum_length=100, rows=1),
    ProfileSettingDefinition("overwatch.platform", "Overwatch", "Platform", "The OverFast platform code, such as pc.", maximum_length=20, rows=1),
    ProfileSettingDefinition("overwatch.display_name", "Overwatch", "Display name", "Name used in Overwatch command responses.", maximum_length=100, rows=1),
    ProfileSettingDefinition("raid_bosses.names.melee", "Raid boss names", "Main melee boss names", "Add one name per line. A name is chosen at random when a main melee boss spawns.", value_type="names", maximum_length=1000, rows=3),
    ProfileSettingDefinition("raid_bosses.names.ranged", "Raid boss names", "Main ranged boss names", "Add one name per line. A name is chosen at random when a main ranged boss spawns.", value_type="names", maximum_length=1000, rows=3),
    ProfileSettingDefinition("raid_bosses.names.magic", "Raid boss names", "Main magic boss names", "Add one name per line. A name is chosen at random when a main magic boss spawns.", value_type="names", maximum_length=1000, rows=3),
    ProfileSettingDefinition("raid_bosses.mini_names.melee", "Raid boss names", "Mini melee boss names", "Add one name per line. A name is chosen at random when a mini melee boss spawns.", value_type="names", maximum_length=1000, rows=3),
    ProfileSettingDefinition("raid_bosses.mini_names.ranged", "Raid boss names", "Mini ranged boss names", "Add one name per line. A name is chosen at random when a mini ranged boss spawns.", value_type="names", maximum_length=1000, rows=3),
    ProfileSettingDefinition("raid_bosses.mini_names.magic", "Raid boss names", "Mini magic boss names", "Add one name per line. A name is chosen at random when a mini magic boss spawns.", value_type="names", maximum_length=1000, rows=3),
    ProfileSettingDefinition("raid_bosses.item_names.potion", "Raid item names", "Power Potion name", "Custom display and purchase name for Power Potion.", maximum_length=100, rows=1),
    ProfileSettingDefinition("raid_bosses.item_names.second_wind", "Raid item names", "Second Wind name", "Custom display and purchase name for Second Wind.", maximum_length=100, rows=1),
    ProfileSettingDefinition("raid_bosses.item_names.berserk", "Raid item names", "Berserk name", "Custom display and purchase name for Berserk.", maximum_length=100, rows=1),
    ProfileSettingDefinition("raid_bosses.item_names.lucky_dice", "Raid item names", "Lucky Dice name", "Custom display and purchase name for Lucky Dice.", maximum_length=100, rows=1),
    ProfileSettingDefinition("raid_bosses.item_names.fools_card", "Raid item names", "Fool's Card name", "Custom display and purchase name for The Fool's Card.", maximum_length=100, rows=1),
    ProfileSettingDefinition("raid_bosses.item_names.blessing", "Raid item names", "Blessing name", "Custom display and purchase name for Blessing of the Gods.", maximum_length=100, rows=1),
    ProfileSettingDefinition("raid_bosses.item_names.ancient_pact", "Raid item names", "Ancient Pact name", "Custom display and purchase name for Ancient Pact.", maximum_length=100, rows=1),
    ProfileSettingDefinition("raid_bosses.item_names.flag_bearer", "Raid item names", "Flag Bearer name", "Custom display and purchase name for Flag Bearer's Will.", maximum_length=100, rows=1)
)

LOYALTY_GROUP = "Loyalty points"
LOYALTY_RESPONSE_LABELS = {"balance_self": "Points (user)", "balance_other": "Points (other)", "add_success": "Add Points", "give_success": "Give Points"}
LOYALTY_PLACEHOLDERS = {
    f"points.messages.{field.name}": {name for _, name, _, _ in Formatter().parse(field.default) if name is not None} | {"currency"}
    for field in fields(PointsMessages)
}
PROFILE_SETTING_DEFINITIONS += (
    ProfileSettingDefinition("points.display_name", LOYALTY_GROUP, "Loyalty Points Name", "Display name for your channel currency. Defaults to Points. Leave empty to use Points. Use {currency} in responses to insert this name. This name also becomes a chat command alias (for example, bombs gives !bombs).", maximum_length=60, rows=1),
) + tuple(
    ProfileSettingDefinition(f"points.messages.{field.name}", LOYALTY_GROUP, LOYALTY_RESPONSE_LABELS[field.name], "Available placeholders: " + ", ".join("{" + name + "}" for name in sorted(LOYALTY_PLACEHOLDERS[f"points.messages.{field.name}"])) + ". Leave empty to send nothing.")
    for field in fields(PointsMessages) if field.name in LOYALTY_RESPONSE_LABELS
)

AUTOMATIC_SHOUTOUT_GROUP = "Automatic shoutouts"
PROFILE_SETTING_DEFINITIONS += tuple(
    ProfileSettingDefinition(f"automatic_shoutouts.{name}", AUTOMATIC_SHOUTOUT_GROUP, label, description, value_type="toggle")
    for name, label, description in (
        ("raid", "Incoming raid shoutouts", "Automatically shout out eligible incoming raiders."),
        ("interactions", "Interaction shoutouts", "Enable all configured whitelist interaction triggers."),
        ("chat", "Chat shoutouts", "Trigger when a whitelisted user chats."),
        ("redeem", "Redemption shoutouts", "Trigger when a whitelisted user redeems Channel Points."),
        ("subscription", "Subscription shoutouts", "Trigger when a whitelisted user subscribes or resubscribes, including Prime."),
        ("gift", "Gift subscription shoutouts", "Shout out the whitelisted person gifting subscriptions, not each recipient."),
        ("bits", "Bits shoutouts", "Trigger when a whitelisted user cheers Bits."),
        ("streak", "Shared streak shoutouts", "Trigger when a whitelisted user shares a watch or subscription streak."),
        ("require_following", "Require following", "You must follow the incoming raider. All enabled raid requirements must match."),
        ("require_team", "Require stream team", "The incoming raider must share a Twitch stream team with your channel."),
        ("require_partner", "Require partner", "The incoming raider must be a Twitch Partner."),
        ("require_list", "Require whitelist", "The incoming raider must be in your automatic-shoutout whitelist."),
        ("native", "Native Twitch shoutouts", "Queue Twitch shoutouts using the existing Twitch cooldowns."),
        ("chat_message", "Shoutout chat messages", "Send a shoutout message in chat."),
    )
) + tuple(
    ProfileSettingDefinition(f"automatic_shoutouts.{name}", AUTOMATIC_SHOUTOUT_GROUP, label, description,
        value_type="integer", minimum=minimum, maximum=maximum, rows=1)
    for name, label, description, minimum, maximum in (
        ("minimum_viewers", "Minimum raid viewers", "Additional requirement for raids only. Default: 0.", 0, 10000000),
        ("cooldown_minutes", "Automatic shoutout cooldown", "Legacy saved value. Automatic shoutouts are limited to once per live stream.", 1, 1440),
    )
) + tuple(
    ProfileSettingDefinition(f"automatic_shoutouts.{name}", AUTOMATIC_SHOUTOUT_GROUP, label,
        "One Twitch username per line. Type a name to see suggestions.", value_type="usernames", maximum_length=4000, rows=4)
    for name, label in (("users", "Whitelisted users"), ("blacklist", "Incoming raid blacklist"))
) + tuple(
    ProfileSettingDefinition(f"automatic_shoutouts.{name}", AUTOMATIC_SHOUTOUT_GROUP, label,
        "Optional custom message. Use {username}, {game_name}, {channel_url}, {viewer_count}, {amount}, or {trigger}. Leave empty to use the standard shoutout message.")
    for name, label in (("raid_message", "Incoming raid shoutout message"), ("event_message", "Whitelist shoutout message"))
)

PROFILE_SETTINGS_BY_KEY = {definition.key: definition for definition in PROFILE_SETTING_DEFINITIONS}
DEVELOPER_PROFILE_MIGRATION_VERSION = 2


class ProfileSettingsService:

    def __init__(self, db):
        self._settings_lock = asyncio.Lock()
        self.db = db
        self.overrides: dict[str, dict[str, str | int]] = {}
        self.protected_users: dict[str, dict[str, ProtectedUser]] = {}
        self.base_profiles: dict[str, ChannelProfile] = {}

    async def setup(self) -> None:
        query = """
        CREATE TABLE IF NOT EXISTS channel_profile_overrides (
            broadcaster_id TEXT NOT NULL,
            setting_name TEXT NOT NULL,
            setting_value TEXT NOT NULL,
            updated_by TEXT,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (broadcaster_id, setting_name)
        )
        """
        migration_query = """
        CREATE TABLE IF NOT EXISTS channel_profile_migrations (
            broadcaster_id TEXT PRIMARY KEY,
            migration_version INTEGER NOT NULL,
            migrated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
        protected_users_query = """
        CREATE TABLE IF NOT EXISTS channel_protected_users (
            broadcaster_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            login TEXT NOT NULL,
            display_name TEXT NOT NULL,
            added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (broadcaster_id, user_id)
        )
        """

        async with self.db.acquire() as connection:
            await connection.execute(query)
            await connection.execute(migration_query)
            await connection.execute(protected_users_query)

        await self.migrate_automatic_shoutout_settings()
        await self.load_overrides()
        await self.load_protected_users()
        LOGGER.info("[Profiles] Loaded database profile overrides for %d broadcaster(s).", len(self.overrides))

    async def migrate_automatic_shoutout_settings(self) -> None:
        # Preserve the old text, while an explicitly saved shoutout template wins.
        from storage.transactions import immediate_transaction
        async with self.db.acquire() as connection:
            async with immediate_transaction(connection):
                await connection.execute("""
                    INSERT INTO channel_profile_overrides
                        (broadcaster_id, setting_name, setting_value, updated_by, updated_at)
                    SELECT broadcaster_id, 'automatic_shoutouts.raid_message',
                        REPLACE(setting_value, '{raider_name}', '{username}'), updated_by, updated_at
                    FROM channel_profile_overrides WHERE setting_name = 'raid_messages.incoming'
                    ON CONFLICT(broadcaster_id, setting_name) DO NOTHING
                """)
                await connection.execute("DELETE FROM channel_profile_overrides WHERE setting_name = 'raid_messages.incoming'")
                await connection.execute("DELETE FROM channel_profile_overrides WHERE setting_name IN ('automatic_shoutouts.minimum_bits', 'automatic_shoutouts.minimum_gifts')")

    async def load_overrides(self) -> None:
        query = """
        SELECT broadcaster_id, setting_name, setting_value, updated_by
        FROM channel_profile_overrides
        """

        async with self.db.acquire() as connection:
            rows = await connection.fetchall(query)

        loaded: dict[str, dict[str, str | int]] = {}

        for row in rows:
            # Seeded developer defaults should follow the current code; preserve user edits.
            if row["updated_by"] == "developer-profile-migration" and row["setting_name"] in {"points.display_name", *(f"points.messages.{name}" for name in LOYALTY_RESPONSE_LABELS)}:
                continue
            definition = PROFILE_SETTINGS_BY_KEY.get(row["setting_name"])

            if definition is None:
                LOGGER.warning("[Profiles] Ignoring unknown profile setting %s.", row["setting_name"])
                continue

            try:
                value = self.deserialize_value(definition, row["setting_value"])
            except (TypeError, ValueError):
                LOGGER.warning("[Profiles] Ignoring invalid profile setting %s for broadcaster %s.", row["setting_name"], row["broadcaster_id"])
                continue

            loaded.setdefault(str(row["broadcaster_id"]), {})[definition.key] = value

        self.overrides = loaded

    async def load_protected_users(self) -> None:
        async with self.db.acquire() as connection:
            rows = await connection.fetchall(
                """
                SELECT broadcaster_id, user_id, login, display_name
                FROM channel_protected_users
                ORDER BY display_name COLLATE NOCASE, user_id
                """
            )

        loaded: dict[str, dict[str, ProtectedUser]] = {}

        for row in rows:
            broadcaster_id = str(row["broadcaster_id"])
            user = ProtectedUser(
                user_id=str(row["user_id"]),
                login=str(row["login"]),
                display_name=str(row["display_name"])
            )
            loaded.setdefault(broadcaster_id, {})[user.user_id] = user

        self.protected_users = loaded

    def get_added_protected_users(self, broadcaster_id: str) -> tuple[ProtectedUser, ...]:
        users = self.protected_users.get(str(broadcaster_id), {}).values()
        return tuple(sorted(users, key=lambda user: (user.display_name.casefold(), user.user_id)))

    def get_default_protected_user_ids(self, broadcaster_id: str) -> tuple[str, ...]:
        profile = self.base_profiles.get(str(broadcaster_id))
        return profile.protected_user_ids if profile is not None else ()

    async def add_protected_user(self, broadcaster_id: str, user_id: str, login: str, display_name: str) -> ProtectedUser:
        broadcaster_id = str(broadcaster_id)
        user = ProtectedUser(str(user_id), login.casefold(), display_name)

        async with self.db.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO channel_protected_users (broadcaster_id, user_id, login, display_name, added_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET
                    login = excluded.login,
                    display_name = excluded.display_name
                """,
                (broadcaster_id, user.user_id, user.login, user.display_name)
            )

        self.protected_users.setdefault(broadcaster_id, {})[user.user_id] = user
        self.refresh_active_profile(broadcaster_id)
        LOGGER.info("[Profiles] Added protected user %s (%s) for broadcaster %s.", user.display_name, user.user_id, broadcaster_id)
        return user

    async def remove_protected_user(self, broadcaster_id: str, user_id: str) -> bool:
        broadcaster_id = str(broadcaster_id)
        user_id = str(user_id)

        if user_id in self.get_default_protected_user_ids(broadcaster_id):
            raise ValueError("Channel-default protected users cannot be removed from the dashboard.")

        channel_users = self.protected_users.get(broadcaster_id, {})
        removed = user_id in channel_users

        if not removed:
            return False

        async with self.db.acquire() as connection:
            await connection.execute(
                "DELETE FROM channel_protected_users WHERE broadcaster_id = ? AND user_id = ?",
                (broadcaster_id, user_id)
            )

        channel_users.pop(user_id, None)
        self.refresh_active_profile(broadcaster_id)
        LOGGER.info("[Profiles] Removed protected user %s for broadcaster %s.", user_id, broadcaster_id)

        return True

    async def migrate_developer_profile(self, broadcaster_id: str, profile: ChannelProfile) -> bool:
        broadcaster_id = str(broadcaster_id)
        query = "SELECT migration_version FROM channel_profile_migrations WHERE broadcaster_id = ?"

        async with self.db.acquire() as connection:
            row = await connection.fetchone(query, (broadcaster_id,))

            if row and int(row["migration_version"]) >= DEVELOPER_PROFILE_MIGRATION_VERSION:
                return False

            for definition in PROFILE_SETTING_DEFINITIONS:
                value = self.get_profile_value(profile, definition.key)
                await connection.execute(
                    """
                    INSERT INTO channel_profile_overrides (broadcaster_id, setting_name, setting_value, updated_by, updated_at)
                    VALUES (?, ?, ?, 'developer-profile-migration', CURRENT_TIMESTAMP)
                    ON CONFLICT(broadcaster_id, setting_name) DO NOTHING
                    """,
                    (broadcaster_id, definition.key, self.serialize_value(value))
                )

            await connection.execute(
                """
                INSERT INTO channel_profile_migrations (broadcaster_id, migration_version, migrated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(broadcaster_id) DO UPDATE SET
                    migration_version = excluded.migration_version,
                    migrated_at = CURRENT_TIMESTAMP
                """,
                (broadcaster_id, DEVELOPER_PROFILE_MIGRATION_VERSION)
            )

        await self.load_overrides()
        LOGGER.info("[Profiles] Migrated editable developer profile defaults for broadcaster %s.", broadcaster_id)
        return True

    async def set_override(self, broadcaster_id: str, setting_name: str, raw_value: str, updated_by: str) -> ProfileSettingState:
        async with self._settings_lock:
            return await self._set_override(broadcaster_id, setting_name, raw_value, updated_by)

    async def set_automatic_shoutout_user(self, broadcaster_id: str, login: str, enabled: bool, updated_by: str) -> None:
        async with self._settings_lock:
            state = self.get_setting_state(broadcaster_id, "automatic_shoutouts.users")
            users = set(state.effective_value.casefold().split())
            if enabled:
                users.add(login.casefold())
            else:
                users.discard(login.casefold())
            await self._set_override(broadcaster_id, "automatic_shoutouts.users", "\n".join(sorted(users)), updated_by)

    async def import_automatic_shoutout_lists(self, broadcaster_id: str, lists: dict[str, list[str]], replace: bool, updated_by: str) -> None:
        async with self._settings_lock:
            values = {}
            for key, users in lists.items():
                if key not in {"automatic_shoutouts.users", "automatic_shoutouts.blacklist"}:
                    raise ValueError("Unsupported shoutout list.")
                existing = set() if replace else set(str(self.get_setting_state(broadcaster_id, key).effective_value).split())
                values[key] = self.validate_value(self.get_definition(key), "\n".join(sorted(existing | set(users))))
            async with self.db.acquire() as connection:
                await connection.execute("BEGIN")
                try:
                    await connection.executemany(
                        "INSERT INTO channel_profile_overrides (broadcaster_id, setting_name, setting_value, updated_by, updated_at) "
                        "VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP) ON CONFLICT(broadcaster_id, setting_name) DO UPDATE SET "
                        "setting_value=excluded.setting_value, updated_by=excluded.updated_by, updated_at=CURRENT_TIMESTAMP",
                        [(str(broadcaster_id), key, self.serialize_value(value), updated_by) for key, value in values.items()])
                    await connection.execute("COMMIT")
                except BaseException:
                    await connection.execute("ROLLBACK")
                    raise
            self.overrides.setdefault(str(broadcaster_id), {}).update(values)
            self.refresh_active_profile(str(broadcaster_id))

    async def set_automatic_shoutouts(self, broadcaster_id: str, values: dict[str, str], updated_by: str) -> None:
        definitions = [definition for definition in PROFILE_SETTING_DEFINITIONS if definition.key.startswith("automatic_shoutouts.")]
        if set(values) != {definition.key for definition in definitions}:
            raise ValueError("Submit all automatic shoutout settings together.")
        parsed = {definition.key: self.validate_value(definition, values[definition.key]) for definition in definitions}
        broadcaster_id = str(broadcaster_id)
        async with self._settings_lock:
            async with self.db.acquire() as connection:
                await connection.execute("BEGIN")
                try:
                    await connection.executemany(
                        "INSERT INTO channel_profile_overrides (broadcaster_id, setting_name, setting_value, updated_by, updated_at) "
                        "VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP) ON CONFLICT(broadcaster_id, setting_name) DO UPDATE SET "
                        "setting_value=excluded.setting_value, updated_by=excluded.updated_by, updated_at=CURRENT_TIMESTAMP",
                        [(broadcaster_id, key, self.serialize_value(value), updated_by) for key, value in parsed.items()])
                    await connection.execute("COMMIT")
                except BaseException:
                    await connection.execute("ROLLBACK")
                    raise
            self.overrides.setdefault(broadcaster_id, {}).update(parsed)
            self.refresh_active_profile(broadcaster_id)

    async def _set_override(self, broadcaster_id: str, setting_name: str, raw_value: str, updated_by: str) -> ProfileSettingState:
        broadcaster_id = str(broadcaster_id)
        definition = self.get_definition(setting_name)
        value = self.validate_value(definition, raw_value)
        query = """
        INSERT INTO channel_profile_overrides (broadcaster_id, setting_name, setting_value, updated_by, updated_at)
        VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(broadcaster_id, setting_name) DO UPDATE SET
            setting_value = excluded.setting_value,
            updated_by = excluded.updated_by,
            updated_at = CURRENT_TIMESTAMP
        """

        async with self.db.acquire() as connection:
            await connection.execute(query, (broadcaster_id, setting_name, self.serialize_value(value), updated_by))

        self.overrides.setdefault(broadcaster_id, {})[setting_name] = value
        self.refresh_active_profile(broadcaster_id)
        return self.get_setting_state(broadcaster_id, setting_name)

    async def clear_override(self, broadcaster_id: str, setting_name: str, updated_by: str) -> ProfileSettingState:
        async with self._settings_lock:
            return await self._clear_override(broadcaster_id, setting_name, updated_by)

    async def _clear_override(self, broadcaster_id: str, setting_name: str, updated_by: str) -> ProfileSettingState:
        broadcaster_id = str(broadcaster_id)
        self.get_definition(setting_name)

        async with self.db.acquire() as connection:
            await connection.execute("DELETE FROM channel_profile_overrides WHERE broadcaster_id = ? AND setting_name = ?", (broadcaster_id, setting_name))

        channel_overrides = self.overrides.get(broadcaster_id, {})
        channel_overrides.pop(setting_name, None)
        self.refresh_active_profile(broadcaster_id)
        LOGGER.info("[Profiles] Cleared profile setting %s for broadcaster %s by %s.", setting_name, broadcaster_id, updated_by)
        return self.get_setting_state(broadcaster_id, setting_name)

    async def invalidate_league_identity(self, broadcaster_id: str, expected: LeagueConfig) -> bool:
        """Clear a confirmed obsolete ID without overwriting a newer dashboard edit."""
        from bot.profiles import get_active_profile
        from storage.transactions import immediate_transaction

        broadcaster_id = str(broadcaster_id)
        async with self._settings_lock:
            profile = get_active_profile(broadcaster_id)
            if profile is None or (
                profile.league.game_name, profile.league.tag_line, profile.league.region
            ) != (expected.game_name, expected.tag_line, expected.region):
                return False
            async with self.db.acquire() as connection:
                async with immediate_transaction(connection):
                    for key in ("league.game_name", "league.tag_line"):
                        await connection.execute(
                            """INSERT INTO channel_profile_overrides
                            (broadcaster_id, setting_name, setting_value, updated_by, updated_at)
                            VALUES (?, ?, ?, 'league-account-not-found', CURRENT_TIMESTAMP)
                            ON CONFLICT(broadcaster_id, setting_name) DO UPDATE SET
                            setting_value = excluded.setting_value,
                            updated_by = excluded.updated_by, updated_at = CURRENT_TIMESTAMP""",
                            (broadcaster_id, key, self.serialize_value(""))
                        )
            self.overrides.setdefault(broadcaster_id, {}).update({
                "league.game_name": "", "league.tag_line": ""
            })
            self.refresh_active_profile(broadcaster_id)
            return True

    def apply_overrides(self, broadcaster_id: str, profile: ChannelProfile) -> ChannelProfile:
        broadcaster_id = str(broadcaster_id)
        self.base_profiles[broadcaster_id] = profile
        default_messages = PointsMessages()
        fixed_messages = {field.name: getattr(default_messages, field.name) for field in fields(PointsMessages) if field.name not in LOYALTY_RESPONSE_LABELS}
        messages = replace(profile.points.messages, **fixed_messages)
        automatic = profile.automatic_shoutouts
        if not automatic.raid_message and profile.raid_messages.incoming:
            automatic = replace(automatic, raid_message=profile.raid_messages.incoming.replace('{raider_name}', '{username}'))
        effective_profile = replace(profile, points=replace(profile.points, messages=messages), automatic_shoutouts=automatic)

        for setting_name, value in self.overrides.get(broadcaster_id, {}).items():
            if setting_name in PROFILE_SETTINGS_BY_KEY:
                effective_profile = self.replace_profile_value(effective_profile, setting_name, value)

        if not effective_profile.points.display_name.strip():
            effective_profile = replace(effective_profile, points=replace(effective_profile.points, display_name="Points"))

        protected_user_ids = tuple(dict.fromkeys((
            *effective_profile.protected_user_ids,
            *self.protected_users.get(broadcaster_id, {})
        )))
        effective_profile = replace(effective_profile, protected_user_ids=protected_user_ids)
        return effective_profile

    def get_setting_groups(self, broadcaster_id: str, available_integrations: set[str] | None = None) -> dict[str, list[ProfileSettingState]]:
        groups: dict[str, list[ProfileSettingState]] = {}
        available_integrations = available_integrations or set()

        for definition in PROFILE_SETTING_DEFINITIONS:
            if definition.group in {"League of Legends", "Overwatch"} and definition.group.lower().split()[0] not in available_integrations:
                continue

            groups.setdefault(definition.group, []).append(self.get_setting_state(broadcaster_id, definition.key))

        return groups

    def refresh_active_profile(self, broadcaster_id: str) -> ChannelProfile | None:
        from bot.profiles import activate_profile

        broadcaster_id = str(broadcaster_id)
        base_profile = self.base_profiles.get(broadcaster_id)

        if base_profile is None:
            return None

        effective_profile = self.apply_overrides(broadcaster_id, base_profile)
        activate_profile(broadcaster_id, effective_profile)
        return effective_profile

    def get_setting_state(self, broadcaster_id: str, setting_name: str) -> ProfileSettingState:
        from bot.profiles import get_active_profile

        definition = self.get_definition(setting_name)
        profile = get_active_profile(str(broadcaster_id))

        if profile is None:
            raise ValueError("No active profile exists for this broadcaster.")

        effective_value = self.get_profile_value(profile, setting_name)
        override_value = self.overrides.get(str(broadcaster_id), {}).get(setting_name)
        default_profile = self.base_profiles.get(str(broadcaster_id), profile)
        default_value = self.get_profile_value(default_profile, setting_name)
        return ProfileSettingState(definition, default_value, override_value, effective_value)

    @staticmethod
    def get_definition(setting_name: str) -> ProfileSettingDefinition:
        definition = PROFILE_SETTINGS_BY_KEY.get(setting_name)

        if definition is None:
            raise ValueError("Unknown profile setting.")

        return definition

    @staticmethod
    def get_profile_value(profile: ChannelProfile, setting_name: str):
        value = profile

        for part in setting_name.split("."):
            value = getattr(value, part)

        if setting_name == "timer_messages":
            return format_timers(value)

        if isinstance(value, tuple):
            return "\n".join(str(item) for item in value)

        return value if value is not None else ""

    @classmethod
    def replace_profile_value(cls, profile: ChannelProfile, setting_name: str, value) -> ChannelProfile:
        parts = setting_name.split(".")

        if setting_name == "timer_messages":
            value = parse_timers(str(value))
        elif setting_name.startswith(("raid_bosses.names.", "raid_bosses.mini_names.")):
            value = tuple(str(value).splitlines())

        def replace_nested(current, remaining: list[str]):
            field = remaining[0]

            if len(remaining) == 1:
                return replace(current, **{field: value})

            return replace(current, **{field: replace_nested(getattr(current, field), remaining[1:])})

        return replace_nested(profile, parts)

    @staticmethod
    def validate_value(definition: ProfileSettingDefinition, raw_value: str) -> str | int:
        if definition.value_type == "choice":
            if raw_value not in definition.choices:
                raise ValueError(f"Choose a valid {definition.label.lower()}.")
            return raw_value
        if definition.key == "ad_announcement_message":
            if "\n" in raw_value or "\r" in raw_value:
                raise ValueError("Use a single line for the ad message.")
            for _, name, spec, conversion in Formatter().parse(raw_value):
                if name is not None and (name != "time" or spec or conversion):
                    raise ValueError("Use only {time} without formatting modifiers in the ad message.")
        if definition.value_type == "toggle":
            if raw_value not in {"0", "1"}:
                raise ValueError("Choose On or Off.")
            return int(raw_value)
        if definition.value_type == "usernames":
            names = list(dict.fromkeys(name.strip().lstrip("@").casefold() for name in raw_value.replace(",", "\n").splitlines() if name.strip()))
            if len(names) > 100 or any(not re.fullmatch(r"[a-z0-9_]{1,25}", name) for name in names):
                raise ValueError("Use up to 100 Twitch usernames, one per line.")
            return "\n".join(names)
        if definition.value_type == "integer":
            value = int(raw_value)

            if definition.minimum is not None and value < definition.minimum:
                raise ValueError(f"{definition.label} must be at least {definition.minimum}.")

            if definition.maximum is not None and value > definition.maximum:
                raise ValueError(f"{definition.label} must be at most {definition.maximum}.")

            return value

        if definition.key == "timer_messages":
            entries = parse_timers(raw_value)
            for entry in entries:
                if not isinstance(entry.message, str) or len(entry.message) > 500:
                    raise ValueError("Each timer message must be 500 characters or fewer.")
                if "\n" in entry.message or "\r" in entry.message:
                    raise ValueError("Each timer must contain a single message.")
            value = format_timers(tuple(replace(entry, message=entry.message.strip()) for entry in entries if entry.message.strip()))
            if len(value) > definition.maximum_length:
                raise ValueError("Timer messages are too long.")
            return value

        if definition.value_type == "names":
            names = [line.strip() for line in raw_value.splitlines() if line.strip()]
            if not names:
                raise ValueError(f"{definition.label} needs at least one name. Use Default to restore the channel names.")
            if any(len(name) > 100 for name in names):
                raise ValueError("Each boss name must be 100 characters or fewer.")
            value = "\n".join(names)
            if len(value) > definition.maximum_length:
                raise ValueError(f"{definition.label} must be {definition.maximum_length} characters or fewer.")
            return value

        value = raw_value.strip()
        if definition.key == "stream_start_messages":
            messages = [line.strip() for line in value.splitlines() if line.strip()]
            if len(messages) > 3 or any(len(line) > 500 for line in messages):
                raise ValueError("Enter up to three opening messages of 500 characters each.")
            value = "\n".join(messages)
        if definition.key in {"automatic_shoutouts.raid_message", "automatic_shoutouts.event_message"}:
            allowed = {"username", "game_name", "channel_url", "viewer_count", "amount", "trigger", "viewer_word"}
            for _, name, spec, conversion in Formatter().parse(value):
                if name is not None and (name not in allowed or spec or conversion):
                    raise ValueError("Use only the listed shoutout placeholders.")
        if definition.key == "points.display_name" and not value:
            value = "Points"

        if definition.value_type == "lines":
            messages = [line.strip() for line in value.splitlines() if line.strip()]

            if any(len(message) > 500 for message in messages):
                raise ValueError("Each timer message must be 500 characters or fewer.")

            value = "\n".join(messages)

        if len(value) > definition.maximum_length:
            raise ValueError(f"{definition.label} must be {definition.maximum_length} characters or fewer.")

        if definition.key in LOYALTY_PLACEHOLDERS:
            for _, name, spec, conversion in Formatter().parse(value):
                if name is not None and (name not in LOYALTY_PLACEHOLDERS[definition.key] or spec or conversion):
                    raise ValueError("Use only the listed placeholders without formatting modifiers.")
        if definition.group == LOYALTY_GROUP and ("\n" in value or "\r" in value):
            raise ValueError("Use a single line of text.")

        return value

    @staticmethod
    def serialize_value(value: str | int) -> str:
        return json.dumps(value)

    @staticmethod
    def deserialize_value(definition: ProfileSettingDefinition, stored_value: str) -> str | int:
        value = json.loads(stored_value)
        if definition.key.startswith("ad_"):
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                raise TypeError("Invalid ad setting.")
            return ProfileSettingsService.validate_value(definition, str(value))
        if definition.key.startswith("automatic_shoutouts."):
            if not isinstance(value, (str, int)) or isinstance(value, bool):
                raise TypeError("Invalid automatic shoutout setting.")
            return ProfileSettingsService.validate_value(definition, str(value))

        if definition.value_type == "integer" and not isinstance(value, int):
            raise TypeError("Expected an integer setting.")

        if definition.value_type in {"text", "lines", "names"} and not isinstance(value, str):
            raise TypeError("Expected a text setting.")

        if definition.value_type == "names":
            return ProfileSettingsService.validate_value(definition, value)

        return value
