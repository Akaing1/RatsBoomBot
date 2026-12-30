from rpg_minigame.rewards import minimum_main_boss_pool
import asyncio
import logging
import math
import random
import re
import unicodedata
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from rpg_minigame.live_mimic import LiveMimic
from rpg_minigame import mistletoe
from rpg_minigame.config import RaidBossConfig
from rpg_minigame.difficulty import HP_TIERS, load_difficulty, save_difficulty
from storage.transactions import immediate_transaction
from pets.passives import RAID_DAMAGE, RAID_PROFIT, RARE_DROP_CHANCE

LOGGER = logging.getLogger("RatBoomBot")
HEALTH_CHECKPOINT_MESSAGES = {
    25: "The hunters have finally managed to leave a dent in {boss_name}! 75% HP remains.",
    50: "{boss_name} is starting to falter! The hunters have forced the boss down to 50% HP.",
    75: "{boss_name} is on the ropes! Only 25% HP remains—finish the fight!"
}


def public_raid_status(boss_tier: str, status: str) -> str:
    """Use the extended main-boss outcomes without renaming smaller encounters."""
    if boss_tier == "main":
        return "cleared" if status == "defeated" else "concluded"

    return status


def raid_conclusion_message(event: "RaidBossEvent", damage_dealt: int, reward: int, *, expired: bool = False) -> str:
    stream_text = f" after {event.stream_limit} streams" if expired else ""

    if event.boss_tier == "main":
        return (
            f"{event.boss_name} has fled{stream_text} and will return again... "
            f"Hunters dealt {damage_dealt:,} damage, and {reward:,} points will be distributed based on contribution rank."
        )

    return (
        f"The hunt against {event.boss_name} has failed{stream_text}. "
        f"Hunters dealt {damage_dealt:,} damage and earned {reward:,} points based on contribution rank."
    )

BASIC_WEAPON_TYPES = {
    "basic_sword": "melee",
    "basic_bow": "ranged",
    "apprentice_tome": "magic"
}
REFINED_WEAPON_TYPES = {
    "refined_sword": "melee",
    "refined_bow": "ranged",
    "enchanted_tome": "magic"
}
MASTERWORK_WEAPON_TYPES = {
    "masterwork_sword": "melee",
    "masterwork_bow": "ranged",
    "archmage_grimoire": "magic"
}
OVERCLOCKED_WEAPON_TYPES = {
    "overclocked_sword": "melee",
    "overclocked_bow": "ranged",
    "overclocked_tome": "magic"
}
UNIQUE_WEAPON_TYPES = {
    "mythical_blade": "melee",
    "mythical_longbow": "ranged",
    "mythical_grimoire": "magic"
}
BLESSED_UNIQUE_WEAPON_TYPES = {
    "heavens_judgement": "all",
    "fools_dagger": "all",
    "obsidian_brutalizer": "all",
    "forgotten_daggers": "all",
    "branch_of_yggdrasil": "all"
}
STANDARD_WEAPON_TYPES = BASIC_WEAPON_TYPES | REFINED_WEAPON_TYPES | MASTERWORK_WEAPON_TYPES
SELLABLE_WEAPON_TYPES = STANDARD_WEAPON_TYPES | OVERCLOCKED_WEAPON_TYPES
WEAPON_TYPES = SELLABLE_WEAPON_TYPES | UNIQUE_WEAPON_TYPES | BLESSED_UNIQUE_WEAPON_TYPES
BOSS_TYPES = frozenset({"melee", "ranged", "magic"})
ALL_WEAPON_TYPE = "all"
ITEM_ALIASES = {"sword": "basic_sword", "bow": "basic_bow", "tome": "apprentice_tome", "spellbook": "apprentice_tome", "refined_tome": "enchanted_tome", "refined_spellbook": "enchanted_tome", "masterwork_tome": "archmage_grimoire", "masterwork_spellbook": "archmage_grimoire", "power": "potion", "power_potion": "potion", "secondwind": "second_wind", "lucky": "lucky_dice", "dice": "lucky_dice", "fool": "fools_card", "fool_card": "fools_card", "the_fools_card": "fools_card", "ancient": "ancient_pact", "pact": "ancient_pact", "flag": "flag_bearer", "flag_bearer": "flag_bearer", "flag_bearers_will": "flag_bearer", "blessing_of_the_gods": "blessing", "heaven": "heavens_judgement", "heavens_judgement": "heavens_judgement", "heaven's_judgement": "heavens_judgement", "fools_dagger": "fools_dagger", "the_fool's_dagger": "fools_dagger", "brutalizer": "obsidian_brutalizer", "faithless": "forgotten_daggers", "forgotten_daggers_of_the_faithless": "forgotten_daggers", "yggdrasil": "branch_of_yggdrasil", "archmage's_grimoire": "archmage_grimoire", "archmage’s_grimoire": "archmage_grimoire"}
ITEM_IGNORABLE_PATTERN = re.compile(r"[\u200B-\u200D\u2060\uFE00-\uFE0F\uFEFF\U000E0100-\U000E01EF]")
CONSUMABLE_COLUMNS = {
    "potion": "potion_attacks_remaining",
    "second_wind": "second_wind_charges",
    "berserk": "berserk_charges",
    "lucky_dice": "lucky_dice_charges",
    "fools_card": "fools_card_charges",
}
MAX_BUY_QUANTITY = 99
BUFF_ITEMS = frozenset({"potion", "second_wind", "berserk", "lucky_dice", "fools_card", "blessing", "ancient_pact", "flag_bearer"})
CRAFTING_RECIPES = {
    "refined_sword": "basic_sword", "refined_bow": "basic_bow", "enchanted_tome": "apprentice_tome",
    "masterwork_sword": "refined_sword", "masterwork_bow": "refined_bow", "archmage_grimoire": "enchanted_tome"
}
CRAFTING_FAMILIES = {
    "sword": (("masterwork_sword", "refined_sword"), ("refined_sword", "basic_sword")),
    "bow": (("masterwork_bow", "refined_bow"), ("refined_bow", "basic_bow")),
    "tome": (("archmage_grimoire", "enchanted_tome"), ("enchanted_tome", "apprentice_tome")),
    "magic": (("archmage_grimoire", "enchanted_tome"), ("enchanted_tome", "apprentice_tome"))
}


@dataclass(frozen=True)
class RaidBossEvent:
    id: int
    boss_name: str
    boss_type: str
    boss_tier: str
    max_hp: int
    current_hp: int
    reward_pool: int
    status: str
    stream_limit: int
    streams_used: int


@dataclass(frozen=True)
class RaidAttackResult:
    damage: int
    current_hp: int
    boss_name: str
    weapon: str | None
    potion_used: bool
    defeated: bool
    reward: int = 0
    error: str | None = None
    critical_hit: bool = False
    broken_weapon: str | None = None
    drops: tuple[tuple[str, str], ...] = ()
    buff_used: str | None = None
    blessing_active: bool = False
    ancient_pact_active: bool = False
    shattered_weapon: str | None = None
    lucky_dice_used: bool = False
    fools_card_points: int | None = None
    flag_bearer_activated: bool = False
    flag_bearer_bonus_damage: int = 0
    flag_bearer_username: str | None = None
    overdrive_attempted: bool = False
    overdrive_consumable: str | None = None
    weapon_passive: str | None = None
    weapon_passive_damage: int = 0
    weapon_passive_points: int = 0
    boss_tier: str | None = None


class RaidBossService(LiveMimic):
    # A name change must not split rewards or reorder tied damage.
    _CONTRIBUTORS = """
        SELECT user_id, MAX(username) AS username, SUM(damage) AS total_damage
        FROM raid_boss_contributions
        WHERE event_id = ?
        GROUP BY user_id
        ORDER BY total_damage DESC, user_id
    """

    @staticmethod
    def damage_range(config: RaidBossConfig, ancient_pact_active: bool, lucky_dice_uses: int) -> tuple[int, int]:
        standard_base_damage_max = config.base_damage_max + (config.ancient_pact_ceiling_bonus if ancient_pact_active else 0)
        base_damage_min = round(config.base_damage_min * config.lucky_dice_floor_multiplier ** lucky_dice_uses)
        base_damage_max = round(standard_base_damage_max * config.lucky_dice_ceiling_multiplier ** lucky_dice_uses)
        return base_damage_min, base_damage_max


    PRE_SPAWN_SECONDS = 10 * 60
    AUTOMATIC_WARNING_SECONDS = 20 * 60
    FIRST_REMINDER_SECONDS = 45 * 60
    REPEAT_REMINDER_SECONDS = 60 * 60
    REQUIRED_REMINDER_MESSAGES = 20

    def __init__(self, bot, db, chatter_stats=None, points=None, *, config_provider=None, enabled_provider=None, pets=None):
        self.bot = bot
        self.db = db
        self.chatter_stats = chatter_stats
        self.points = points
        self.pets = pets
        self.config_provider = config_provider
        self.enabled_provider = enabled_provider
        self._shared_inventory_lock = asyncio.Lock()
        self.holiday_clock = None
        self.spawn_tasks: dict[str, asyncio.Task] = {}
        self.reminder_tasks: dict[str, asyncio.Task] = {}
        self.reminder_message_counts: dict[str, int] = {}
        self.reminder_activity_events: dict[str, asyncio.Event] = {}

    def is_enabled(self, broadcaster_id: str) -> bool:
        """Check the host's live toggle, including channel/profile overrides."""
        return self.enabled_provider is None or self.enabled_provider(str(broadcaster_id))

    @staticmethod
    def inventory_scope(broadcaster_id: str, weapon: str) -> str:
        return "" if weapon in BLESSED_UNIQUE_WEAPON_TYPES else str(broadcaster_id)

    async def setup(self) -> None:
        LOGGER.info("[Raid Bosses] Raid boss storage is managed by database migrations.")

    @staticmethod
    def is_buff(item_id: str) -> bool:
        return item_id in BUFF_ITEMS

    @staticmethod
    def weapon_bonus_multiplier(weapon_type: str | None, boss_type: str, config: RaidBossConfig) -> float:
        if weapon_type == ALL_WEAPON_TYPE:
            return config.all_weapon_multiplier

        if weapon_type == boss_type:
            return config.weapon_multiplier

        return 1.0

    @staticmethod
    def weapon_max_durability(weapon: str, config: RaidBossConfig) -> int:
        if weapon in BLESSED_UNIQUE_WEAPON_TYPES:
            return config.blessed_unique_durability

        return config.overclocked_weapon_durability if weapon in OVERCLOCKED_WEAPON_TYPES else config.weapon_durability

    @staticmethod
    def weapon_repair_cost(weapon: str, config: RaidBossConfig) -> int:
        if weapon in BLESSED_UNIQUE_WEAPON_TYPES:
            return config.blessed_unique_repair_cost

        return config.overclocked_repair_cost if weapon in OVERCLOCKED_WEAPON_TYPES else config.repair_cost

    @staticmethod
    def weapon_sale_value(weapon: str, config: RaidBossConfig) -> int | None:
        if weapon in BASIC_WEAPON_TYPES:
            value = config.weapon_cost
        elif weapon in REFINED_WEAPON_TYPES:
            value = (config.weapon_cost * 2) + config.refined_crafting_cost
        elif weapon in MASTERWORK_WEAPON_TYPES:
            refined_value = (config.weapon_cost * 2) + config.refined_crafting_cost
            value = (refined_value * 2) + config.masterwork_crafting_cost
        elif weapon in OVERCLOCKED_WEAPON_TYPES:
            value = config.overclocked_weapon_cost
        else:
            return None

        return value // 2

    @staticmethod
    def apply_damage_multipliers(damage: int, multipliers: tuple[float, ...]) -> int:
        bonus = sum(multiplier - 1.0 for multiplier in multipliers)
        return round(damage * (1.0 + bonus))

    @staticmethod
    def contribution_reward_multiplier(rank: int, contributor_count: int) -> float:
        if rank <= max(1, math.ceil(contributor_count * 0.15)):
            return 1.5

        if rank <= math.ceil(contributor_count * 0.30):
            return 1.25

        if rank <= math.ceil(contributor_count * 0.50):
            return 1.10

        return 1.0

    async def stop(self) -> None:
        tasks = tuple(self.spawn_tasks.values()) + tuple(self.reminder_tasks.values())
        if self.holiday_clock is not None:
            tasks += (self.holiday_clock,)
            self.holiday_clock = None
        self.spawn_tasks.clear()
        self.reminder_tasks.clear()
        self.reminder_message_counts.clear()
        self.reminder_activity_events.clear()

        for task in tasks:
            task.cancel()

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def schedule_spawn(self, broadcaster_id: str, config: RaidBossConfig, boss_tier: str | None = None, boss_type: str | None = None, stream_id: str | None = None) -> bool:
        broadcaster_id = str(broadcaster_id)

        if not self.is_enabled(broadcaster_id):
            return False

        if broadcaster_id in self.spawn_tasks or await self.get_active_event(broadcaster_id) is not None:
            return False

        automatic = boss_tier is None or boss_type is None
        stream_id = str(stream_id or self._active_stream_id(broadcaster_id) or "manual")
        now = datetime.now(UTC)
        warning_at = now + timedelta(seconds=self.AUTOMATIC_WARNING_SECONDS if automatic else 0)
        spawn_at = warning_at + timedelta(seconds=self.PRE_SPAWN_SECONDS)
        await self._save_spawn_schedule(broadcaster_id, stream_id, boss_tier, boss_type, warning_at, spawn_at)
        task = asyncio.create_task(self._spawn_after_warning(broadcaster_id, config, boss_tier, boss_type, warning_at, spawn_at, False), name=f"raid-spawn-{broadcaster_id}")
        self.spawn_tasks[broadcaster_id] = task
        return True

    async def restore_session(self, broadcaster_id: str, stream_id: str, config: RaidBossConfig) -> None:
        broadcaster_id = str(broadcaster_id)

        if not self.is_enabled(broadcaster_id):
            await self.cancel_announcements(broadcaster_id)
            return
        stream_id = str(stream_id)
        active_event = await self.get_active_event(broadcaster_id)

        if active_event is not None:
            await self.register_stream(broadcaster_id, stream_id)
            await self.start_reminders(broadcaster_id, stream_id)
            return

        schedule = await self._get_schedule(broadcaster_id)

        if schedule is None or str(schedule["stream_id"]) != stream_id or schedule["spawn_at"] is None:
            await self.schedule_spawn(broadcaster_id, config, stream_id=stream_id)
            return

        warning_at = datetime.fromisoformat(str(schedule["warning_at"]))
        spawn_at = datetime.fromisoformat(str(schedule["spawn_at"]))
        boss_tier = str(schedule["boss_tier"]) if schedule["boss_tier"] is not None else None
        boss_type = str(schedule["boss_type"]) if schedule["boss_type"] is not None else None
        self.spawn_tasks[broadcaster_id] = asyncio.create_task(self._spawn_after_warning(broadcaster_id, config, boss_tier, boss_type, warning_at, spawn_at, bool(schedule["warning_sent"])), name=f"raid-spawn-{broadcaster_id}")

    async def cancel_announcements(self, broadcaster_id: str) -> None:
        broadcaster_id = str(broadcaster_id)
        self.reminder_message_counts.pop(broadcaster_id, None)
        self.reminder_activity_events.pop(broadcaster_id, None)

        for tasks in (self.spawn_tasks, self.reminder_tasks):
            task = tasks.pop(broadcaster_id, None)

            if task is not None:
                task.cancel()

        async with self.db.acquire() as connection:
            await connection.execute("DELETE FROM raid_boss_schedules WHERE broadcaster_id = ?", (broadcaster_id,))

    async def start_reminders(self, broadcaster_id: str, stream_id: str | None = None) -> None:
        broadcaster_id = str(broadcaster_id)

        if not self.is_enabled(broadcaster_id):
            await self.cancel_announcements(broadcaster_id)
            return
        existing = self.reminder_tasks.pop(broadcaster_id, None)

        if existing is not None:
            existing.cancel()

        schedule = await self._get_schedule(broadcaster_id)
        message_count = int(schedule["reminder_message_count"]) if schedule is not None else 0
        next_reminder_at = datetime.fromisoformat(str(schedule["next_reminder_at"])) if schedule is not None and schedule["next_reminder_at"] else datetime.now(UTC) + timedelta(seconds=self.FIRST_REMINDER_SECONDS)
        stream_id = str(stream_id or (schedule["stream_id"] if schedule is not None else self._active_stream_id(broadcaster_id) or "unknown"))
        await self._save_reminder_schedule(broadcaster_id, stream_id, next_reminder_at, message_count)
        self.reminder_message_counts[broadcaster_id] = message_count
        self.reminder_activity_events[broadcaster_id] = asyncio.Event()

        if message_count >= self.REQUIRED_REMINDER_MESSAGES:
            self.reminder_activity_events[broadcaster_id].set()

        self.reminder_tasks[broadcaster_id] = asyncio.create_task(self._reminder_loop(broadcaster_id), name=f"raid-reminders-{broadcaster_id}")

    async def track_message(self, payload) -> None:
        broadcaster_id = str(payload.broadcaster.id)

        if not self.is_enabled(broadcaster_id):
            if broadcaster_id in self.spawn_tasks or broadcaster_id in self.reminder_tasks:
                await self.cancel_announcements(broadcaster_id)
            return

        if mistletoe.START <= datetime.now(UTC) < mistletoe.END and self._active_stream_id(broadcaster_id):
            await self.gift_mimic_supplies(broadcaster_id, str(payload.chatter.id), payload.chatter.name)
        if broadcaster_id not in self.reminder_tasks:
            return

        current_count = self.reminder_message_counts.get(broadcaster_id, 0)

        if current_count >= self.REQUIRED_REMINDER_MESSAGES:
            return

        message_count = current_count + 1
        self.reminder_message_counts[broadcaster_id] = message_count

        async with self.db.acquire() as connection:
            await connection.execute("UPDATE raid_boss_schedules SET reminder_message_count = ? WHERE broadcaster_id = ?", (message_count, broadcaster_id))

        if message_count >= self.REQUIRED_REMINDER_MESSAGES:
            activity_event = self.reminder_activity_events.get(broadcaster_id)

            if activity_event is not None:
                activity_event.set()

    async def _spawn_after_warning(self, broadcaster_id: str, config: RaidBossConfig, boss_tier: str | None, boss_type: str | None, warning_at: datetime, spawn_at: datetime, warning_sent: bool) -> None:
        try:
            warning_delay = max(0.0, (warning_at - datetime.now(UTC)).total_seconds())

            if warning_delay:
                await self._sleep_until(warning_at)

            if not self.is_enabled(broadcaster_id):
                return

            if not warning_sent and datetime.now(UTC) < spawn_at:
                await self._send_message(broadcaster_id, "A dangerous presence is approaching... Prepare for Boss Hunt in 10 minutes!")

                async with self.db.acquire() as connection:
                    await connection.execute("UPDATE raid_boss_schedules SET warning_sent = 1 WHERE broadcaster_id = ?", (broadcaster_id,))

            await self._sleep_until(spawn_at)

            if not self.is_enabled(broadcaster_id):
                return

            # A streamer may edit names while a spawn is already scheduled.
            current_config = self.config_provider(broadcaster_id) if self.config_provider is not None else None
            if current_config is not None:
                config = current_config

            automatic = boss_tier is None or boss_type is None
            event = await self.spawn_automatic(broadcaster_id, config) if automatic else await self.spawn(broadcaster_id, str(boss_type), config, str(boss_tier))

            if event is None:
                return

            active_session = self.bot.services.stream_logs.active_sessions.get(broadcaster_id)

            if active_session is not None:
                await self.register_stream(broadcaster_id, str(active_session.stream_id))

            stream_id = str(active_session.stream_id) if active_session is not None else str(self._active_stream_id(broadcaster_id) or "manual")
            await self._save_reminder_schedule(broadcaster_id, stream_id, datetime.now(UTC) + timedelta(seconds=self.FIRST_REMINDER_SECONDS), 0)
            await self.send_announcement(broadcaster_id, self._spawn_message(event), "orange")
            await self.start_reminders(broadcaster_id, stream_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("[Raid Bosses] Scheduled spawn failed for broadcaster %s.", broadcaster_id)
        finally:
            if self.spawn_tasks.get(broadcaster_id) is asyncio.current_task():
                self.spawn_tasks.pop(broadcaster_id, None)

    async def _reminder_loop(self, broadcaster_id: str) -> None:
        try:
            while True:
                if not self.is_enabled(broadcaster_id):
                    return

                event = await self.get_active_event(broadcaster_id)

                if event is None:
                    return

                schedule = await self._get_schedule(broadcaster_id)
                next_reminder_at = datetime.fromisoformat(str(schedule["next_reminder_at"])) if schedule is not None and schedule["next_reminder_at"] else datetime.now(UTC)
                await self._sleep_until(next_reminder_at)
                if not self.is_enabled(broadcaster_id):
                    return
                await self._wait_for_reminder_activity(broadcaster_id)
                if not self.is_enabled(broadcaster_id):
                    return
                event = await self.get_active_event(broadcaster_id)

                if event is None:
                    return

                await self.send_announcement(broadcaster_id, self._reminder_message(event), "purple")
                self.reminder_message_counts[broadcaster_id] = 0
                self.reminder_activity_events[broadcaster_id].clear()
                next_reminder_at = datetime.now(UTC) + timedelta(seconds=self.REPEAT_REMINDER_SECONDS)
                stream_id = str(schedule["stream_id"]) if schedule is not None else str(self._active_stream_id(broadcaster_id) or "unknown")
                await self._save_reminder_schedule(broadcaster_id, stream_id, next_reminder_at, 0)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("[Raid Bosses] Reminder loop failed for broadcaster %s.", broadcaster_id)
        finally:
            if self.reminder_tasks.get(broadcaster_id) is asyncio.current_task():
                self.reminder_tasks.pop(broadcaster_id, None)
                self.reminder_message_counts.pop(broadcaster_id, None)
                self.reminder_activity_events.pop(broadcaster_id, None)

    async def _wait_for_reminder_activity(self, broadcaster_id: str) -> None:
        if self.reminder_message_counts.get(broadcaster_id, 0) >= self.REQUIRED_REMINDER_MESSAGES:
            return

        activity_event = self.reminder_activity_events.get(broadcaster_id)

        if activity_event is None:
            activity_event = asyncio.Event()
            self.reminder_activity_events[broadcaster_id] = activity_event

        await activity_event.wait()

    @staticmethod
    async def _sleep_until(target: datetime) -> None:
        await asyncio.sleep(max(0.0, (target - datetime.now(UTC)).total_seconds()))

    def _active_stream_id(self, broadcaster_id: str) -> str | None:
        services = getattr(self.bot, "services", None)
        stream_logs = getattr(services, "stream_logs", None)
        active_sessions = getattr(stream_logs, "active_sessions", {})
        session = active_sessions.get(str(broadcaster_id))
        return str(session.stream_id) if session is not None else None

    async def _live_chatter_count(self, broadcaster_id: str) -> int:
        if self.bot is None:
            return 0

        try:
            broadcaster = self.bot.create_partialuser(str(broadcaster_id))
            chatters = await broadcaster.fetch_chatters(moderator=str(self.bot.user.id), first=1000, max_results=None)
            count = 0
            async for _ in chatters.users:
                count += 1
            return count
        except Exception:
            LOGGER.warning("[Raid Bosses] Could not fetch live chatter count for broadcaster %s.", broadcaster_id, exc_info=True)
            return 0

    async def _get_schedule(self, broadcaster_id: str):
        async with self.db.acquire() as connection:
            return await connection.fetchone("SELECT * FROM raid_boss_schedules WHERE broadcaster_id = ?", (str(broadcaster_id),))

    async def _save_spawn_schedule(self, broadcaster_id: str, stream_id: str, boss_tier: str | None, boss_type: str | None, warning_at: datetime, spawn_at: datetime) -> None:
        query = """
        INSERT INTO raid_boss_schedules (broadcaster_id, stream_id, boss_tier, boss_type, warning_at, warning_sent, spawn_at)
        VALUES (?, ?, ?, ?, ?, 0, ?)
        ON CONFLICT(broadcaster_id) DO UPDATE SET
            stream_id = excluded.stream_id,
            boss_tier = excluded.boss_tier,
            boss_type = excluded.boss_type,
            warning_at = excluded.warning_at,
            warning_sent = 0,
            spawn_at = excluded.spawn_at,
            next_reminder_at = NULL,
            reminder_message_count = 0
        """

        async with self.db.acquire() as connection:
            await connection.execute(query, (broadcaster_id, stream_id, boss_tier, boss_type, warning_at.isoformat(), spawn_at.isoformat()))

    async def _save_reminder_schedule(self, broadcaster_id: str, stream_id: str, next_reminder_at: datetime, message_count: int) -> None:
        query = """
        INSERT INTO raid_boss_schedules (broadcaster_id, stream_id, next_reminder_at, reminder_message_count)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(broadcaster_id) DO UPDATE SET
            stream_id = excluded.stream_id,
            warning_at = NULL,
            spawn_at = NULL,
            next_reminder_at = excluded.next_reminder_at,
            reminder_message_count = excluded.reminder_message_count
        """

        async with self.db.acquire() as connection:
            await connection.execute(query, (broadcaster_id, stream_id, next_reminder_at.isoformat(), message_count))

    async def _send_message(self, broadcaster_id: str, message: str) -> None:
        if not self.is_enabled(broadcaster_id):
            return
        channel = self.bot.create_partialuser(str(broadcaster_id))
        await self.bot.services.chat_identity.send_message(channel, message)

    async def send_announcement(self, broadcaster_id: str, message: str, color: str) -> None:
        if self.bot is None or not self.is_enabled(broadcaster_id):
            return

        channel = self.bot.create_partialuser(str(broadcaster_id))

        try:
            await self.bot.services.chat_identity.send_announcement(channel, message, color)
        except Exception:
            LOGGER.warning("[Raid Bosses] Could not send a raid announcement for broadcaster %s. Falling back to a chat message.", broadcaster_id, exc_info=True, extra={"broadcaster_id": str(broadcaster_id)})
            await self._send_message(broadcaster_id, message)

    @staticmethod
    def _spawn_message(event: RaidBossEvent) -> str:
        if event.boss_tier == "tutorial":
            return f"{event.boss_name} [Tutorial Boss / {event.boss_type.title()}] has appeared with {event.max_hp:,} HP and will remain until defeated! Everyone gets one !raid attack per stream."

        return f"{event.boss_name} [{event.boss_tier.title()} Boss / {event.boss_type.title()}] has appeared with {event.max_hp:,} HP for {event.stream_limit} streams! Everyone gets one !raid attack per stream."

    @staticmethod
    def _reminder_message(event: RaidBossEvent) -> str:
        if event.boss_tier == "mimic":
            return f"Holiday Boss Hunt: Mistletoe Mimic has {event.current_hp:,} HP shared across channels! Chat for two Power Potion uses and a Second Wind, then use !raid attack."
        percent = event.current_hp / event.max_hp * 100
        return f"Boss Hunt reminder: {event.boss_name} has {event.current_hp:,}/{event.max_hp:,} HP remaining ({percent:.1f}%). Use !raid attack before the stream ends!"

    async def get_active_event(self, broadcaster_id: str) -> RaidBossEvent | None:
        query = """
        SELECT id, boss_name, boss_type, boss_tier, max_hp, current_hp, reward_pool, status,
               stream_limit,
               (SELECT COUNT(*) FROM raid_boss_streams WHERE event_id = raid_boss_events.id) AS streams_used
        FROM raid_boss_events
        WHERE (broadcaster_id = ? OR id=(SELECT event_id FROM mimic_channels WHERE broadcaster_id=?))
          AND status = 'active'
        LIMIT 1
        """

        async with self.db.acquire() as connection:
            row = await connection.fetchone(query, (str(broadcaster_id), str(broadcaster_id)))

        return self._event_from_row(row) if row else None

    async def has_completed_tutorial(self, broadcaster_id: str) -> bool:
        async with self.db.acquire() as connection:
            row = await connection.fetchone("SELECT tutorial_completed FROM raid_boss_channel_state WHERE broadcaster_id = ?", (str(broadcaster_id),))

        return bool(row and row["tutorial_completed"])

    async def spawn_automatic(self, broadcaster_id: str, config: RaidBossConfig) -> RaidBossEvent | None:
        if not self.is_enabled(broadcaster_id):
            return None
        if not config.automatic_spawning_enabled or not await self.has_completed_tutorial(broadcaster_id):
            return None

        if await self.get_active_event(broadcaster_id) is not None:
            return None

        async with self.db.acquire() as connection:
            row = await connection.fetchone("SELECT consecutive_mini_bosses FROM raid_boss_channel_state WHERE broadcaster_id = ?", (str(broadcaster_id),))

        consecutive_minis = int(row["consecutive_mini_bosses"]) if row else 0
        main_chance = 0.0

        main_boss_guaranteed = consecutive_minis >= config.main_boss_guaranteed_after_minis

        if main_boss_guaranteed:
            main_chance = 1.0
        elif consecutive_minis == 4:
            main_chance = config.main_boss_chance_after_four_minis
        elif consecutive_minis == 3:
            main_chance = config.main_boss_chance_after_three_minis

        boss_tier = "main" if main_boss_guaranteed or random.random() < main_chance else "mini"
        event = await self.spawn(broadcaster_id, random.choice(tuple(BASIC_WEAPON_TYPES.values())), config, boss_tier)

        if event is None:
            return None

        next_mini_count = 0 if boss_tier == "main" else consecutive_minis + 1

        async with self.db.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO raid_boss_channel_state (broadcaster_id, consecutive_mini_bosses)
                VALUES (?, ?)
                ON CONFLICT(broadcaster_id) DO UPDATE SET consecutive_mini_bosses = excluded.consecutive_mini_bosses
                """,
                (str(broadcaster_id), next_mini_count)
            )

        LOGGER.info("[Raid Bosses] Automatic cycle selected a %s boss for broadcaster %s after %d consecutive mini bosses.", boss_tier, broadcaster_id, consecutive_minis)
        return event

    async def spawn(self, broadcaster_id: str, boss_type: str, config: RaidBossConfig, boss_tier: str = "main") -> RaidBossEvent | None:
        if not self.is_enabled(broadcaster_id):
            return None
        boss_type = boss_type.lower()
        boss_tier = boss_tier.lower()
        active_event = await self.get_active_event(broadcaster_id)

        if boss_type not in BOSS_TYPES or boss_tier not in {"mini", "main", "tutorial"} or active_event is not None:
            return None

        if boss_tier == "tutorial" and (not config.tutorial_enabled or await self.has_completed_tutorial(broadcaster_id)):
            return None

        if boss_tier == "tutorial":
            boss_name = config.tutorial_name
            max_hp = config.tutorial_hp
            final_hit_reward = config.mini_final_hit_reward
            stream_limit = config.tutorial_duration_streams
        elif boss_tier == "mini":
            boss_name = random.choice(config.mini_names.choices_for(boss_type))
            async with self.db.acquire() as connection:
                async with immediate_transaction(connection):
                    difficulty = await load_difficulty(connection, broadcaster_id)
            hp_pool, weights = difficulty.rolls()
            max_hp = random.choices(hp_pool, weights=weights, k=1)[0]
            LOGGER.info("[Raid Bosses] Mini HP selection for broadcaster %s: base=%d, HP=%s, weights=%s, selected=%d.", broadcaster_id, HP_TIERS[difficulty.base_tier], hp_pool, weights, max_hp)
            final_hit_reward = config.mini_final_hit_reward
            stream_limit = config.mini_duration_streams
        else:
            boss_name = random.choice(config.names.choices_for(boss_type))
            max_hp = config.max_hp
            final_hit_reward = config.final_hit_reward
            stream_limit = config.duration_streams

        reward_pool = round(max_hp * config.reward_points_per_hp)

        now = datetime.now(UTC)
        query = """
        INSERT INTO raid_boss_events (
            broadcaster_id, boss_name, boss_type, boss_tier, max_hp, current_hp,
            reward_pool, final_hit_reward, stream_limit, spawned_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id, boss_name, boss_type, boss_tier, max_hp, current_hp, reward_pool, status,
                  stream_limit, 0 AS streams_used
        """
        values = (
            str(broadcaster_id), boss_name, boss_type, boss_tier, max_hp, max_hp,
            reward_pool, final_hit_reward, stream_limit, now.isoformat()
        )

        async with self.db.acquire() as connection:
            row = await connection.fetchone(query, values)

        LOGGER.info("[Raid Bosses] Spawned %s %s for broadcaster %s.", boss_tier, boss_name, broadcaster_id)
        return self._event_from_row(row)

    async def attack(self, broadcaster_id: str, stream_id: str, user_id: str, username: str, config: RaidBossConfig) -> RaidAttackResult:
        # Shared weapons may be equipped in multiple live channels. Serialize
        # damage reads and durability consumption, including flag-bearer weapons.
        async with self._shared_inventory_lock:
            return await self._attack(broadcaster_id, stream_id, user_id, username, config)

    async def _attack(self, broadcaster_id: str, stream_id: str, user_id: str, username: str, config: RaidBossConfig) -> RaidAttackResult:
        broadcaster_id = str(broadcaster_id)
        user_id = str(user_id)
        event = await self.get_active_event(broadcaster_id)

        if event is None:
            return RaidAttackResult(0, 0, "", None, False, False, error="There is no active boss.")

        stream_id = str(stream_id)
        if event.boss_tier == "mimic":
            if datetime.now(UTC) >= mistletoe.END:
                return RaidAttackResult(0, event.current_hp, event.boss_name, None, False, False, error="The holiday hunt has ended.")
            await self.gift_mimic_supplies(broadcaster_id, user_id, username)
        player = await self._get_player(broadcaster_id, user_id)
        weapon = player["equipped_weapon"] if player else None
        weapon_durability = int(player["weapon_durability"]) if player else 0
        weapon_used = weapon if weapon and weapon_durability > 0 else None
        potion_attacks = int(player["potion_attacks_remaining"]) if player else 0
        second_wind_charges = int(player["second_wind_charges"]) if player and "second_wind_charges" in player.keys() else 0
        berserk_charges = int(player["berserk_charges"]) if player and "berserk_charges" in player.keys() else 0
        lucky_dice_charges = int(player["lucky_dice_charges"]) if player and "lucky_dice_charges" in player.keys() else 0
        fools_card_charges = int(player["fools_card_charges"]) if player and "fools_card_charges" in player.keys() else 0

        async with self.db.acquire() as connection:
            prior = await connection.fetchone(
                "SELECT COUNT(*) AS attacks, COALESCE(SUM(CASE WHEN buff_used = 'berserk' THEN 1 ELSE 0 END), 0) AS berserks, COALESCE(SUM(CASE WHEN buff_used = 'flag_bearer' THEN 1 ELSE 0 END), 0) AS flag_sacrifices, COALESCE(SUM(overdrive_attempted), 0) AS overdrive_attempts, COALESCE(SUM(CASE WHEN overdrive_consumable = 'second_wind' THEN 1 ELSE 0 END), 0) AS overdrive_second_winds FROM raid_boss_attacks WHERE event_id = ? AND stream_id = ? AND user_id = ?",
                (event.id, stream_id, user_id)
            )
            brutalizer = await connection.fetchone("SELECT COUNT(*) AS attacks FROM raid_boss_attacks WHERE event_id = ? AND user_id = ? AND weapon = 'obsidian_brutalizer'", (event.id, user_id))
            effects = await connection.fetchone("SELECT blessing_username, ancient_pact_username FROM raid_boss_stream_effects WHERE broadcaster_id = ? AND stream_id = ?", (broadcaster_id, stream_id))
            flag_bearer = await connection.fetchone("SELECT user_id, username, charges_remaining, activated FROM raid_boss_flag_bearers WHERE event_id = ? AND stream_id = ?", (event.id, stream_id))
            flag_weapons = []
            flag_active = (
                flag_bearer is not None
                and bool(flag_bearer["activated"])
                and int(flag_bearer["charges_remaining"]) > 0
                and str(flag_bearer["user_id"]) != user_id
            )

            if flag_active:
                flag_weapons = await connection.fetchall("SELECT item_id FROM raid_boss_inventory WHERE broadcaster_id IN (?, '') AND user_id = ? AND quantity > 0 AND durability > 0", (broadcaster_id, str(flag_bearer["user_id"])))

        attack_number = int(prior["attacks"]) + 1

        # Raising the flag forfeits the attack allowance for this encounter and
        # stream, even when an unused Second Wind or Overdrive charge remains.
        if int(prior["flag_sacrifices"]) > 0:
            return RaidAttackResult(0, event.current_hp, event.boss_name, weapon, False, False, error=f"You sacrificed your attack with {config.item_names.flag_bearer}. {config.item_names.second_wind} cannot grant another attack against this boss this stream.")

        if attack_number > 2 or (attack_number == 2 and second_wind_charges <= 0 and int(prior["overdrive_second_winds"]) <= 0):
            return RaidAttackResult(0, event.current_hp, event.boss_name, weapon, False, False, error="You already attacked during this stream.")

        if flag_bearer is not None and str(flag_bearer["user_id"]) == user_id and not int(flag_bearer["activated"]):
            now = datetime.now(UTC).isoformat()

            async with self.db.acquire() as connection:
                attack_row = await connection.fetchone(
                    """
                    INSERT INTO raid_boss_attacks (
                        event_id, broadcaster_id, stream_id, user_id, username, damage,
                        attack_number, potion_used, critical_hit, buff_used, blessing_active, weapon_shattered, attacked_at
                    )
                    VALUES (?, ?, ?, ?, ?, 0, ?, 0, 0, 'flag_bearer', 0, 0, ?)
                    ON CONFLICT(event_id, stream_id, user_id, attack_number) DO NOTHING
                    RETURNING event_id
                    """,
                    (event.id, broadcaster_id, stream_id, user_id, username, attack_number, now)
                )

                if attack_row is None:
                    return RaidAttackResult(0, event.current_hp, event.boss_name, weapon, False, False, error="You already attacked during this stream.")

                await connection.execute("UPDATE raid_boss_flag_bearers SET activated = 1, charges_remaining = ?, activated_at = ? WHERE event_id = ? AND user_id = ? AND activated = 0", (config.flag_bearer_charges, now, event.id, user_id))

            return RaidAttackResult(0, event.current_hp, event.boss_name, None, False, False, buff_used="flag_bearer", flag_bearer_activated=True, flag_bearer_username=username)

        berserk_used = berserk_charges > 0 and int(prior["berserks"]) == 0

        if berserk_used and (weapon_used is None or weapon_durability < config.berserk_durability_cost):
            return RaidAttackResult(0, event.current_hp, event.boss_name, weapon, False, False, error=f"{config.item_names.berserk} requires an equipped weapon with at least {config.berserk_durability_cost} durability.")

        overdrive_attempted = weapon_used in OVERCLOCKED_WEAPON_TYPES and int(prior["overdrive_attempts"]) == 0
        overdrive_consumable = None
        potion_used = potion_attacks > 0 and not berserk_used
        lucky_dice_used = lucky_dice_charges > 0
        fools_card_uses = int(fools_card_charges > 0)

        if overdrive_attempted and random.random() < config.overdrive_chance:
            eligible_consumables = []

            if not berserk_used and potion_attacks > int(potion_used):
                eligible_consumables.append("potion")

            if second_wind_charges > 0:
                eligible_consumables.append("second_wind")

            if lucky_dice_charges > int(lucky_dice_used):
                eligible_consumables.append("lucky_dice")

            if fools_card_charges > fools_card_uses:
                eligible_consumables.append("fools_card")

            overdrive_consumable = random.choice(eligible_consumables) if eligible_consumables else None

        potion_uses = int(potion_used) + int(overdrive_consumable == "potion")
        lucky_dice_uses = int(lucky_dice_used) + int(overdrive_consumable == "lucky_dice")
        fools_card_uses += int(overdrive_consumable == "fools_card")
        lucky_dice_used = lucky_dice_uses > 0
        ancient_pact_active = effects is not None and effects["ancient_pact_username"] is not None
        base_damage_min, base_damage_max = self.damage_range(config, ancient_pact_active, lucky_dice_uses)
        damage = random.randint(base_damage_min, base_damage_max)
        weapon_passive = None
        weapon_passive_damage = 0
        weapon_passive_points = 0
        fools_card_points = sum(random.randint(config.fools_card_points_min, config.fools_card_points_max) for _ in range(fools_card_uses)) if fools_card_uses else None

        if weapon_used:
            if weapon_used == "heavens_judgement":
                weapon_attack = config.heavens_judgement_attack
                weapon_passive = "Slayer of the Mighty"
            elif weapon_used == "fools_dagger":
                weapon_attack = config.fools_dagger_attack
                weapon_passive = "Gambler's Fervor"
            elif weapon_used == "obsidian_brutalizer":
                stack_damage = int(brutalizer["attacks"]) * config.obsidian_brutalizer_stack_damage
                weapon_attack = config.obsidian_brutalizer_attack + stack_damage
                weapon_passive = "Blunt Force"
                weapon_passive_damage = round(stack_damage * config.all_weapon_multiplier)
            elif weapon_used == "forgotten_daggers":
                weapon_attack = config.forgotten_daggers_attack
                weapon_passive = "Corrosive Edge"
                weapon_passive_damage = round(event.max_hp * config.forgotten_daggers_max_hp_damage)
            elif weapon_used == "branch_of_yggdrasil":
                chatter_bonus = min(await self._live_chatter_count(broadcaster_id) * config.branch_of_yggdrasil_chatter_damage, config.branch_of_yggdrasil_chatter_cap)
                chatter_bonus *= 2 if event.boss_type == "magic" else 1
                weapon_attack = config.branch_of_yggdrasil_attack + chatter_bonus
                weapon_passive = "Hymn of the Spirits"
                weapon_passive_damage = round(chatter_bonus * config.all_weapon_multiplier)
            elif weapon_used in OVERCLOCKED_WEAPON_TYPES:
                weapon_attack = config.overclocked_weapon_attack
            elif weapon_used in UNIQUE_WEAPON_TYPES:
                weapon_attack = config.unique_weapon_attack
            elif weapon_used in MASTERWORK_WEAPON_TYPES:
                weapon_attack = config.masterwork_weapon_attack
            elif weapon_used in REFINED_WEAPON_TYPES:
                weapon_attack = config.refined_weapon_attack
            else:
                weapon_attack = config.weapon_attack

            weapon_multiplier = self.weapon_bonus_multiplier(WEAPON_TYPES.get(weapon_used), event.boss_type, config)
            damage += round(weapon_attack * weapon_multiplier)


        blessing_active = effects is not None and effects["blessing_username"] is not None
        critical_chance = config.critical_chance + (config.fools_dagger_critical_bonus if weapon_used == "fools_dagger" else 0.0)
        critical_hit = not berserk_used and random.random() < critical_chance
        damage_multipliers: list[float] = []

        if berserk_used:
            damage_multipliers.append(config.berserk_multiplier)
        elif potion_uses:
            damage_multipliers.extend(config.potion_multiplier for _ in range(potion_uses))

        if blessing_active:
            damage_multipliers.append(config.blessing_multiplier)

        if weapon_used == "heavens_judgement" and event.current_hp > event.max_hp * 0.50:
            damage_multipliers.append(1.50)

        if critical_hit:
            damage_multipliers.append(config.critical_multiplier)

        if weapon_used == "forgotten_daggers":
            damage += weapon_passive_damage

        damage = self.apply_damage_multipliers(damage, tuple(damage_multipliers))

        if self.pets is not None:
            damage += (damage * await self.pets.bonus_bps(user_id, RAID_DAMAGE)) // 10_000

        flag_weapon = random.choice(flag_weapons)["item_id"] if flag_weapons else None
        credited_damage = min(damage, event.current_hp)

        if weapon_used == "fools_dagger":
            weapon_passive_points = round(credited_damage * random.uniform(config.fools_dagger_points_min, config.fools_dagger_points_max))

        flag_bearer_bonus_damage = min(round(damage * (config.flag_bearer_multiplier - 1.0)), max(event.current_hp - credited_damage, 0)) if flag_active else 0
        damage = credited_damage + flag_bearer_bonus_damage
        now = datetime.now(UTC).isoformat()

        shattered_weapon = weapon_used if berserk_used and weapon_used in STANDARD_WEAPON_TYPES and random.random() < config.berserk_shatter_chance else None
        buff_used = "berserk" if berserk_used else "power_potion" if potion_used else None

        async with self.db.acquire() as connection, immediate_transaction(connection):
            before = await connection.fetchone("SELECT current_hp FROM raid_boss_events WHERE id=? AND status='active'", (event.id,))
            if before is None:
                return RaidAttackResult(0, 0, event.boss_name, weapon, potion_used, False, error="The encounter ended before your attack landed.")
            # Damage, passive rewards and flag bonuses were capped against the snapshot.
            if before["current_hp"] != event.current_hp:
                return RaidAttackResult(
                    0, int(before["current_hp"]), event.boss_name, weapon, False, False,
                    error="Another attack landed first. Please try !raid attack again.",
                )
            attack_row = await connection.fetchone(
                """
                INSERT INTO raid_boss_attacks (
                    event_id, broadcaster_id, stream_id, user_id, username, damage,
                    attack_number, weapon, potion_used, critical_hit, buff_used, blessing_active, weapon_shattered,
                    overdrive_attempted, overdrive_consumable, attacked_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id, stream_id, user_id, attack_number) DO NOTHING
                RETURNING event_id
                """,
                (event.id, broadcaster_id, stream_id, user_id, username, credited_damage, attack_number, weapon_used, int(potion_used), int(critical_hit), buff_used, int(blessing_active), int(shattered_weapon is not None), int(overdrive_attempted), overdrive_consumable, now)
            )

            if attack_row is None:
                return RaidAttackResult(0, event.current_hp, event.boss_name, weapon, False, False, error="You already attacked during this stream.")

            row = await connection.fetchone(
                """
                UPDATE raid_boss_events
                SET current_hp = MAX(current_hp - ?, 0)
                WHERE id = ?
                  AND status = 'active'
                RETURNING current_hp
                """,
                (damage, event.id)
            )
            checkpoint = await self._record_health_checkpoints(connection, event, int(row["current_hp"])) if row is not None and event.boss_tier == "main" else None

            if row is not None and credited_damage > 0 and event.boss_tier in {"main", "mini"}:
                if int(before["current_hp"]) == 1 and int(row["current_hp"]) == 0:
                    await self._record_community_progress(connection, broadcaster_id, user_id, "whisker")
                elif int(before["current_hp"]) > 1 and int(row["current_hp"]) == 1:
                    await self._record_community_progress(connection, broadcaster_id, user_id, "not_close")

            if weapon_passive_points:
                await self._add_points(connection, broadcaster_id, user_id, username, weapon_passive_points)

            if flag_bearer_bonus_damage and flag_bearer is not None:
                await connection.execute(
                    "INSERT INTO raid_boss_bonus_contributions (event_id, stream_id, attacker_user_id, attack_number, broadcaster_id, user_id, username, damage) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (event.id, stream_id, user_id, attack_number, broadcaster_id, str(flag_bearer["user_id"]), str(flag_bearer["username"]), flag_bearer_bonus_damage)
                )
                await connection.execute("UPDATE raid_boss_flag_bearers SET charges_remaining = MAX(charges_remaining - 1, 0) WHERE event_id = ?", (event.id,))
                if flag_weapon:
                    await connection.execute("UPDATE raid_boss_inventory SET durability = MAX(durability - 1, 0) WHERE broadcaster_id = ? AND user_id = ? AND item_id = ?", (self.inventory_scope(broadcaster_id, str(flag_weapon)), str(flag_bearer["user_id"]), str(flag_weapon)))

            if event.boss_tier == "mimic":
                await self.mimic_hit(connection, broadcaster_id, user_id, credited_damage)
                if flag_bearer_bonus_damage:
                    await self.mimic_hit(connection, broadcaster_id, flag_bearer["user_id"], flag_bearer_bonus_damage)
                crossed = mistletoe.milestones(row["current_hp"]) - mistletoe.milestones(before["current_hp"])
                if crossed:
                    await self.pay_mimic_channels(connection, event.id, crossed * 10_000)
                if row["current_hp"] == 0:
                    await self.settle_mimic(connection, event.id, 0)

            if potion_uses:
                await connection.execute("UPDATE raid_boss_players SET potion_attacks_remaining = MAX(potion_attacks_remaining - ?, 0) WHERE broadcaster_id = ? AND user_id = ?", (potion_uses, broadcaster_id, user_id))

            if berserk_used:
                await connection.execute("UPDATE raid_boss_players SET berserk_charges = MAX(berserk_charges - 1, 0) WHERE broadcaster_id = ? AND user_id = ?", (broadcaster_id, user_id))

            if overdrive_consumable == "second_wind" or (attack_number == 2 and int(prior["overdrive_second_winds"]) <= 0):
                await connection.execute("UPDATE raid_boss_players SET second_wind_charges = MAX(second_wind_charges - 1, 0) WHERE broadcaster_id = ? AND user_id = ?", (broadcaster_id, user_id))

            if lucky_dice_uses:
                await connection.execute("UPDATE raid_boss_players SET lucky_dice_charges = MAX(lucky_dice_charges - ?, 0) WHERE broadcaster_id = ? AND user_id = ?", (lucky_dice_uses, broadcaster_id, user_id))

            if fools_card_points is not None:
                await connection.execute("UPDATE raid_boss_players SET fools_card_charges = MAX(fools_card_charges - ?, 0) WHERE broadcaster_id = ? AND user_id = ?", (fools_card_uses, broadcaster_id, user_id))

                if fools_card_points >= 0:
                    await self._add_points(connection, broadcaster_id, user_id, username, fools_card_points)
                else:
                    balance = await connection.fetchone("SELECT points FROM viewers WHERE broadcaster_id = ? AND user_id = ?", (broadcaster_id, user_id))
                    available_points = int(balance["points"]) if balance else 0
                    fools_card_points = -min(abs(fools_card_points), available_points)
                    await connection.execute("UPDATE viewers SET points = points + ? WHERE broadcaster_id = ? AND user_id = ?", (fools_card_points, broadcaster_id, user_id))

            if weapon_used:
                durability_cost = config.berserk_durability_cost if berserk_used else 1

                if shattered_weapon:
                    durability_cost = weapon_durability

                await connection.execute(
                    """UPDATE raid_boss_inventory SET durability = MAX(durability - ?, 0)
                       WHERE broadcaster_id = ? AND user_id = ? AND item_id = ?""",
                    (durability_cost, self.inventory_scope(broadcaster_id, weapon_used), user_id, weapon_used)
                )

            if row is None:
                raise RuntimeError("The attack could not update its active encounter.")
            reward = 0
            drops: tuple[tuple[str, str], ...] = ()
            current_hp = int(row["current_hp"])
            if current_hp == 0 and event.boss_tier != "mimic":
                # A failed drop must also roll back the final hit and all payouts.
                resolved = await self._resolve_event(
                    connection, broadcaster_id, event, True, user_id, username,
                    drop_config=config,
                )
                if resolved is None:
                    raise RuntimeError("The winning attack could not claim its encounter.")
                reward, drops = resolved

        if current_hp == 0 and event.boss_tier != "mimic":
            self._finish_resolution(broadcaster_id, event, "defeated", reward)
            self._log_drops(event, drops)

        if checkpoint is not None and current_hp > 0:
            await self.send_announcement(broadcaster_id, HEALTH_CHECKPOINT_MESSAGES[checkpoint].format(boss_name=event.boss_name), "purple")

        if event.boss_tier == "mimic" and crossed:
            message = f"Mistletoe Mimic milestone! {current_hp:,} HP remains. Attackers earned {crossed * 10000:,} points in each channel where they fought."
            if current_hp == 0:
                message += " The Mimic is defeated! Finale points, global weapons and tickets have been delivered."
            await self.announce_mimic(message)

        LOGGER.info("[Raid Bosses] %s dealt %d damage to %s in broadcaster %s.", username, damage, event.boss_name, broadcaster_id)
        broken_weapon = weapon if weapon and not weapon_used else None
        return RaidAttackResult(damage, current_hp, event.boss_name, weapon_used, potion_used, current_hp == 0, reward, critical_hit=critical_hit, broken_weapon=broken_weapon, drops=drops, buff_used=buff_used, blessing_active=blessing_active, shattered_weapon=shattered_weapon, lucky_dice_used=lucky_dice_used, fools_card_points=fools_card_points, ancient_pact_active=ancient_pact_active, flag_bearer_bonus_damage=flag_bearer_bonus_damage, flag_bearer_username=str(flag_bearer["username"]) if flag_bearer_bonus_damage and flag_bearer is not None else None, overdrive_attempted=overdrive_attempted, overdrive_consumable=overdrive_consumable, weapon_passive=weapon_passive, weapon_passive_damage=weapon_passive_damage, weapon_passive_points=weapon_passive_points, boss_tier=event.boss_tier)

    @staticmethod
    async def _record_health_checkpoints(connection, event: RaidBossEvent, current_hp: int) -> int | None:
        reached = []

        for checkpoint in HEALTH_CHECKPOINT_MESSAGES:
            if (event.max_hp - current_hp) * 100 < event.max_hp * checkpoint:
                continue
            row = await connection.fetchone(
                "INSERT INTO raid_boss_health_checkpoints (event_id, checkpoint) VALUES (?, ?) ON CONFLICT(event_id, checkpoint) DO NOTHING RETURNING checkpoint",
                (event.id, checkpoint)
            )
            if row is not None:
                reached.append(int(row["checkpoint"]))

        return max(reached, default=None)

    async def expire_flag_bearer(self, broadcaster_id: str) -> None:
        async with self._shared_inventory_lock:
            async with self.db.acquire() as connection:
                await connection.execute("DELETE FROM raid_boss_flag_bearers WHERE broadcaster_id = ?", (str(broadcaster_id),))

    async def register_stream(self, broadcaster_id: str, stream_id: str) -> tuple[RaidBossEvent | None, int]:
        async with self.db.acquire() as connection:
            await connection.execute("DELETE FROM raid_boss_flag_bearers WHERE broadcaster_id = ? AND stream_id != ?", (str(broadcaster_id), str(stream_id)))
        if not self.is_enabled(broadcaster_id):
            return await self.get_active_event(broadcaster_id), 0
        event = await self.get_active_event(broadcaster_id)

        if event is None:
            return None, 0

        async with self.db.acquire() as connection:
            inserted = await connection.fetchone(
                """
                INSERT INTO raid_boss_streams (event_id, stream_id, started_at)
                VALUES (?, ?, ?)
                ON CONFLICT(event_id, stream_id) DO NOTHING
                RETURNING event_id
                """,
                (event.id, str(stream_id), datetime.now(UTC).isoformat())
            )

            row = None

            if inserted is not None:
                row = await connection.fetchone(
                    "SELECT COUNT(*) AS streams_used FROM raid_boss_streams WHERE event_id = ?",
                    (event.id,)
                )

        if inserted is None:
            return await self.get_active_event(broadcaster_id), 0

        streams_used = int(row["streams_used"])

        if event.boss_tier not in {"tutorial", "mimic"} and streams_used > event.stream_limit:
            reward = await self.resolve(broadcaster_id, defeated=False)
            return None, reward

        return await self.get_active_event(broadcaster_id), 0

    @staticmethod
    async def _add_weapon_copy(connection, channel, user, weapon, max_durability):
        # Only the current copy takes wear. All other copies in the stack are pristine.
        await connection.execute(
            """INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability)
               VALUES (?, ?, ?, 1, ?)
               ON CONFLICT(broadcaster_id, user_id, item_id) DO UPDATE SET
                   quantity = quantity + 1,
                   durability = CASE WHEN quantity = 0 THEN excluded.durability ELSE durability END""",
            (channel, user, weapon, max_durability)
        )

    @staticmethod
    async def _consume_lowest_copies(connection, channel, user, weapon, count, max_durability):
        await connection.execute(
            """UPDATE raid_boss_inventory
               SET quantity = quantity - ?, durability = MAX(durability, ?)
               WHERE broadcaster_id = ? AND user_id = ? AND item_id = ?""",
            (count, max_durability, channel, user, weapon)
        )

    async def buy(
        self, broadcaster_id: str, user_id: str, username: str, item_id: str | dict[str, int],
        config: RaidBossConfig, stream_id: str | None = None,
    ) -> str | None:
        # A cart accepts only canonical personal consumables. Exclusive items
        # still go through their individual stock and ownership checks.
        if isinstance(item_id, dict):
            cart = item_id.copy()
            if not cart or not cart.keys() <= CONSUMABLE_COLUMNS.keys():
                return None
            if any(type(q) is not int or not 1 <= q <= MAX_BUY_QUANTITY for q in cart.values()):
                return "invalid_quantity"
            item_id = None  # No individual stock or weapon path for a cart.
        else:
            item_id = self.normalize_item(item_id, config)
            cart = {item_id: 1} if item_id in CONSUMABLE_COLUMNS else {}

        costs = {key: getattr(config, f"{key}_cost") for key in BUFF_ITEMS}
        if cart:
            cost = sum(costs[key] * quantity for key, quantity in cart.items())
        else:
            cost = config.overclocked_weapon_cost if item_id in OVERCLOCKED_WEAPON_TYPES else costs.get(item_id, config.weapon_cost)

        if not cart and item_id not in (*BASIC_WEAPON_TYPES, *OVERCLOCKED_WEAPON_TYPES, *costs):
            return None

        if (cart or self.is_buff(item_id)) and stream_id is None:
            return "stream_required"

        event = await self.get_active_event(broadcaster_id) if item_id in {"blessing", "ancient_pact", "flag_bearer"} else None

        if item_id == "flag_bearer" and event is None:
            return "active_raid_required"

        # Attacks read flag state before writing the attack. Hold the same
        # lock so a final attack cannot slip between a purchase and activation.
        guard = self._shared_inventory_lock if item_id == "flag_bearer" else nullcontext()
        async with guard, self.db.acquire() as connection, immediate_transaction(connection):
            if item_id == "flag_bearer":
                active = await connection.fetchone(
                    "SELECT 1 FROM raid_boss_events WHERE id = ? AND status = 'active' AND current_hp > 0",
                    (event.id,),
                )
                if not active:
                    return "active_raid_required"
            if stream_id is not None and not cart:
                await connection.execute("DELETE FROM raid_boss_flag_bearers WHERE broadcaster_id = ? AND stream_id != ?", (str(broadcaster_id), str(stream_id)))
            if item_id in {"blessing", "ancient_pact"}:
                existing = await connection.fetchone("SELECT blessing_user_id, blessing_username, ancient_pact_user_id, ancient_pact_username FROM raid_boss_stream_effects WHERE broadcaster_id = ? AND stream_id = ?", (str(broadcaster_id), str(stream_id)))

                if existing is not None:
                    item_user_id = existing["blessing_user_id"] if item_id == "blessing" else existing["ancient_pact_user_id"]
                    item_username = existing["blessing_username"] if item_id == "blessing" else existing["ancient_pact_username"]
                    other_user_id = existing["ancient_pact_user_id"] if item_id == "blessing" else existing["blessing_user_id"]

                    if item_user_id is not None:
                        prefix = "out_of_stock" if item_id == "blessing" else "ancient_out_of_stock"
                        return f"{prefix}:{item_username}"

                    if other_user_id is not None and str(other_user_id) == str(user_id):
                        return "global_buff_limit"

                if event is not None:
                    active_flag = await connection.fetchone("SELECT user_id FROM raid_boss_flag_bearers WHERE event_id = ?", (event.id,))

                    if active_flag is not None and str(active_flag["user_id"]) == str(user_id):
                        return "global_buff_limit"

            if item_id == "flag_bearer":
                existing_flag = await connection.fetchone("SELECT username FROM raid_boss_flag_bearers WHERE event_id = ?", (event.id,))

                if existing_flag is not None:
                    return f"flag_out_of_stock:{existing_flag['username']}"

                usage = await connection.fetchone(
                    """
                    SELECT COUNT(*) AS attacks, MAX(buff_used = 'flag_bearer') AS sacrificed
                    FROM raid_boss_attacks WHERE event_id = ? AND stream_id = ? AND user_id = ?
                    """,
                    (event.id, str(stream_id), str(user_id)),
                )
                if usage["attacks"] >= 2 or usage["sacrificed"]:
                    return "flag_attacks_exhausted"

                effects = await connection.fetchone("SELECT blessing_user_id, ancient_pact_user_id FROM raid_boss_stream_effects WHERE broadcaster_id = ? AND stream_id = ?", (str(broadcaster_id), str(stream_id)))

                if effects is not None and str(user_id) in {str(effects["blessing_user_id"]), str(effects["ancient_pact_user_id"])}:
                    return "global_buff_limit"

            balance = await connection.fetchone(
                "SELECT points FROM viewers WHERE broadcaster_id = ? AND user_id = ?",
                (str(broadcaster_id), str(user_id))
            )

            if balance is None or int(balance["points"]) < cost:
                return "insufficient"

            await connection.execute(
                "UPDATE viewers SET points = points - ? WHERE broadcaster_id = ? AND user_id = ?",
                (cost, str(broadcaster_id), str(user_id))
            )
            await self._ensure_player(connection, broadcaster_id, user_id, username)

            if cart:
                for key, quantity in cart.items():
                    column = CONSUMABLE_COLUMNS[key]
                    amount = config.potion_attacks * quantity if key == "potion" else quantity
                    await connection.execute(
                        f"UPDATE raid_boss_players SET {column} = {column} + ? WHERE broadcaster_id = ? AND user_id = ?",
                        (amount, str(broadcaster_id), str(user_id))
                    )
            elif item_id == "flag_bearer":
                inserted = await connection.fetchone("INSERT INTO raid_boss_flag_bearers (event_id, broadcaster_id, user_id, username, purchased_at, stream_id) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(event_id) DO NOTHING RETURNING username", (event.id, str(broadcaster_id), str(user_id), username, datetime.now(UTC).isoformat(), str(stream_id)))

                if inserted is None:
                    existing = await connection.fetchone("SELECT username FROM raid_boss_flag_bearers WHERE event_id = ?", (event.id,))
                    await connection.execute("UPDATE viewers SET points = points + ? WHERE broadcaster_id = ? AND user_id = ?", (cost, str(broadcaster_id), str(user_id)))
                    return f"flag_out_of_stock:{existing['username']}"
            elif item_id in {"blessing", "ancient_pact"}:
                if item_id == "blessing":
                    columns = ("blessing_user_id", "blessing_username", "purchased_at")
                else:
                    columns = ("ancient_pact_user_id", "ancient_pact_username", "ancient_pact_purchased_at")

                user_column, username_column, purchased_column = columns
                inserted = await connection.fetchone(
                    f"""
                    INSERT INTO raid_boss_stream_effects (broadcaster_id, stream_id, {user_column}, {username_column}, {purchased_column})
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(broadcaster_id, stream_id) DO UPDATE SET
                        {user_column} = excluded.{user_column},
                        {username_column} = excluded.{username_column},
                        {purchased_column} = excluded.{purchased_column}
                    WHERE {user_column} IS NULL
                    RETURNING {username_column}
                    """,
                    (str(broadcaster_id), str(stream_id), str(user_id), username, datetime.now(UTC).isoformat())
                )

                if inserted is None:
                    existing = await connection.fetchone(f"SELECT {username_column} AS username FROM raid_boss_stream_effects WHERE broadcaster_id = ? AND stream_id = ?", (str(broadcaster_id), str(stream_id)))
                    await connection.execute("UPDATE viewers SET points = points + ? WHERE broadcaster_id = ? AND user_id = ?", (cost, str(broadcaster_id), str(user_id)))
                    prefix = "out_of_stock" if item_id == "blessing" else "ancient_out_of_stock"
                    return f"{prefix}:{existing['username']}"
            else:
                await self._add_weapon_copy(connection, str(broadcaster_id), str(user_id), item_id,
                                            self.weapon_max_durability(item_id, config))

            category = "weapons" if item_id in (*BASIC_WEAPON_TYPES, *OVERCLOCKED_WEAPON_TYPES) else "buffs" if item_id in {"blessing", "ancient_pact", "flag_bearer"} else "consumables"
            await connection.execute("""
                INSERT INTO raid_purchase_totals (user_id, broadcaster_id, category, purchases)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, broadcaster_id, category) DO UPDATE SET purchases = purchases + excluded.purchases
            """, (str(user_id), str(broadcaster_id), category, sum(cart.values()) if cart else 1))

        return "purchased"

    async def craft(self, broadcaster_id: str, user_id: str, username: str, item_id: str, config: RaidBossConfig) -> str:
        raw_item_id = item_id
        requested_item = self.normalize_item_key(item_id)
        family = CRAFTING_FAMILIES.get(requested_item)
        item_id = self.normalize_item(item_id, config) if family is None else ""
        ingredient = CRAFTING_RECIPES.get(item_id)

        if family is None and ingredient is None:
            LOGGER.warning(
                "[Raid Bosses] Rejected crafting item %r (normalized=%r) for user %s in broadcaster %s.",
                raw_item_id,
                requested_item,
                user_id,
                broadcaster_id
            )
            return "invalid"

        async with self.db.acquire() as connection, immediate_transaction(connection):
            owned = None

            if family is not None:
                for output, required_item in family:
                    candidate = await connection.fetchone("SELECT quantity FROM raid_boss_inventory WHERE broadcaster_id = ? AND user_id = ? AND item_id = ?", (str(broadcaster_id), str(user_id), required_item))

                    if candidate is not None and int(candidate["quantity"]) >= 2:
                        item_id, ingredient, owned = output, required_item, candidate
                        break
            else:
                owned = await connection.fetchone("SELECT quantity FROM raid_boss_inventory WHERE broadcaster_id = ? AND user_id = ? AND item_id = ?", (str(broadcaster_id), str(user_id), ingredient))

            if owned is None or int(owned["quantity"]) < 2:
                return "materials"

            cost = config.masterwork_crafting_cost if item_id in MASTERWORK_WEAPON_TYPES else config.refined_crafting_cost
            balance = await connection.fetchone("SELECT points FROM viewers WHERE broadcaster_id = ? AND user_id = ?", (str(broadcaster_id), str(user_id)))

            if balance is None or int(balance["points"]) < cost:
                return "insufficient"

            await self._ensure_player(connection, broadcaster_id, user_id, username)
            player = await connection.fetchone("SELECT equipped_weapon FROM raid_boss_players WHERE broadcaster_id = ? AND user_id = ?", (str(broadcaster_id), str(user_id)))
            await connection.execute("UPDATE viewers SET points = points - ? WHERE broadcaster_id = ? AND user_id = ?", (cost, str(broadcaster_id), str(user_id)))
            await self._consume_lowest_copies(connection, str(broadcaster_id), str(user_id), ingredient, 2,
                                              self.weapon_max_durability(ingredient, config))
            await self._add_weapon_copy(connection, str(broadcaster_id), str(user_id), item_id,
                                        self.weapon_max_durability(item_id, config))

            if player and player["equipped_weapon"] == ingredient and int(owned["quantity"]) == 2:
                await connection.execute("UPDATE raid_boss_players SET equipped_weapon = ? WHERE broadcaster_id = ? AND user_id = ?", (item_id, str(broadcaster_id), str(user_id)))

            await self._record_community_progress(connection, broadcaster_id, user_id, "crafts")

        return f"crafted:{item_id}"

    @staticmethod
    async def _record_community_progress(connection, broadcaster_id: str, user_id: str, achievement_id: str) -> None:
        await connection.execute(
            "INSERT INTO community_achievement_progress VALUES (?,?,?,1) "
            "ON CONFLICT(broadcaster_id,user_id,achievement_id) DO UPDATE SET progress=progress+1",
            (str(broadcaster_id), str(user_id), achievement_id)
        )

    @staticmethod
    def normalize_item_key(item_id: str) -> str:
        normalized = unicodedata.normalize("NFKC", str(item_id)).casefold()
        normalized = ITEM_IGNORABLE_PATTERN.sub("", normalized)
        return re.sub(r"[^a-z0-9]+", "_", normalized).strip("_")

    @classmethod
    def normalize_item(cls, item_id: str, config: RaidBossConfig | None = None) -> str:
        normalized = cls.normalize_item_key(item_id)
        canonical = ITEM_ALIASES.get(normalized, normalized)

        if canonical in WEAPON_TYPES or canonical in BUFF_ITEMS:
            return canonical

        if config is not None:
            for candidate in (*WEAPON_TYPES, *BUFF_ITEMS):
                names = config.weapon_names if candidate in WEAPON_TYPES else config.item_names
                configured = cls.normalize_item_key(names.display(candidate))
                if normalized == configured:
                    return candidate

        return "fools_card" if normalized in {"fool_s_card", "the_fool_s_card"} else canonical

    async def equip(self, broadcaster_id: str, user_id: str, username: str, weapon: str) -> bool:
        weapon = self.normalize_item(weapon)

        if weapon not in WEAPON_TYPES:
            return False

        async with self.db.acquire() as connection, immediate_transaction(connection):
            owned = await connection.fetchone(
                "SELECT quantity FROM raid_boss_inventory WHERE broadcaster_id = ? AND user_id = ? AND item_id = ? AND quantity > 0",
                (self.inventory_scope(broadcaster_id, weapon), str(user_id), weapon)
            )

            if owned is None:
                return False

            await self._ensure_player(connection, broadcaster_id, user_id, username)
            await connection.execute(
                "UPDATE raid_boss_players SET equipped_weapon = ? WHERE broadcaster_id = ? AND user_id = ?",
                (weapon, str(broadcaster_id), str(user_id))
            )

        return True

    async def unequip(self, broadcaster_id: str, user_id: str) -> bool:
        async with self.db.acquire() as connection:
            row = await connection.fetchone(
                "UPDATE raid_boss_players SET equipped_weapon = NULL WHERE broadcaster_id = ? AND user_id = ? AND equipped_weapon IS NOT NULL RETURNING user_id",
                (str(broadcaster_id), str(user_id))
            )

        return row is not None

    async def sell(self, broadcaster_id: str, user_id: str, username: str, weapon: str, config: RaidBossConfig) -> str:
        weapon = self.normalize_item(weapon, config)

        if weapon in CONSUMABLE_COLUMNS:
            # One sale returns half of one current shop purchase. A potion
            # purchase grants multiple attack charges, so require the full bundle.
            column = CONSUMABLE_COLUMNS[weapon]
            charges = config.potion_attacks if weapon == "potion" else 1
            sale_value = getattr(config, f"{weapon}_cost") // 2
            if charges <= 0:
                return "invalid"
            # Serialize with attacks, which read charges before applying effects.
            async with self._shared_inventory_lock, self.db.acquire() as connection, immediate_transaction(connection):
                owned = await connection.fetchone(
                    f"UPDATE raid_boss_players SET {column} = {column} - ? WHERE broadcaster_id = ? AND user_id = ? AND {column} >= ? RETURNING {column}",
                    (charges, str(broadcaster_id), str(user_id), charges)
                )
                if owned is None:
                    return "not_owned"
                await self._add_points(connection, broadcaster_id, user_id, username, sale_value)
                balance = await connection.fetchone(
                    "SELECT points FROM viewers WHERE broadcaster_id = ? AND user_id = ?",
                    (str(broadcaster_id), str(user_id))
                )
            return f"sold:{weapon}:{sale_value}:{int(balance['points']) if balance else 0}"

        if weapon in BUFF_ITEMS:
            return "unsellable"

        if weapon not in WEAPON_TYPES:
            return "invalid"

        sale_value = self.weapon_sale_value(weapon, config)

        if sale_value is None:
            return "unsellable"

        async with self.db.acquire() as connection, immediate_transaction(connection):
            owned = await connection.fetchone(
                """
                SELECT inventory.quantity, players.equipped_weapon
                FROM raid_boss_inventory AS inventory
                LEFT JOIN raid_boss_players AS players
                  ON players.broadcaster_id = inventory.broadcaster_id
                 AND players.user_id = inventory.user_id
                WHERE inventory.broadcaster_id = ?
                  AND inventory.user_id = ?
                  AND inventory.item_id = ?
                  AND inventory.quantity > 0
                """,
                (str(broadcaster_id), str(user_id), weapon)
            )

            if owned is None:
                return "not_owned"

            if owned["equipped_weapon"] == weapon and int(owned["quantity"]) == 1:
                return "equipped"

            await self._consume_lowest_copies(connection, str(broadcaster_id), str(user_id), weapon, 1,
                                              self.weapon_max_durability(weapon, config))
            await self._add_points(connection, broadcaster_id, user_id, username, sale_value)
            balance = await connection.fetchone(
                "SELECT points FROM viewers WHERE broadcaster_id = ? AND user_id = ?",
                (str(broadcaster_id), str(user_id))
            )

        return f"sold:{weapon}:{sale_value}:{int(balance['points'])}"

    async def get_inventory(self, broadcaster_id: str, user_id: str) -> tuple[list[tuple[str, int]], str | None, int, dict[str, int]]:
        async with self.db.acquire() as connection:
            rows = await connection.fetchall(
                "SELECT item_id, quantity, durability FROM raid_boss_inventory WHERE broadcaster_id IN (?, '') AND user_id = ? AND quantity > 0 ORDER BY item_id",
                (str(broadcaster_id), str(user_id))
            )
            player = await connection.fetchone(
                "SELECT equipped_weapon, potion_attacks_remaining, second_wind_charges, berserk_charges, lucky_dice_charges, fools_card_charges FROM raid_boss_players WHERE broadcaster_id = ? AND user_id = ?",
                (str(broadcaster_id), str(user_id))
            )

        weapons = [(str(row["item_id"]), int(row["quantity"])) for row in rows]
        equipped = str(player["equipped_weapon"]) if player and player["equipped_weapon"] else None
        if equipped and not any(item == equipped for item, _ in weapons):
            equipped = None
        equipped_durability = next((int(row["durability"]) for row in rows if str(row["item_id"]) == equipped), 0)
        potions = {
            "power": int(player["potion_attacks_remaining"]) if player else 0,
            "second_wind": int(player["second_wind_charges"]) if player else 0,
            "berserk": int(player["berserk_charges"]) if player else 0,
            "lucky_dice": int(player["lucky_dice_charges"]) if player else 0,
            "fools_card": int(player["fools_card_charges"]) if player else 0
        }
        return weapons, equipped, equipped_durability, potions

    async def repair(self, broadcaster_id: str, user_id: str, weapon: str, config: RaidBossConfig) -> int | str:
        async with self._shared_inventory_lock:
            return await self._repair(broadcaster_id, user_id, weapon, config)

    async def _repair(self, broadcaster_id: str, user_id: str, weapon: str, config: RaidBossConfig) -> int | str:
        weapon = self.normalize_item(weapon, config)

        if weapon not in WEAPON_TYPES:
            return "invalid"

        async with self.db.acquire() as connection, immediate_transaction(connection):
            owned = await connection.fetchone(
                "SELECT durability FROM raid_boss_inventory WHERE broadcaster_id = ? AND user_id = ? AND item_id = ? AND quantity > 0",
                (self.inventory_scope(broadcaster_id, weapon), str(user_id), weapon)
            )

            if owned is None:
                return "not_owned"

            max_durability = self.weapon_max_durability(weapon, config)
            durability = max(0, int(owned["durability"]))

            if durability >= max_durability:
                return "full"

            missing = max_durability - durability
            full_cost = self.weapon_repair_cost(weapon, config)
            repair_cost = (full_cost * missing + max_durability - 1) // max_durability

            balance = await connection.fetchone(
                "SELECT points FROM viewers WHERE broadcaster_id = ? AND user_id = ?",
                (str(broadcaster_id), str(user_id))
            )

            if balance is None or int(balance["points"]) < repair_cost:
                return "insufficient"

            await connection.execute(
                "UPDATE viewers SET points = points - ? WHERE broadcaster_id = ? AND user_id = ?",
                (repair_cost, str(broadcaster_id), str(user_id))
            )
            await connection.execute(
                "UPDATE raid_boss_inventory SET durability = ? WHERE broadcaster_id = ? AND user_id = ? AND item_id = ?",
                (max_durability, self.inventory_scope(broadcaster_id, weapon), str(user_id), weapon)
            )

            await self._record_community_progress(connection, broadcaster_id, user_id, "repairs")

        return repair_cost

    async def get_dashboard_metrics(self, broadcaster_id: str) -> dict[str, object] | None:
        query = """
        SELECT events.id, events.boss_name, events.boss_type, events.boss_tier,
               events.max_hp, events.current_hp, events.reward_pool, events.status,
               events.stream_limit,
               (SELECT COUNT(*) FROM raid_boss_streams WHERE event_id = events.id) AS streams_used,
               (SELECT COUNT(*) FROM raid_boss_attacks WHERE event_id = events.id) AS total_attacks,
               (SELECT COUNT(DISTINCT user_id) FROM raid_boss_attacks WHERE event_id = events.id) AS unique_attackers,
               (SELECT COALESCE(SUM(damage), 0) FROM raid_boss_contributions WHERE event_id = events.id) AS total_damage,
               (SELECT COALESCE(SUM(damage), 0) FROM raid_boss_contributions WHERE event_id = events.id) * 1.0 / MAX((SELECT COUNT(*) FROM raid_boss_attacks WHERE event_id = events.id), 1) AS average_damage,
               (SELECT COUNT(*) FROM raid_boss_attacks WHERE event_id = events.id AND weapon IS NOT NULL) AS weapon_attacks,
               (SELECT COALESCE(SUM(potion_used), 0) FROM raid_boss_attacks WHERE event_id = events.id) AS potion_attacks,
               (SELECT COALESCE(SUM(critical_hit), 0) FROM raid_boss_attacks WHERE event_id = events.id) AS critical_hits
        FROM raid_boss_events AS events
        WHERE events.id = COALESCE(
            (SELECT joined.event_id FROM mimic_channels AS joined
             JOIN raid_boss_events AS shared ON shared.id = joined.event_id
             WHERE joined.broadcaster_id = ? AND shared.status = 'active'), (
            SELECT id FROM raid_boss_events
            WHERE broadcaster_id = ?
            ORDER BY id DESC
            LIMIT 1
        ))
        """

        async with self.db.acquire() as connection:
            row = await connection.fetchone(query, (str(broadcaster_id), str(broadcaster_id)))

        if row is None:
            return None

        max_hp = int(row["max_hp"])
        current_hp = int(row["current_hp"])
        return {
            "event_id": int(row["id"]),
            "boss_name": str(row["boss_name"]),
            "boss_type": str(row["boss_type"]),
            "boss_tier": str(row["boss_tier"]),
            "max_hp": max_hp,
            "current_hp": current_hp,
            "hp_percent": round(current_hp / max_hp * 100, 1),
            "reward_pool": int(row["reward_pool"]),
            "status": str(row["status"]),
            "stream_limit": int(row["stream_limit"]),
            "streams_used": int(row["streams_used"]),
            "total_attacks": int(row["total_attacks"]),
            "unique_attackers": int(row["unique_attackers"]),
            "total_damage": int(row["total_damage"]),
            "average_damage": round(float(row["average_damage"]), 1),
            "weapon_attacks": int(row["weapon_attacks"]),
            "potion_attacks": int(row["potion_attacks"]),
            "critical_hits": int(row["critical_hits"])
        }

    async def get_recent_events(self, broadcaster_id: str, limit: int = 5) -> list[dict[str, object]]:
        query = """
        SELECT events.id, events.boss_name, events.boss_type, events.boss_tier, events.status,
               events.max_hp, events.current_hp, events.reward_pool, events.spawned_at,
               (SELECT COUNT(DISTINCT user_id) FROM raid_boss_attacks WHERE event_id = events.id) AS unique_attackers,
               (SELECT COALESCE(SUM(damage), 0) FROM raid_boss_contributions WHERE event_id = events.id) AS total_damage
        FROM raid_boss_events AS events
        WHERE (events.broadcaster_id = ?1 OR (events.boss_tier = 'mimic' AND events.id IN
               (SELECT event_id FROM mimic_channels WHERE broadcaster_id = ?1)))
          AND events.status IN ('defeated', 'failed')
        ORDER BY events.id DESC
        LIMIT ?
        """
        contributor_query = self._CONTRIBUTORS + " LIMIT 10"

        async with self.db.acquire() as connection:
            rows = await connection.fetchall(query, (str(broadcaster_id), max(1, limit)))
            events = []

            for row in rows:
                contributors = await connection.fetchall(contributor_query, (int(row["id"]),))
                events.append({
                    "boss_name": str(row["boss_name"]),
                    "boss_type": str(row["boss_type"]),
                    "boss_tier": str(row["boss_tier"]),
                    "status": public_raid_status(str(row["boss_tier"]), str(row["status"])),
                    "max_hp": int(row["max_hp"]),
                    "current_hp": int(row["current_hp"]),
                    "reward_pool": int(row["reward_pool"]),
                    "spawned_at": str(row["spawned_at"]),
                    "unique_attackers": int(row["unique_attackers"]),
                    "total_damage": int(row["total_damage"]),
                    "contributors": [(str(contributor["username"]), int(contributor["total_damage"])) for contributor in contributors]
                })

        return events

    async def get_contributors(self, broadcaster_id: str) -> list[tuple[str, int]]:
        event = await self.get_active_event(broadcaster_id)

        if event is None:
            return []

        query = self._CONTRIBUTORS

        async with self.db.acquire() as connection:
            rows = await connection.fetchall(query, (event.id,))

        return [(str(row["username"]), int(row["total_damage"])) for row in rows]

    async def get_leaderboard(self, broadcaster_id: str, limit: int = 5) -> list[tuple[str, int]]:
        event = await self.get_active_event(broadcaster_id)

        if event is None:
            return []

        query = self._CONTRIBUTORS + " LIMIT ?"

        async with self.db.acquire() as connection:
            rows = await connection.fetchall(query, (event.id, max(1, limit)))

        return [(str(row["username"]), int(row["total_damage"])) for row in rows]

    async def get_latest_loot(self, broadcaster_id: str, user_id: str, *, mimic_only: bool = False) -> dict[str, object] | None:
        query = """
        SELECT events.id, events.boss_name, events.boss_tier, events.current_hp, summaries.contribution_points, summaries.final_hit_points, summaries.bonus_points
        FROM raid_boss_events AS events
        LEFT JOIN raid_boss_reward_summaries AS summaries
          ON summaries.event_id = events.id
         AND summaries.user_id = ?2
        WHERE (events.broadcaster_id = ?1 OR (events.boss_tier = 'mimic' AND events.id IN
               (SELECT event_id FROM mimic_channels WHERE broadcaster_id = ?1)))
          AND events.status IN ('defeated', 'failed')
          AND (?3 = 0 OR events.boss_tier = 'mimic')
        ORDER BY events.id DESC
        LIMIT 1
        """

        async with self.db.acquire() as connection:
            row = await connection.fetchone(query, (str(broadcaster_id), str(user_id), mimic_only))

            if row is None:
                return None

            if row["boss_tier"] == "mimic":
                # Match settle_mimic's global ordering. Historical random rolls were never logged.
                participant = await connection.fetchone("""
                    WITH ranks AS (
                        SELECT user_id, ROW_NUMBER() OVER (ORDER BY SUM(damage) DESC, user_id) AS place
                        FROM mistletoe_2026_contributions GROUP BY user_id
                    )
                    SELECT place, EXISTS (
                        SELECT 1 FROM raid_boss_contributions
                        WHERE event_id=? AND broadcaster_id=? AND user_id=ranks.user_id
                    ) AS local FROM ranks WHERE user_id=?
                """, (row["id"], str(broadcaster_id), str(user_id)))
                if participant:
                    reward = mistletoe.finale_reward(int(row["current_hp"]), participant["place"])
                    return {
                        "boss_name": row["boss_name"],
                        "total_points": reward.points_per_participating_channel if participant["local"] else 0,
                        "global_pet_tickets": reward.global_pet_tickets,
                        "guaranteed_mythicals": reward.guaranteed_mythicals,
                        "rank": participant["place"],
                    }

            items = await connection.fetchall(
                "SELECT item_id FROM raid_boss_reward_items WHERE event_id = ? AND user_id = ? ORDER BY item_id",
                (int(row["id"]), str(user_id))
            )

        contribution_points = int(row["contribution_points"] or 0)
        final_hit_points = int(row["final_hit_points"] or 0)
        bonus_points = int(row["bonus_points"] or 0)
        return {
            "boss_name": str(row["boss_name"]),
            "contribution_points": contribution_points,
            "final_hit_points": final_hit_points,
            "bonus_points": bonus_points,
            "total_points": contribution_points + final_hit_points + bonus_points,
            "items": tuple(str(item["item_id"]) for item in items)
        }

    async def end_encounter(self, broadcaster_id: str, event_id: int) -> str | None:
        """Conclude only the observed hunt and announce its committed damage."""
        async with self.db.acquire() as connection, immediate_transaction(connection):
            row = await connection.fetchone("""
                SELECT id, boss_name, boss_type, boss_tier, max_hp, current_hp, reward_pool,
                       status, stream_limit,
                       (SELECT COUNT(*) FROM raid_boss_streams WHERE event_id = raid_boss_events.id) AS streams_used
                FROM raid_boss_events
                WHERE id = ? AND broadcaster_id = ? AND status = 'active' AND boss_tier != 'mimic'
            """, (event_id, str(broadcaster_id)))
            if row is None:
                return None
            event = self._event_from_row(row)
            resolved = await self._resolve_event(connection, broadcaster_id, event, False, None, None)
            if resolved is None:
                return None
        reward, _ = resolved
        self._finish_resolution(broadcaster_id, event, "failed", reward)
        return raid_conclusion_message(event, event.max_hp - event.current_hp, reward)

    async def resolve(self, broadcaster_id: str, defeated: bool, final_hitter_id: str | None = None, final_hitter_name: str | None = None, *, takeover: bool = False) -> int:
        event = await self.get_active_event(broadcaster_id)

        if event is None:
            return 0

        if event.boss_tier == "mimic":
            return 0
        async with self.db.acquire() as connection, immediate_transaction(connection):
            resolved = await self._resolve_event(
                connection, broadcaster_id, event, defeated, final_hitter_id, final_hitter_name, takeover=takeover,
            )
        if resolved is None:
            return 0
        awarded_points, _ = resolved
        self._finish_resolution(broadcaster_id, event, "defeated" if defeated else "failed", awarded_points)
        return awarded_points

    async def _resolve_event(
        self, connection, broadcaster_id: str, event: RaidBossEvent, defeated: bool,
        final_hitter_id: str | None, final_hitter_name: str | None, *,
        takeover: bool = False, drop_config: RaidBossConfig | None = None,
    ) -> tuple[int, tuple[tuple[str, str], ...]] | None:
        status = "defeated" if defeated else "failed"

        difficulty = await load_difficulty(connection, broadcaster_id) if event.boss_tier == "mini" and not takeover else None
        resolution = await connection.fetchone(
            """
            UPDATE raid_boss_events
            SET status = ?, final_hitter_id = ?, final_hitter_name = ?, rewards_paid = 1
            WHERE id = ? AND status = 'active' AND rewards_paid = 0
            RETURNING final_hit_reward, current_hp
            """,
            (status, final_hitter_id, final_hitter_name, event.id)
        )

        if resolution is None:
            return None

        damage_dealt = event.max_hp if takeover else event.max_hp - int(resolution["current_hp"])
        payout_pool = round(event.reward_pool * damage_dealt / event.max_hp)
        payout_pool = minimum_main_boss_pool(event.boss_tier, defeated, damage_dealt, event.max_hp, payout_pool)

        if difficulty is not None:
            streams = await connection.fetchone("SELECT COUNT(*) AS count FROM raid_boss_streams WHERE event_id = ?", (event.id,))
            await save_difficulty(connection, broadcaster_id, difficulty.after_result(event.max_hp, defeated, int(streams["count"])))

        contributions = await connection.fetchall(
            self._CONTRIBUTORS,
            (event.id,)
        )

        total_contribution_rewards = 0

        if damage_dealt > 0:
            base_reward = payout_pool // len(contributions) if contributions else 0

            for rank, contribution in enumerate(contributions, start=1):
                reward = int(base_reward * self.contribution_reward_multiplier(rank, len(contributions)))
                if self.pets is not None:
                    reward += (reward * await self.pets.bonus_bps(contribution["user_id"], RAID_PROFIT, connection)) // 10_000
                total_contribution_rewards += reward
                await self._add_points(connection, broadcaster_id, contribution["user_id"], contribution["username"], reward)
                await connection.execute(
                    """
                    INSERT INTO raid_boss_reward_summaries (event_id, broadcaster_id, user_id, username, contribution_points)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(event_id, user_id) DO UPDATE SET contribution_points = excluded.contribution_points, username = excluded.username
                    """,
                    (event.id, str(broadcaster_id), str(contribution["user_id"]), str(contribution["username"]), reward)
                )

        if defeated and final_hitter_id and final_hitter_name:
            final_hit_reward = int(resolution["final_hit_reward"])
            if self.pets is not None:
                final_hit_reward += (final_hit_reward * await self.pets.bonus_bps(final_hitter_id, RAID_PROFIT, connection)) // 10_000
            await self._add_points(connection, broadcaster_id, final_hitter_id, final_hitter_name, final_hit_reward)
            await connection.execute(
                """
                INSERT INTO raid_boss_reward_summaries (event_id, broadcaster_id, user_id, username, final_hit_points)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(event_id, user_id) DO UPDATE SET final_hit_points = excluded.final_hit_points, username = excluded.username
                """,
                (event.id, str(broadcaster_id), str(final_hitter_id), str(final_hitter_name), final_hit_reward)
            )

        if defeated and event.boss_tier == "tutorial":
            await connection.execute(
                """
                INSERT INTO raid_boss_channel_state (broadcaster_id, tutorial_completed)
                VALUES (?, 1)
                ON CONFLICT(broadcaster_id) DO UPDATE SET tutorial_completed = 1
                """,
                (str(broadcaster_id),)
            )

        drops = ()
        if drop_config is not None and total_contribution_rewards > 0:
            drops = await self._grant_drops(connection, broadcaster_id, event, drop_config, contributions)
        await connection.execute("DELETE FROM raid_boss_schedules WHERE broadcaster_id = ?", (str(broadcaster_id),))
        return total_contribution_rewards, drops

    def _finish_resolution(self, broadcaster_id: str, event: RaidBossEvent, status: str, awarded_points: int) -> None:
        LOGGER.info("[Raid Bosses] Resolved %s as %s with %d contribution points awarded.", event.boss_name, status, awarded_points)
        reminder_task = self.reminder_tasks.pop(str(broadcaster_id), None)

        if reminder_task is not None:
            reminder_task.cancel()

        self.reminder_message_counts.pop(str(broadcaster_id), None)
        self.reminder_activity_events.pop(str(broadcaster_id), None)

    async def _award_victory_drops(self, broadcaster_id: str, event: RaidBossEvent, config: RaidBossConfig) -> tuple[tuple[str, str], ...]:
        async with self.db.acquire() as connection, immediate_transaction(connection):
            contributors = await connection.fetchall(
                self._CONTRIBUTORS,
                (event.id,)
            )

            drops = await self._grant_drops(connection, broadcaster_id, event, config, contributors)
        self._log_drops(event, drops)
        return drops

    @staticmethod
    def _log_drops(event, drops):
        for recipient_name, item_id in drops:
            LOGGER.info("[Raid Bosses] Awarded %s to %s for defeating %s.", item_id, recipient_name, event.boss_name)

    async def _grant_drops(self, connection, broadcaster_id, event, config, contributors):
        awards: list[tuple[str, str, str]] = []

        if event.boss_tier == "tutorial":
            starter_weapons = tuple(BASIC_WEAPON_TYPES)

            for contributor in contributors:
                recipient_id = str(contributor["user_id"])
                recipient_name = str(contributor["username"])
                owned_rows = await connection.fetchall(
                    "SELECT item_id FROM raid_boss_inventory WHERE broadcaster_id = ? AND user_id = ? AND quantity > 0",
                    (str(broadcaster_id), recipient_id)
                )
                owned_weapons = {str(row["item_id"]) for row in owned_rows}
                available_weapons = tuple(weapon for weapon in starter_weapons if weapon not in owned_weapons)

                if available_weapons:
                    awards.append((recipient_id, recipient_name, random.choice(available_weapons)))
                else:
                    await self._ensure_player(connection, broadcaster_id, recipient_id, recipient_name)
                    await self._add_points(connection, broadcaster_id, recipient_id, recipient_name, config.tutorial_complete_collection_points)
                    awards.append((recipient_id, recipient_name, f"{config.tutorial_complete_collection_points}_points"))
        else:
            mythical_weapon = next(item_id for item_id, weapon_type in UNIQUE_WEAPON_TYPES.items() if weapon_type == event.boss_type)

            contributor_count = len(contributors)
            top_count = max(1, math.ceil(contributor_count * config.top_contributor_percent)) if contributor_count else 0

            for contributor in contributors[:top_count]:
                recipient = (str(contributor["user_id"]), str(contributor["username"]))

                rare_bonus = await self.pets.bonus_bps(recipient[0], RARE_DROP_CHANCE, connection) / 10_000 if self.pets is not None else 0
                if random.random() < config.top_contributor_unique_drop_chance + rare_bonus:
                    awards.append((*recipient, mythical_weapon))

                if event.boss_tier == "main" and random.random() < config.blessed_unique_drop_chance:
                    awards.append((*recipient, random.choice(tuple(BLESSED_UNIQUE_WEAPON_TYPES))))

            for contributor in contributors:
                if random.random() < config.basic_weapon_drop_chance:
                    awards.append((
                        str(contributor["user_id"]),
                        str(contributor["username"]),
                        random.choice(tuple(BASIC_WEAPON_TYPES))
                    ))

        for recipient_id, recipient_name, item_id in awards:
            if item_id.endswith("_points"):
                bonus_points = int(item_id.removesuffix("_points"))
                await connection.execute(
                    """
                    INSERT INTO raid_boss_reward_summaries (event_id, broadcaster_id, user_id, username, bonus_points)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(event_id, user_id) DO UPDATE SET bonus_points = bonus_points + excluded.bonus_points, username = excluded.username
                    """,
                    (event.id, str(broadcaster_id), recipient_id, recipient_name, bonus_points)
                )
                continue

            await self._ensure_player(connection, broadcaster_id, recipient_id, recipient_name)

            if item_id in BASIC_WEAPON_TYPES:
                await self._add_weapon_copy(connection, self.inventory_scope(broadcaster_id, item_id),
                                            recipient_id, item_id, self.weapon_max_durability(item_id, config))
            else:
                await connection.execute(
                    """
                    INSERT INTO raid_boss_inventory (broadcaster_id, user_id, item_id, quantity, durability)
                    VALUES (?, ?, ?, 1, ?)
                    ON CONFLICT(broadcaster_id, user_id, item_id) DO UPDATE SET
                        quantity = 1,
                        durability = MAX(durability, excluded.durability)
                    """,
                    (self.inventory_scope(broadcaster_id, item_id), recipient_id, item_id, self.weapon_max_durability(item_id, config))
                )
            await connection.execute(
                "INSERT OR IGNORE INTO raid_boss_reward_items (event_id, broadcaster_id, user_id, item_id) VALUES (?, ?, ?, ?)",
                (event.id, str(broadcaster_id), recipient_id, item_id)
            )

        return tuple((recipient_name, item_id) for _, recipient_name, item_id in awards)

    async def _get_player(self, broadcaster_id: str, user_id: str):
        async with self.db.acquire() as connection:
            return await connection.fetchone(
                """
                SELECT inventory.item_id AS equipped_weapon, players.potion_attacks_remaining,
                       players.second_wind_charges, players.berserk_charges,
                       players.lucky_dice_charges, players.fools_card_charges,
                       COALESCE(inventory.durability, 0) AS weapon_durability
                FROM raid_boss_players AS players
                LEFT JOIN raid_boss_inventory AS inventory
                  ON inventory.broadcaster_id IN (players.broadcaster_id, '')
                 AND inventory.user_id = players.user_id
                 AND inventory.item_id = players.equipped_weapon AND inventory.quantity > 0
                WHERE players.broadcaster_id = ? AND players.user_id = ?
                """,
                (str(broadcaster_id), str(user_id))
            )

    @staticmethod
    async def _ensure_player(connection, broadcaster_id: str, user_id: str, username: str) -> None:
        await connection.execute(
            """
            INSERT INTO raid_boss_players (broadcaster_id, user_id, username)
            VALUES (?, ?, ?)
            ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET username = excluded.username
            """,
            (str(broadcaster_id), str(user_id), username)
        )

    async def _add_points(self, connection, broadcaster_id: str, user_id: str, username: str, amount: int) -> None:
        if amount <= 0:
            return

        await connection.execute(
            """
            INSERT INTO viewers (broadcaster_id, user_id, username, points, messages)
            VALUES (?, ?, ?, ?, 0)
            ON CONFLICT(broadcaster_id, user_id) DO UPDATE SET username = excluded.username, points = points + excluded.points
            """,
            (str(broadcaster_id), str(user_id), username, amount)
        )

        if self.chatter_stats is not None:
            await self.chatter_stats.record_points_earned(broadcaster_id, user_id, amount, connection)

    @staticmethod
    def _event_from_row(row) -> RaidBossEvent:
        return RaidBossEvent(
            id=int(row["id"]),
            boss_name=str(row["boss_name"]),
            boss_type=str(row["boss_type"]),
            boss_tier=str(row["boss_tier"]),
            max_hp=int(row["max_hp"]),
            current_hp=int(row["current_hp"]),
            reward_pool=int(row["reward_pool"]),
            status=str(row["status"]),
            stream_limit=int(row["stream_limit"]),
            streams_used=int(row["streams_used"])
        )
