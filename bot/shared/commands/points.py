import logging
import random

from twitchio import User
from twitchio.ext import commands

from bot.profiles import FeatureName, GlobalCommandGroup, PointsConfig, get_active_profile, render_profile_message
from config.settings import settings
from bot.shared.commands.converters import LocalizedUser
from bot.shared.commands.helpers import get_context_broadcaster_id, is_feature_enabled, is_global_group_enabled

LOGGER = logging.getLogger("RatBoomBot")


class PointsCommandHandler:

    def __init__(self, bot):
        self.bot = bot

    @staticmethod
    def get_config(broadcaster_id: str) -> PointsConfig | None:
        profile = get_active_profile(broadcaster_id)

        if profile is None:
            return None

        return profile.points

    async def get_context(self, ctx: commands.Context, command_name: str) -> tuple[str, PointsConfig] | None:
        services = self.bot.services

        if services is None:
            LOGGER.warning(
                "[Commands] !%s could not run because services are unavailable.",
                command_name
            )
            return None

        broadcaster_id = get_context_broadcaster_id(ctx)

        if broadcaster_id is None:
            LOGGER.warning(
                "[Commands] !%s could not resolve its broadcaster.",
                command_name
            )
            return None

        if not is_feature_enabled(self.bot, ctx, FeatureName.POINTS):
            LOGGER.debug(
                "[Points] The points system is disabled for broadcaster %s.",
                broadcaster_id
            )
            return None

        if not is_global_group_enabled(self.bot, ctx, GlobalCommandGroup.POINTS):
            LOGGER.debug(
                "[Points] Global points commands are disabled for broadcaster %s.",
                broadcaster_id
            )
            return None

        config = self.get_config(broadcaster_id)

        if config is None:
            LOGGER.debug(
                "[Points] No active points configuration exists for broadcaster %s.",
                broadcaster_id
            )
            return None

        await services.points.track_message(ctx)
        return broadcaster_id, config

    @staticmethod
    def log_command(ctx: commands.Context, command_name: str) -> None:
        LOGGER.debug(
            "[Commands] User %s invoked %s in broadcaster %s.",
            ctx.chatter.name,
            command_name,
            ctx.broadcaster.id
        )

    @staticmethod
    async def send_message(ctx: commands.Context, template: str | None, **values) -> None:
        profile = get_active_profile(get_context_broadcaster_id(ctx))
        values["currency"] = (profile.points.display_name or "Points") if profile else "Points"
        message = render_profile_message(template, **values)

        if not message:
            LOGGER.debug(
                "[Points] Skipped points response because the message template was empty."
            )
            return

        await ctx.reply(message)

    async def show_balance(self, ctx: commands.Context, target: User | None, command_name: str) -> None:
        self.log_command(ctx, f"!{command_name}")

        context = await self.get_context(ctx, command_name)

        if context is None:
            return

        broadcaster_id, config = context
        services = self.bot.services

        if target is None:
            user_id = str(ctx.chatter.id)
            username = ctx.chatter.name
            template = config.messages.balance_self
        else:
            user_id = str(target.id)
            username = target.name
            template = config.messages.balance_other

        if target is not None and settings.BOT_ID and user_id == str(settings.BOT_ID):
            try:
                points = await services.points.get_gambling_loss_total(broadcaster_id)
            except Exception:
                LOGGER.exception("[Points] Failed to load the gambling-loss total for broadcaster %s.", broadcaster_id)
                return

            await ctx.reply(f"{points} points have been lost gambling in {ctx.broadcaster.name}'s channel! Gamble responsibly.")
            return

        try:
            points = await services.points.get_points(broadcaster_id, user_id)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to load balance for user %s in broadcaster %s.",
                user_id,
                broadcaster_id
            )
            return

        await self.send_message(ctx, template, username=username, points=points, command=command_name)

    async def show_leaderboard(self, ctx: commands.Context, command_name: str) -> None:
        self.log_command(ctx, f"!{command_name} leaderboard")

        context = await self.get_context(ctx, command_name)

        if context is None:
            return

        broadcaster_id, config = context
        services = self.bot.services

        try:
            rows = await services.points.get_leaderboard(broadcaster_id, limit=5)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to load leaderboard for broadcaster %s.",
                broadcaster_id
            )
            return

        if not rows:
            await self.send_message(ctx, config.messages.leaderboard_empty, command=command_name)
            return

        entries: list[str] = []

        for index, row in enumerate(rows):
            entry = render_profile_message(
                config.messages.leaderboard_entry,
                currency=config.display_name or "Points",
                position=index + 1,
                username=row["username"],
                points=row["points"],
                command=command_name
            )

            if entry:
                entries.append(entry)

        leaderboard = " | ".join(entries)

        await self.send_message(ctx, config.messages.leaderboard_title, leaderboard=leaderboard, command=command_name)

    async def reset_points(self, ctx: commands.Context, command_name: str) -> None:
        self.log_command(ctx, f"!{command_name} reset")

        context = await self.get_context(ctx, command_name)

        if context is None:
            return

        broadcaster_id, config = context
        services = self.bot.services

        if str(ctx.chatter.id) != broadcaster_id:
            LOGGER.info(
                "[Points] User %s was denied permission to reset points for broadcaster %s.",
                ctx.chatter.name,
                broadcaster_id
            )

            await self.send_message(ctx, config.messages.reset_denied, command=command_name)
            return

        try:
            await services.points.reset_all_points(broadcaster_id)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to reset points for broadcaster %s.",
                broadcaster_id
            )
            return

        LOGGER.warning(
            "[Points] Broadcaster %s reset all viewer points.",
            broadcaster_id
        )

        await self.send_message(ctx, config.messages.reset_success, command=command_name)

    async def add_points(self, ctx: commands.Context, target: User, amount: int, command_name: str) -> None:
        self.log_command(ctx, f"!{command_name} add")

        context = await self.get_context(ctx, command_name)

        if context is None:
            return

        broadcaster_id, config = context
        services = self.bot.services
        is_broadcaster = str(ctx.chatter.id) == broadcaster_id
        is_moderator = getattr(ctx.chatter, "moderator", False)

        if not (is_broadcaster or is_moderator):
            LOGGER.info(
                "[Points] User %s was denied permission to add points in broadcaster %s.",
                ctx.chatter.name,
                broadcaster_id
            )

            await self.send_message(ctx, config.messages.add_denied, command=command_name)
            return

        if amount <= 0:
            await self.send_message(ctx, config.messages.add_invalid, command=command_name)
            return

        try:
            await services.points.add_points(broadcaster_id=broadcaster_id, user_id=str(target.id), username=target.name, amount=amount, earned=False)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to add %d points to %s in broadcaster %s.",
                amount,
                target.name,
                broadcaster_id
            )
            return

        LOGGER.info(
            "[Points] User %s added %d points to %s in broadcaster %s.",
            ctx.chatter.name,
            amount,
            target.name,
            broadcaster_id
        )

        await self.send_message(ctx, config.messages.add_success, username=target.name, amount=amount, command=command_name)

    async def give_points(self, ctx: commands.Context, target: User, amount: int, command_name: str) -> None:
        self.log_command(ctx, f"!{command_name} give")

        context = await self.get_context(ctx, command_name)

        if context is None:
            return

        broadcaster_id, config = context
        services = self.bot.services
        sender_id = str(ctx.chatter.id)
        sender_name = ctx.chatter.name
        recipient_id = str(target.id)

        if sender_id == recipient_id:
            await self.send_message(ctx, config.messages.give_self, command=command_name)
            return

        if amount <= 0:
            await self.send_message(ctx, config.messages.give_invalid, command=command_name)
            return

        try:
            remaining_points = await services.points.transfer_points(
                broadcaster_id=broadcaster_id,
                sender_id=sender_id,
                recipient_id=recipient_id,
                recipient_name=target.name,
                amount=amount
            )
        except Exception:
            LOGGER.exception(
                "[Points] Failed to give %d points from %s to %s in broadcaster %s.",
                amount,
                sender_name,
                target.name,
                broadcaster_id
            )
            return

        if remaining_points is None:
            current_points = await services.points.get_points(broadcaster_id, sender_id)
            await self.send_message(ctx, config.messages.give_insufficient, points=current_points, amount=amount, command=command_name)
            return

        LOGGER.info(
            "[Points] User %s gave %d points to %s in broadcaster %s.",
            sender_name,
            amount,
            target.name,
            broadcaster_id,
            extra={"broadcaster_id": broadcaster_id}
        )

        await self.send_message(ctx, config.messages.give_success, sender=sender_name, username=target.name, amount=amount, points=remaining_points, command=command_name)

    async def gamble(self, ctx: commands.Context, amount: str, command_name: str) -> None:
        self.log_command(ctx, f"!{command_name} gamble")

        context = await self.get_context(ctx, command_name)

        if context is None:
            return

        broadcaster_id, config = context
        services = self.bot.services
        user_id = str(ctx.chatter.id)
        username = ctx.chatter.name

        try:
            current_points = await services.points.get_points(broadcaster_id, user_id)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to load gamble balance for %s in broadcaster %s.",
                username,
                broadcaster_id
            )
            return

        if current_points <= 0:
            await self.send_message(ctx, config.messages.gamble_no_points, username=username, points=current_points, command=command_name)
            return

        all_in = amount.lower() == "all"

        if all_in:
            gamble_amount = current_points
        elif amount.endswith("%"):
            percentage_text = amount[:-1]
            if not (
                1 <= len(percentage_text) <= 3
                and percentage_text.isascii()
                and percentage_text.isdecimal()
                and 1 <= int(percentage_text) <= 100
            ):
                await self.send_message(ctx, "Use a whole-number percentage from 1% to 100%, such as !{command} gamble 20%.", command=command_name)
                return
            percentage = int(percentage_text)
            gamble_amount = current_points * percentage // 100
            all_in = percentage == 100
        else:
            try:
                gamble_amount = int(amount)
            except ValueError:
                await self.send_message(ctx, config.messages.gamble_usage, username=username, points=current_points, command=command_name)
                return

        if gamble_amount <= 0:
            await self.send_message(ctx, config.messages.gamble_invalid, username=username, points=current_points, command=command_name)
            return

        if gamble_amount > current_points:
            await self.send_message(ctx, config.messages.gamble_insufficient, username=username, points=current_points, amount=gamble_amount, command=command_name)
            return

        pets = getattr(services, "pets", None)
        win_chance = await pets.gamble_win_chance(user_id, config.gamble_win_chance) if pets is not None else config.gamble_win_chance
        won = random.random() < win_chance

        try:
            new_balance = await services.points.settle_wager(
                broadcaster_id=broadcaster_id,
                user_id=user_id,
                username=username,
                bet=gamble_amount,
                payout=gamble_amount * 2 if won else 0,
                game="gamble",
                channel_name=str(getattr(ctx.broadcaster, "login", broadcaster_id))
            )
        except Exception:
            LOGGER.exception(
                "[Points] Failed to resolve %d-point gamble for %s in broadcaster %s.",
                gamble_amount,
                username,
                broadcaster_id
            )
            return

        if new_balance is None:
            current_points = await services.points.get_points(broadcaster_id, user_id)
            await self.send_message(ctx, config.messages.gamble_insufficient, username=username, points=current_points, amount=gamble_amount, command=command_name)
            return

        if won:

            if all_in:
                template = config.messages.gamble_all_win
            else:
                template = config.messages.gamble_win
        else:
            if all_in:
                template = config.messages.gamble_all_loss
            else:
                template = config.messages.gamble_loss

        LOGGER.info(
            "[Points] User %s %s a gamble of %d points in broadcaster %s. New balance: %d.",
            username,
            "won" if won else "lost",
            gamble_amount,
            broadcaster_id,
            new_balance
        )

        await self.send_message(
            ctx,
            template,
            username=username,
            points=current_points,
            amount=gamble_amount,
            new_balance=new_balance,
            command=command_name
        )

        if not won and pets is not None:
            refund = await pets.gamble_loss_refund(user_id, gamble_amount)
            if refund:
                await ctx.send(f"{username}'s pet refunded {refund:,} points from that gamble loss.")

    async def show_grouped_gamble_usage(self, ctx: commands.Context) -> None:
        self.log_command(ctx, "!gamble")

        context = await self.get_context(ctx, "gamble")

        if context is None:
            return

        _, config = context
        command_name = config.command_name or "points"
        await self.send_message(
            ctx,
            "Gambling is grouped with this channel's loyalty commands. "
            "Use !{command} gamble <amount>, !{command} gamble 20%, or !{command} gamble all.",
            command=command_name
        )

    async def roulette(self, ctx: commands.Context, color: str | None, amount: str | None, command_name: str) -> None:
        self.log_command(ctx, f"!{command_name} roulette")

        context = await self.get_context(ctx, command_name)

        if context is None:
            return

        broadcaster_id, config = context
        services = self.bot.services
        user_id = str(ctx.chatter.id)
        username = ctx.chatter.name
        if color is None or amount is None:
            await self.send_message(ctx, config.messages.roulette_usage, command=command_name)
            return

        selected_color = color.strip().lower()

        if selected_color not in {"red", "black", "green"}:
            await self.send_message(ctx, config.messages.roulette_color_invalid, command=command_name)
            return

        try:
            bet = int(amount)
        except (TypeError, ValueError):
            await self.send_message(ctx, config.messages.roulette_usage, command=command_name)
            return

        if bet <= 0:
            await self.send_message(ctx, config.messages.roulette_bet_invalid, command=command_name)
            return

        if bet > config.roulette_max_bet:
            await self.send_message(ctx, config.messages.roulette_bet_maximum, maximum=config.roulette_max_bet, command=command_name)
            return

        try:
            current_points = await services.points.get_points(broadcaster_id, user_id)
        except Exception:
            LOGGER.exception("[Points] Failed to load roulette balance for %s in broadcaster %s.", username, broadcaster_id)
            return

        if bet > current_points:
            await self.send_message(ctx, config.messages.roulette_insufficient, points=current_points, bet=bet, command=command_name)
            return

        number = random.randrange(37)

        if number == 0:
            result_color = "green"
        elif number in {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}:
            result_color = "red"
        else:
            result_color = "black"

        won = selected_color == result_color
        multiplier = 5 if result_color == "green" else 2
        payout = bet * multiplier if won else 0
        profit = payout - bet if won else 0

        try:
            new_balance = await services.points.settle_wager(
                broadcaster_id=broadcaster_id,
                user_id=user_id,
                username=username,
                bet=bet,
                payout=payout, color=selected_color
            )
        except Exception:
            LOGGER.exception("[Points] Failed to resolve roulette for %s in broadcaster %s.", username, broadcaster_id)
            return

        if new_balance is None:
            current_points = await services.points.get_points(broadcaster_id, user_id)
            await self.send_message(ctx, config.messages.roulette_insufficient, points=current_points, bet=bet, command=command_name)
            return

        LOGGER.info(
            "[Points] User %s bet %d on %s; roulette landed on %d %s in broadcaster %s. New balance: %d.",
            username,
            bet,
            selected_color,
            number,
            result_color,
            broadcaster_id,
            new_balance,
            extra={"broadcaster_id": broadcaster_id, "category": "POINTS"}
        )

        template = config.messages.roulette_win if won else config.messages.roulette_loss
        await self.send_message(
            ctx,
            template,
            username=username,
            selected=selected_color,
            number=number,
            result=result_color,
            bet=bet,
            payout=payout,
            profit=profit,
            new_balance=new_balance,
            command=command_name
        )

    async def create_duel(self, ctx: commands.Context, opponent: User | None, amount: str | None, command_name: str) -> None:
        self.log_command(ctx, f"!{command_name} duel")

        context = await self.get_context(ctx, command_name)

        if context is None:
            return

        broadcaster_id, config = context
        services = self.bot.services

        if opponent is None or amount is None:
            await self.send_message(ctx, config.messages.duel_usage, command=command_name)
            return

        challenger_id = str(ctx.chatter.id)
        challenger_name = ctx.chatter.name
        opponent_id = str(opponent.id)
        opponent_name = opponent.name
        all_in = amount.lower() == "all"

        if all_in:
            try:
                duel_amount = await services.points.get_points(broadcaster_id, challenger_id)
            except Exception:
                LOGGER.exception(
                    "[Points] Failed to load duel balance for %s.",
                    challenger_name
                )
                return
        else:
            try:
                duel_amount = int(amount)
            except ValueError:
                await self.send_message(ctx, config.messages.duel_amount_invalid, challenger=challenger_name, opponent=opponent_name, command=command_name)
                return

        if challenger_id == opponent_id:
            await self.send_message(ctx, config.messages.duel_self, challenger=challenger_name, opponent=opponent_name, command=command_name)
            return

        if duel_amount <= 0:
            await self.send_message(ctx, config.messages.duel_invalid, challenger=challenger_name, opponent=opponent_name, amount=duel_amount, command=command_name)
            return

        try:
            challenger_points = await services.points.get_points(broadcaster_id, challenger_id)
            opponent_points = await services.points.get_points(broadcaster_id, opponent_id)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to load duel balances for %s and %s.",
                challenger_name,
                opponent_name
            )
            return

        if challenger_points < duel_amount:
            await self.send_message(ctx, config.messages.duel_challenger_insufficient, username=challenger_name, points=challenger_points, amount=duel_amount, command=command_name)
            return

        if opponent_points < duel_amount:
            await self.send_message(ctx, config.messages.duel_opponent_insufficient, username=opponent_name, points=opponent_points, amount=duel_amount, command=command_name)
            return

        services.points.create_duel(
            broadcaster_id=broadcaster_id,
            challenger_id=challenger_id,
            challenger_name=challenger_name,
            opponent_id=opponent_id,
            opponent_name=opponent_name,
            amount=duel_amount,
            expiration_seconds=config.duel_expiration_seconds
        )

        LOGGER.info(
            "[Points] User %s challenged %s to a duel for %d points in broadcaster %s.",
            challenger_name,
            opponent_name,
            duel_amount,
            broadcaster_id
        )

        await self.send_message(
            ctx,
            config.messages.duel_challenge,
            challenger=challenger_name,
            opponent=opponent_name,
            amount=duel_amount,
            expiration=config.duel_expiration_seconds,
            command=command_name
        )

    async def accept_duel(self, ctx: commands.Context, command_name: str) -> None:
        self.log_command(ctx, f"!{command_name} duel accept")

        context = await self.get_context(ctx, command_name)

        if context is None:
            return

        broadcaster_id, config = context
        services = self.bot.services
        opponent_id = str(ctx.chatter.id)
        duel = services.points.get_duel_for_user(broadcaster_id, opponent_id)

        if duel is None:
            await self.send_message(ctx, config.messages.duel_missing, command=command_name)
            return

        try:
            challenger_points = await services.points.get_points(broadcaster_id, duel.challenger_id)
            opponent_points = await services.points.get_points(broadcaster_id, duel.opponent_id)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to validate duel balances in broadcaster %s.",
                broadcaster_id
            )
            return

        if challenger_points < duel.amount or opponent_points < duel.amount:
            services.points.remove_duel_for_user(broadcaster_id, opponent_id)

            LOGGER.info(
                "[Points] Cancelled duel between %s and %s because a balance changed.",
                duel.challenger_name,
                duel.opponent_name
            )

            await self.send_message(
                ctx,
                config.messages.duel_cancelled,
                challenger=duel.challenger_name,
                opponent=duel.opponent_name,
                amount=duel.amount,
                command=command_name
            )
            return

        challenger_wins = random.choice([True, False])

        if challenger_wins:
            winner_id = duel.challenger_id
            winner_name = duel.challenger_name
            loser_id = duel.opponent_id
            loser_name = duel.opponent_name
        else:
            winner_id = duel.opponent_id
            winner_name = duel.opponent_name
            loser_id = duel.challenger_id
            loser_name = duel.challenger_name

        try:
            remaining = await services.points.transfer_points(
                broadcaster_id, loser_id, winner_id, winner_name, duel.amount, duel=True
            )
            if remaining is None:
                services.points.remove_duel_for_user(broadcaster_id, opponent_id)
                await self.send_message(ctx, config.messages.duel_cancelled, challenger=duel.challenger_name,
                                        opponent=duel.opponent_name, amount=duel.amount, command=command_name)
                return
        except Exception:
            LOGGER.exception(
                "[Points] Failed to resolve duel between %s and %s.",
                duel.challenger_name,
                duel.opponent_name
            )
            return

        services.points.remove_duel_for_user(broadcaster_id, opponent_id)

        LOGGER.info(
            "[Points] User %s defeated %s in a duel for %d points in broadcaster %s.",
            winner_name,
            loser_name,
            duel.amount,
            broadcaster_id
        )

        await self.send_message(ctx, config.messages.duel_result, winner=winner_name, loser=loser_name, amount=duel.amount, command=command_name)

    async def decline_duel(self, ctx: commands.Context, command_name: str) -> None:
        self.log_command(ctx, f"!{command_name} duel decline")

        context = await self.get_context(ctx, command_name)

        if context is None:
            return

        broadcaster_id, config = context
        services = self.bot.services
        opponent_id = str(ctx.chatter.id)
        duel = services.points.get_duel_for_user(broadcaster_id, opponent_id)

        if duel is None:
            await self.send_message(ctx, config.messages.duel_missing, command=command_name)
            return

        services.points.remove_duel_for_user(broadcaster_id, opponent_id)

        LOGGER.info(
            "[Points] User %s declined a duel from %s in broadcaster %s.",
            ctx.chatter.name,
            duel.challenger_name,
            broadcaster_id
        )

        await self.send_message(
            ctx,
            config.messages.duel_declined,
            username=ctx.chatter.name,
            challenger=duel.challenger_name,
            opponent=duel.opponent_name,
            amount=duel.amount,
            command=command_name
        )


class PointsCommands(commands.Component):

    def __init__(self, bot):
        self.bot = bot
        self.handler = PointsCommandHandler(bot)

    @commands.command(name="gamble")
    async def gamble_usage(self, ctx: commands.Context, *, attempted_amount: str = None) -> None:
        await self.handler.show_grouped_gamble_usage(ctx)

    @commands.group(name="points", invoke_fallback=True, case_insensitive=True)
    async def points(self, ctx: commands.Context, target: LocalizedUser = None) -> None:
        await self.handler.show_balance(ctx, target, "points")

    @points.command(name="leaderboard")
    async def points_leaderboard(self, ctx: commands.Context) -> None:
        await self.handler.show_leaderboard(ctx, "points")

    @points.command(name="reset")
    async def points_reset(self, ctx: commands.Context) -> None:
        await self.handler.reset_points(ctx, "points")

    @points.command(name="add")
    async def points_add(self, ctx: commands.Context, target: LocalizedUser, amount: int) -> None:
        await self.handler.add_points(ctx, target, amount, "points")

    @points.command(name="give")
    async def points_give(self, ctx: commands.Context, target: LocalizedUser, amount: int) -> None:
        await self.handler.give_points(ctx, target, amount, "points")

    @points.command(name="gamble")
    async def points_gamble(self, ctx: commands.Context, amount: str) -> None:
        await self.handler.gamble(ctx, amount, "points")

    @points.command(name="roulette", aliases=("spin",))
    async def points_roulette(self, ctx: commands.Context, color: str = None, amount: str = None) -> None:
        await self.handler.roulette(ctx, color, amount, "points")

    @points.group(name="duel", invoke_fallback=True, case_insensitive=True)
    async def points_duel(self, ctx: commands.Context, opponent: LocalizedUser = None, amount: str = None) -> None:
        await self.handler.create_duel(ctx, opponent, amount, "points")

    @points_duel.command(name="accept")
    async def points_duel_accept(self, ctx: commands.Context) -> None:
        await self.handler.accept_duel(ctx, "points")

    @points_duel.command(name="decline")
    async def points_duel_decline(self, ctx: commands.Context) -> None:
        await self.handler.decline_duel(ctx, "points")
