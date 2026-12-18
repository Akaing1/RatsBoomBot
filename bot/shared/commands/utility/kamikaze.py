import asyncio
import logging
import random
import time
from datetime import datetime

from rpg_minigame.mistletoe import START, END, EVENT_TIMEZONE
from storage import snowball_state
from storage.transactions import immediate_transaction

from twitchio.ext import commands

from bot.profiles import GlobalCommandName, get_active_profile
from bot.shared.commands.converters import LocalizedUser
from bot.shared.commands.helpers import get_context_broadcaster_id, is_global_command_enabled

LOGGER = logging.getLogger("RatBoomBot")


class KamikazeCommands(commands.Component):
    KAMIKAZE_DURATION_SECONDS = 10
    KAMIKAZE_SUCCESS_THRESHOLD = 90
    REMOD_DELAY_SECONDS = 12
    KAMIKAZE_COOLDOWN_SECONDS = 60 * 10
    KAMIKAZE_COOLDOWN_NOTICE_SPLIT_SECONDS = 60 * 5

    def __init__(self, bot):
        self.bot = bot
        self._remod_tasks: set[asyncio.Task] = set()
        self._kamikaze_cooldowns: dict[tuple[str, str], float] = {}
        self._kamikaze_cooldown_notices: dict[tuple[str, str], set[str]] = {}

    @staticmethod
    def is_broadcaster(user_id: str, broadcaster_id: str) -> bool:
        return str(user_id) == str(broadcaster_id)

    def is_protected_target(self, user_id: str, broadcaster_id: str) -> bool:
        if self.is_broadcaster(user_id, broadcaster_id) or self.is_bot(user_id):
            return True

        profile = get_active_profile(broadcaster_id)

        if profile is None:
            return False

        return profile.is_user_protected(user_id)

    def is_bot(self, user_id: str) -> bool:
        bot_id = getattr(self.bot, "bot_id", None)

        if bot_id is None:
            bot_user = getattr(self.bot, "user", None)
            bot_id = getattr(bot_user, "id", None)

        if bot_id is None:
            return False

        return str(user_id) == str(bot_id)

    def get_kamikaze_cooldown_remaining(self, broadcaster_id: str, user_id: str) -> int:
        key = (str(broadcaster_id), str(user_id))
        cooldown_ends_at = self._kamikaze_cooldowns.get(key)

        if cooldown_ends_at is None:
            return 0

        remaining = cooldown_ends_at - time.monotonic()

        if remaining <= 0:
            self._kamikaze_cooldowns.pop(key, None)
            self._kamikaze_cooldown_notices.pop(key, None)
            return 0

        return max(1, int(remaining) + 1)

    def start_kamikaze_cooldown(self, broadcaster_id: str, user_id: str) -> None:
        key = (str(broadcaster_id), str(user_id))
        self._kamikaze_cooldowns[key] = time.monotonic() + self.KAMIKAZE_COOLDOWN_SECONDS
        self._kamikaze_cooldown_notices[key] = set()

    def should_send_kamikaze_cooldown_notice(self, broadcaster_id: str, user_id: str, remaining_seconds: int) -> bool:
        key = (str(broadcaster_id), str(user_id))
        notice_window = "final" if remaining_seconds <= self.KAMIKAZE_COOLDOWN_NOTICE_SPLIT_SECONDS else "initial"
        sent_windows = self._kamikaze_cooldown_notices.setdefault(key, set())

        if notice_window in sent_windows:
            return False

        sent_windows.add(notice_window)
        return True

    @staticmethod
    def format_cooldown(seconds: int) -> str:
        minutes, remaining_seconds = divmod(seconds, 60)

        if minutes and remaining_seconds:
            return f"{minutes}m {remaining_seconds}s"

        if minutes:
            return f"{minutes}m"

        return f"{remaining_seconds}s"

    async def is_moderator(self, channel, target_id: str, target_name: str, broadcaster_id: str) -> bool:
        try:
            moderators = channel.fetch_moderators(user_ids=[target_id], max_results=1)

            async for moderator in moderators:
                if str(moderator.id) == target_id:
                    LOGGER.debug(
                        "[Kamikaze] Confirmed %s is a moderator in broadcaster %s.",
                        target_name,
                        broadcaster_id
                    )
                    return True
        except Exception:
            LOGGER.exception(
                "[Kamikaze] Failed to check moderator status for %s in broadcaster %s.",
                target_name,
                broadcaster_id
            )

        return False

    async def timeout_user(self, channel, broadcaster_id: str, user_id: str, username: str, duration=None, reason="Blown up.") -> bool:
        try:
            await channel.timeout_user(
                moderator=broadcaster_id,
                user=user_id,
                duration=duration or self.KAMIKAZE_DURATION_SECONDS,
                reason=reason
            )
        except Exception:
            LOGGER.exception(
                "[Kamikaze] Failed to time out user %s in broadcaster %s.",
                username,
                broadcaster_id
            )
            return False

        return True

    async def restore_moderator(self, channel, broadcaster_id: str, target_id: str, target_name: str) -> None:
        try:
            await asyncio.sleep(self.REMOD_DELAY_SECONDS)
            await channel.add_moderator(user=target_id)
        except asyncio.CancelledError:
            LOGGER.debug(
                "[Kamikaze] Moderator restoration was cancelled for %s in broadcaster %s.",
                target_name,
                broadcaster_id
            )
            raise
        except Exception:
            LOGGER.exception(
                "[Kamikaze] Failed to restore moderator status for %s in broadcaster %s.",
                target_name,
                broadcaster_id
            )
            return

        LOGGER.info(
            "[Kamikaze] Restored moderator status for %s in broadcaster %s.",
            target_name,
            broadcaster_id
        )

    def schedule_moderator_restoration(self, channel, broadcaster_id: str, target_id: str, target_name: str) -> None:
        task = asyncio.create_task(
            self.restore_moderator(channel, broadcaster_id, target_id, target_name),
            name=f"restore-moderator-{broadcaster_id}-{target_id}"
        )

        self._remod_tasks.add(task)
        task.add_done_callback(self._remod_tasks.discard)

        LOGGER.info(
            "[Kamikaze] Scheduled moderator restoration for %s in broadcaster %s.",
            target_name,
            broadcaster_id
        )

    async def timeout_with_moderator_restore(self, channel, broadcaster_id: str, user_id: str, username: str, **options) -> bool:
        was_moderator = await self.is_moderator(channel, user_id, username, broadcaster_id)
        timed_out = await self.timeout_user(channel, broadcaster_id, user_id, username, **options)

        if not timed_out:
            return False

        if was_moderator:
            self.schedule_moderator_restoration(channel, broadcaster_id, user_id, username)

        return True

    async def reserve_game_action(self, ctx, channel, user, *, snowball=False):
        layers = 0
        remaining = self.get_kamikaze_cooldown_remaining(channel, user)
        if not remaining and START <= datetime.now(EVENT_TIMEZONE) < END:
            remaining, layers = await snowball_state.reserve_throw(
                self.bot.services.achievements.db, channel, user, self.KAMIKAZE_COOLDOWN_SECONDS, snowball
            )
        if remaining:
            if self.should_send_kamikaze_cooldown_notice(channel, user, remaining):
                await ctx.reply(f"Try again in {self.format_cooldown(remaining)}.")
            return None
        self.start_kamikaze_cooldown(channel, user)
        return layers

    @commands.command(name="kamikaze")
    async def kamikaze(self, ctx: commands.Context, target: LocalizedUser = None) -> None:
        services = self.bot.services

        if services is None:
            LOGGER.warning(
                "[Commands] !kamikaze could not run because services are unavailable."
            )
            return

        broadcaster_id = get_context_broadcaster_id(ctx)

        if broadcaster_id is None:
            LOGGER.warning(
                "[Commands] !kamikaze could not resolve its broadcaster."
            )
            return

        if not is_global_command_enabled(self.bot, ctx, GlobalCommandName.KAMIKAZE):
            LOGGER.debug(
                "[Kamikaze] Kamikaze is disabled for broadcaster %s.",
                broadcaster_id
            )
            return

        caller = ctx.chatter
        caller_id = str(caller.id)
        target_name = target.name if target else caller.name
        channel = self.bot.create_partialuser(broadcaster_id)

        LOGGER.debug(
            "[Commands] User %s invoked !kamikaze against %s in broadcaster %s.",
            caller.name,
            target_name,
            broadcaster_id
        )

        cooldown_remaining = self.get_kamikaze_cooldown_remaining(broadcaster_id, caller_id)

        if cooldown_remaining > 0:
            should_send_notice = self.should_send_kamikaze_cooldown_notice(
                broadcaster_id,
                caller_id,
                cooldown_remaining
            )

            if should_send_notice:
                cooldown_text = self.format_cooldown(cooldown_remaining)

                LOGGER.debug(
                    "[Commands] User %s attempted !kamikaze during cooldown in broadcaster %s with %s remaining.",
                    caller.name,
                    broadcaster_id,
                    cooldown_text
                )

                await ctx.reply(f"!kamikaze is on cooldown for you. Try again in {cooldown_text}.")

            return

        if target is None or caller_id == str(target.id):
            if self.is_protected_target(caller_id, broadcaster_id):
                LOGGER.info(
                    "[Kamikaze] Protected user %s attempted to target themselves with !kamikaze in broadcaster %s.",
                    caller.name,
                    broadcaster_id
                )

                await ctx.reply("Protected users must choose someone else to bomb.")
                return

            if await self.reserve_game_action(ctx, broadcaster_id, caller_id) is None:
                return

            await ctx.reply("You bomb yourself...")

            timed_out = await self.timeout_with_moderator_restore(channel, broadcaster_id, caller_id, caller.name)

            if not timed_out:
                return

            LOGGER.info(
                "[Kamikaze] User %s timed themselves out for %d seconds in broadcaster %s.",
                caller.name,
                self.KAMIKAZE_DURATION_SECONDS,
                broadcaster_id
            )
            return

        target_id = str(target.id)
        caller_is_protected = self.is_protected_target(caller_id, broadcaster_id)
        target_is_protected = self.is_protected_target(target_id, broadcaster_id)

        if caller_is_protected and target_is_protected:
            LOGGER.info(
                "[Kamikaze] Protected user %s attempted to target protected user %s with !kamikaze in broadcaster %s.",
                caller.name,
                target.name,
                broadcaster_id
            )

            await ctx.reply("Protected users cannot use !kamikaze on each other.")
            return

        if target_is_protected:
            if await self.reserve_game_action(ctx, broadcaster_id, caller_id) is None:
                return

            await ctx.reply(f"{caller.name} tried to bomb a protected target and blew themselves up instead.")

            timed_out = await self.timeout_with_moderator_restore(channel, broadcaster_id, caller_id, caller.name)

            if not timed_out:
                return

            LOGGER.info(
                "[Kamikaze] User %s targeted protected user %s with !kamikaze and was timed out in broadcaster %s.",
                caller.name,
                target.name,
                broadcaster_id
            )
            return

        if caller_is_protected:
            if await self.reserve_game_action(ctx, broadcaster_id, caller_id) is None:
                return

            timed_out = await self.timeout_with_moderator_restore(channel, broadcaster_id, target_id, target.name)

            if not timed_out:
                return

            await services.achievements.record_kamikaze_success(broadcaster_id, ctx.payload.id, caller_id, target_id)

            LOGGER.info(
                "[Kamikaze] Protected user %s guaranteed a !kamikaze hit against %s in broadcaster %s.",
                caller.name,
                target.name,
                broadcaster_id
            )

            await ctx.send(
                f"{caller.name}'s protected kamikaze guaranteed a hit! {target.name} has been "
                f"timed out for {self.KAMIKAZE_DURATION_SECONDS} seconds."
            )
            return

        if await self.reserve_game_action(ctx, broadcaster_id, caller_id) is None:
            return

        bomb_roll = random.randint(1, 100)
        pets = getattr(services, "pets", None)
        from pets.passives import KAMIKAZE_ODDS
        bonus_bps = await pets.bonus_bps(caller_id, KAMIKAZE_ODDS) if pets is not None else 0
        success_threshold = max(0, self.KAMIKAZE_SUCCESS_THRESHOLD - bonus_bps // 100)

        LOGGER.debug(
            "[Commands] !kamikaze rolled %d for user %s against %s.",
            bomb_roll,
            caller.name,
            target.name
        )

        if bomb_roll > success_threshold:
            timed_out = await self.timeout_with_moderator_restore(channel, broadcaster_id, target_id, target.name)

            if not timed_out:
                return

            await services.achievements.record_kamikaze_success(broadcaster_id, ctx.payload.id, caller_id, target_id)

            LOGGER.info(
                "[Kamikaze] User %s successfully timed out %s for %d seconds in broadcaster %s.",
                caller.name,
                target.name,
                self.KAMIKAZE_DURATION_SECONDS,
                broadcaster_id
            )

            await ctx.send(
                f"{target.name} has been blown up and timed out for "
                f"{self.KAMIKAZE_DURATION_SECONDS} seconds."
            )
            return

        timed_out = await self.timeout_with_moderator_restore(channel, broadcaster_id, caller_id, caller.name)

        if not timed_out:
            return

        await services.achievements.record_kamikaze_failure(broadcaster_id, ctx.payload.id, caller_id)

        LOGGER.info(
            "[Kamikaze] User %s missed !kamikaze and was timed out for %d seconds in broadcaster %s.",
            caller.name,
            self.KAMIKAZE_DURATION_SECONDS,
            broadcaster_id
        )

        await ctx.send(
            f"{caller.name} missed and blew themselves up~ they have been "
            f"timed out for {self.KAMIKAZE_DURATION_SECONDS} seconds."
        )

    @staticmethod
    async def unlock_holiday_badge(connection, user_id, badge):
        await connection.execute("""
            INSERT INTO achievement_unlocks (user_id,broadcaster_id,achievement_id,tier,unlocked_at)
            VALUES (?, '', ?, 4, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id,broadcaster_id,achievement_id,tier) DO NOTHING
        """, (user_id, badge))

    @commands.command(name="present")
    async def present(self, ctx: commands.Context):
        now = datetime.now(EVENT_TIMEZONE)
        channel = get_context_broadcaster_id(ctx)
        if not channel or not START <= now < END:
            return
        caller = ctx.chatter
        user = str(caller.id)
        points = self.bot.services.points
        async with points.db.acquire() as connection, immediate_transaction(connection):
            amount = random.randint(0, 500)
            await connection.execute("""
                INSERT OR IGNORE INTO holiday_presents_2026 VALUES (?, ?, ?, ?)
            """, (channel, user, now.date().isoformat(), amount))
            claimed = (await connection.fetchone("SELECT changes() AS n"))["n"]
            if claimed and amount:
                await connection.execute("""
                    INSERT INTO viewers (broadcaster_id,user_id,username,points,messages)
                    VALUES (?, ?, ?, ?, 0) ON CONFLICT(broadcaster_id,user_id)
                    DO UPDATE SET points=points+excluded.points, username=excluded.username
                """, (channel, user, caller.name, amount))
                if points.chatter_stats is not None:
                    await points.chatter_stats.record_points_earned(channel, user, amount, connection)
            elif claimed:
                await self.unlock_holiday_badge(connection, user, "coal_2026")
        if not claimed:
            await ctx.reply("You've already opened today's present here. Come back tomorrow!")
        elif amount:
            await ctx.reply(f"You unwrap a present filled with {amount} loyalty points!")
        else:
            await ctx.reply("A lump of coal! Santa even left a badge for your collection.")

    @commands.command(name="snowball")
    async def snowball(self, ctx: commands.Context, target: str = ""):
        channel = get_context_broadcaster_id(ctx)
        if not channel or not START <= datetime.now(EVENT_TIMEZONE) < END:
            return
        if not is_global_command_enabled(self.bot, ctx, GlobalCommandName.KAMIKAZE):
            return
        caller = ctx.chatter
        user = str(caller.id)
        if target.lower() == "roll":
            message = await snowball_state.roll(self.bot.services.achievements.db, channel, user, caller.name)
            if message:
                await ctx.reply(message)
            return
        victim = await self.bot.services.chatters.resolve(channel, target) if target else None
        if victim is None or str(victim.id) == user:
            await ctx.reply("Choose another chatter with !snowball @username, or pack snow with !snowball roll.")
            return
        protected = self.is_protected_target(user, channel)
        shielded = self.is_protected_target(str(victim.id), channel)
        if protected and shielded:
            await ctx.reply("Both snow forts are protected! Choose another chatter.")
            return
        layers = await self.reserve_game_action(ctx, channel, user, snowball=True)
        if layers is None:
            return
        hit = not shielded and (protected or random.randint(1, 100) <= 25 + layers * 5)
        duration = snowball_state.timeout_seconds(layers)
        recipient = victim if hit else caller
        db = self.bot.services.achievements.db
        async with db.acquire() as connection:
            await self.unlock_holiday_badge(connection, user, "snowball_2026")
        applied = await self.timeout_with_moderator_restore(
            self.bot.create_partialuser(channel), channel, str(recipient.id), recipient.name,
            duration=duration, reason="Holiday snowball fight!"
        )
        if not applied:
            await ctx.reply("The snowball crumbled before the timeout landed!")
        elif hit:
            async with db.acquire() as connection, immediate_transaction(connection):
                await connection.execute("""
                    INSERT INTO snowball_hits_2026 VALUES (?,1)
                    ON CONFLICT(user_id) DO UPDATE SET hits=hits+1
                """, (user,))
                total = (await connection.fetchone("SELECT hits FROM snowball_hits_2026 WHERE user_id=?", (user,)))["hits"]
            await ctx.send(f"Splat! {victim.name} is buried for {duration} seconds. {caller.name} has landed {total} snowballs!")
        else:
            await ctx.send(f"{caller.name} missed! {duration} seconds in the naughty corner to brush off the snow.")
