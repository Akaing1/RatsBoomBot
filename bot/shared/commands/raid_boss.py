import logging
import random
import re
from urllib.parse import quote

from twitchio.ext import commands

from bot.profiles import FeatureName, RaidBossConfig, get_active_profile
from rpg_minigame import raid_conclusion_message
from rpg_minigame.service import (
    BUFF_ITEMS, CONSUMABLE_COLUMNS, ITEM_ALIASES, MAX_BUY_QUANTITY, WEAPON_TYPES, RaidBossService,
)
from bot.shared.commands.helpers import get_context_broadcaster_id, is_feature_enabled
from config.settings import settings

LOGGER = logging.getLogger("RatBoomBot")


def can_manage_raid(ctx: commands.Context) -> bool:
    chatter = ctx.chatter
    broadcaster = getattr(ctx, "broadcaster", None) or getattr(ctx, "channel", None)
    return bool(getattr(chatter, "moderator", False) or str(chatter.id) == str(getattr(broadcaster, "id", "")))


def purchase_names(config: RaidBossConfig) -> dict[str, set[str]]:
    names = {}

    def register(text, key):
        normalized = RaidBossService.normalize_item_key(text)
        if normalized:
            names.setdefault(normalized, set()).add(key)

    for key in (*WEAPON_TYPES, *BUFF_ITEMS):
        register(key, key)
        labels = config.weapon_names if key in WEAPON_TYPES else config.item_names
        register(labels.display(key), key)
    for alias, key in ITEM_ALIASES.items():
        register(alias, key)
    for alias in ("Fool's Card", "The Fool's Card"):
        register(alias, "fools_card")
    return names


def parse_consumables(text: str, names: dict[str, set[str]]) -> dict[str, int]:
    cart = {}
    max_words = max(name.count("_") + 1 for name in names)
    for line in text.split(","):
        words = line.split()
        tokens = [RaidBossService.normalize_item_key(word) for word in words]
        if not tokens or not all(tokens):
            raise ValueError
        start = 0
        while start < len(tokens):
            # Commit to the longest registered name, including ineligible items.
            for end in range(min(len(tokens), start + max_words), start, -1):
                matches = names.get("_".join(tokens[start:end]))
                if matches:
                    break
            else:
                raise ValueError
            if len(matches) != 1:
                raise ValueError
            key = next(iter(matches))
            if key not in CONSUMABLE_COLUMNS:
                raise ValueError
            start = end
            quantity = 1
            if start < len(words) and re.fullmatch(r"[1-9][0-9]?", words[start]):
                quantity = int(words[start])
                start += 1
            cart[key] = cart.get(key, 0) + quantity
            if cart[key] > MAX_BUY_QUANTITY:
                raise ValueError
    return cart


class RaidBossCommands(commands.Component):

    def __init__(self, bot):
        self.bot = bot

    def get_context(self, ctx: commands.Context) -> tuple[str, RaidBossConfig] | None:
        broadcaster_id = get_context_broadcaster_id(ctx)

        if (
            broadcaster_id is None
            or not is_feature_enabled(self.bot, ctx, FeatureName.RAID_BOSSES)
            or not is_feature_enabled(self.bot, ctx, FeatureName.POINTS)
        ):
            return None

        profile = get_active_profile(broadcaster_id)

        if profile is None:
            return None

        return broadcaster_id, profile.raid_bosses

    @commands.group(name="raid", invoke_fallback=True)
    async def raid(self, ctx: commands.Context) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        if getattr(ctx, "subcommand_trigger", None):
            await ctx.reply("Invalid raid command. Use !raid help for available commands.")
            return

        event = await self.bot.services.raid_bosses.get_active_event(context[0])

        if event is None:
            await ctx.send("There is no active boss right now.")
            return

        percent = event.current_hp / event.max_hp * 100
        duration = "Remains active until defeated." if event.boss_tier == "tutorial" else f"{event.stream_limit - event.streams_used + 1} raid stream(s) remain."
        if event.boss_tier == "mimic":
            duration = "Shared across channels until midnight Eastern on New Year’s Day."
        await ctx.send(f"{event.boss_name} [{event.boss_tier.title()} Boss / {event.boss_type.title()}] — {event.current_hp:,}/{event.max_hp:,} HP ({percent:.1f}%). {duration} Use !raid attack once this stream!")

    @raid.command(name="loot")
    async def loot(self, ctx: commands.Context, *, encounter: str | None = None) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        service = self.bot.services.raid_bosses
        if encounter and encounter.strip().lower() == "mimic":
            loot = await service.get_latest_loot(context[0], str(ctx.chatter.id), mimic_only=True)
            if loot is None:
                await ctx.reply("No completed Mistletoe Mimic encounter in this channel.")
                return
        else:
            loot = await service.get_latest_loot(context[0], str(ctx.chatter.id))

        if loot is None:
            await ctx.reply("No completed raid rewards are available yet.")
            return

        total_points = int(loot["total_points"])
        if "global_pet_tickets" in loot:
            message = (
                f"{loot['boss_name']} finale | Global rank #{loot['rank']} | "
                f"{total_points:,} finale points here (milestones separate) | "
                f"{loot['global_pet_tickets']} global pet tickets"
            )
            if loot["guaranteed_mythicals"]:
                message += " | 1 guaranteed global Mythic. Check !raid inventory for your weapons."
            await ctx.reply(message)
            return

        items = tuple(loot["items"])

        if total_points == 0 and not items:
            await ctx.reply(f"You did not earn loot from the latest completed raid against {loot['boss_name']}.")
            return

        details = [f"{total_points:,} points"]

        if int(loot["final_hit_points"]) > 0:
            details.append(f"{int(loot['final_hit_points']):,} final-hit bonus")

        if int(loot["bonus_points"]) > 0:
            details.append(f"{int(loot['bonus_points']):,} bonus loot points")

        if items:
            details.append("items: " + ", ".join(context[1].weapon_names.display(str(item)) for item in items))

        await ctx.reply(f"Your loot from {loot['boss_name']}: {' | '.join(details)}.")

    @raid.command(name="attack")
    async def attack(self, ctx: commands.Context) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        broadcaster_id, config = context
        stream_id = await self.get_stream_id(broadcaster_id, config)

        if stream_id is None:
            await ctx.reply("You can only attack while the stream is live.")
            return

        active_event = await self.bot.services.raid_bosses.get_active_event(broadcaster_id)

        if active_event is None:
            await ctx.reply("There is no active boss.")
            return

        event, failed_reward = await self.bot.services.raid_bosses.register_stream(broadcaster_id, stream_id)

        if event is None:
            await ctx.send(f"The boss's stream limit was reached. Raiders received a reduced {failed_reward:,}-point pool based on contribution.")
            return

        chatter = ctx.chatter
        result = await self.bot.services.raid_bosses.attack(broadcaster_id, stream_id, str(chatter.id), chatter.name, config)

        if result.error:
            await ctx.reply(result.error)
            return

        bonuses = []

        if result.weapon:
            bonuses.append(config.weapon_names.display(result.weapon))

        if result.potion_used:
            bonuses.append(config.item_names.potion)

        if result.buff_used == "berserk":
            bonuses.append(config.item_names.berserk)

        if result.blessing_active:
            bonuses.append(config.item_names.blessing)

        if result.ancient_pact_active:
            bonuses.append(config.item_names.ancient_pact)

        if result.critical_hit:
            bonuses.append("critical hit")

        if result.lucky_dice_used:
            bonuses.append(config.item_names.lucky_dice)

        if result.flag_bearer_bonus_damage:
            bonuses.append(f"{config.item_names.flag_bearer} +{result.flag_bearer_bonus_damage:,} for {result.flag_bearer_username}")

        if result.overdrive_attempted:
            overdrive_result = config.item_names.display(result.overdrive_consumable) if result.overdrive_consumable else "no consumable activated"
            bonuses.append(f"Overdrive: {overdrive_result}")

        if result.weapon_passive:
            passive_details = []

            if result.weapon_passive_damage:
                passive_details.append(f"+{result.weapon_passive_damage:,} damage")

            if result.weapon_passive_points:
                passive_details.append(f"+{result.weapon_passive_points:,} points")

            passive_text = f" ({', '.join(passive_details)})" if passive_details else ""
            bonuses.append(f"{result.weapon_passive}{passive_text}")

        if result.fools_card_points is not None:
            card_result = f"gained {result.fools_card_points:,}" if result.fools_card_points >= 0 else f"lost {abs(result.fools_card_points):,}"
            bonuses.append(f"{config.item_names.fools_card}: {card_result} points")

        if result.broken_weapon:
            bonuses.append(f"broken {config.weapon_names.display(result.broken_weapon)}; base damage only")

        if result.shattered_weapon:
            bonuses.append(f"{config.weapon_names.display(result.shattered_weapon)} shattered (0 durability, use !raid repair {result.shattered_weapon})")

        bonus_text = f" using {' + '.join(bonuses)}" if bonuses else ""

        if result.flag_bearer_activated:
            await self.bot.services.raid_bosses.send_announcement(broadcaster_id, f"@{chatter.name} sacrificed their attack and raised {config.item_names.flag_bearer}! The next {config.flag_bearer_charges} eligible attacks from other players gain +{(config.flag_bearer_multiplier - 1):.0%} damage credited to @{chatter.name}.", "purple")
            return

        if result.defeated and result.boss_tier == "mimic":
            await ctx.send(f"@{chatter.name} landed the final hit! The Mistletoe Mimic is defeated across all channels. Holiday rewards have been delivered!")
            return

        if result.defeated:
            drop_summaries = [f"{username} received {int(item_id.removesuffix('_points')):,} points" if item_id.endswith("_points") else f"{username} found {config.weapon_names.display(item_id)}" for username, item_id in result.drops]
            visible_drops = drop_summaries[:3]
            remaining_drops = len(drop_summaries) - len(visible_drops)
            more_text = f", and {remaining_drops} more—use !raid loot" if remaining_drops else ""
            drop_text = f" Loot: {', '.join(visible_drops)}{more_text}!" if visible_drops else ""
            outcome = "cleared the encounter with" if result.boss_tier == "main" else "defeated"
            message = f"@{chatter.name} dealt the final {result.damage:,} damage{bonus_text} and {outcome} {result.boss_name}! {result.reward:,} contribution points have been awarded by raid rank!{drop_text}"
            await self.bot.services.raid_bosses.send_announcement(broadcaster_id, message, "green")
            return

        await ctx.send(f"@{chatter.name} dealt {result.damage:,} damage to {result.boss_name}{bonus_text}! {result.current_hp:,} HP remains.")

    @raid.command(name="shop")
    async def shop(self, ctx: commands.Context) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        config = context[1]
        profile = get_active_profile(context[0])
        channel_name = profile.channel_name if profile is not None else context[0]
        raid_page_url = f"{settings.PUBLIC_BASE_URL.rstrip('/')}/raid/{quote(channel_name)}"
        await ctx.send(f"Boss Hunt shop — Weapons: {config.weapon_cost:,} points | {config.item_names.potion}: {config.potion_cost:,} points | {config.item_names.blessing}: {config.blessing_cost:,} points | Full item list: {raid_page_url}")

    @raid.command(name="help")
    async def raid_help(self, ctx: commands.Context) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        profile = get_active_profile(context[0])
        channel_name = profile.channel_name if profile is not None else context[0]
        raid_page_url = f"{settings.PUBLIC_BASE_URL.rstrip('/')}/raid/{quote(channel_name)}"
        await ctx.send(f"Boss Hunt guide, shop, crafting recipes, equipment, rewards, and live encounter: {raid_page_url}")

    @raid.command(name="buy")
    async def buy(self, ctx: commands.Context, *, item: str | None = None) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        if not item:
            await ctx.reply("Use !raid shop to see items, then !raid buy <item>. Try !raid buy fool berserk second wind dice 3.")
            return

        chatter = ctx.chatter
        broadcaster_id, config = context
        shop = self.bot.services.raid_bosses
        registry = purchase_names(config)
        matches = registry.get(shop.normalize_item_key(item), set())
        if len(matches) > 1:
            await ctx.reply("Ambiguous item name. Use a unique item name from !raid help.")
            return
        item_id = next(iter(matches), None)
        labels = config.item_names if item_id in BUFF_ITEMS else config.weapon_names
        exact_name = item_id and item.strip().casefold() == labels.display(item_id).casefold()
        has_separator = "," in item or any(not shop.normalize_item_key(word) for word in item.split())
        profile = get_active_profile(broadcaster_id)
        currency = (profile.points.display_name if profile else None) or "loyalty points"
        if not item_id or (has_separator and not exact_name):
            try:
                cart = parse_consumables(item, registry)
            except ValueError:
                await ctx.reply(f"Use personal consumables with quantity 1–{MAX_BUY_QUANTITY} per item, e.g. !raid buy fool, dice 3.")
                return
            stream_id = await self.get_stream_id(broadcaster_id, config)
            result = await shop.buy(broadcaster_id, str(chatter.id), chatter.name, cart, config, stream_id)
            total = sum(getattr(config, f"{key}_cost") * q for key, q in cart.items())
            if result == "insufficient":
                await ctx.reply(f"You cannot afford this order. It costs {total:,} {currency}.")
                return
            if result == "purchased":
                names = [f"{q} × {config.item_names.display(key)}" for key, q in cart.items()]
                if len(", ".join(names)) > 340:
                    names = [f"{q} × {key.replace('_', ' ')}" for key, q in cart.items()]
                await ctx.reply(f"Bought {', '.join(names)} for {total:,} {currency}.")
                return
        else:
            stream_id = await self.get_stream_id(broadcaster_id, config) if shop.is_buff(item_id) else None
            result = await shop.buy(broadcaster_id, str(chatter.id), chatter.name, item_id, config, stream_id)

        if result is None:
            await ctx.reply("That item is not in the Boss Hunt shop. Use !raid shop to see the available items.")
        elif result == "insufficient":
            if item_id in BUFF_ITEMS:
                price = getattr(config, f"{item_id}_cost")
                await ctx.reply(f"You cannot afford this order. It costs {price:,} {currency}.")
            else:
                await ctx.reply(f"You cannot afford this item with your current {currency} balance.")
        elif result == "stream_required":
            await ctx.reply("Raid buffs can only be purchased while the stream is live.")
        elif result.startswith("out_of_stock:"):
            await ctx.reply(f"{config.item_names.blessing} is out of stock for this stream—it was purchased by {result.split(':', 1)[1]}!")
        elif result.startswith("ancient_out_of_stock:"):
            await ctx.reply(f"{config.item_names.ancient_pact} is out of stock for this stream—it was purchased by {result.split(':', 1)[1]}!")
        elif result.startswith("flag_out_of_stock:"):
            await ctx.reply(f"{config.item_names.flag_bearer} is already claimed for this stream by {result.split(':', 1)[1]}!")
        elif result == "flag_attacks_exhausted":
            await ctx.reply(f"You have no attacks left to sacrifice for {config.item_names.flag_bearer} against this boss this stream.")
        elif result == "active_raid_required":
            await ctx.reply(f"{config.item_names.flag_bearer} can only be purchased while a Boss Hunt encounter is active.")
        elif result == "global_buff_limit":
            await ctx.reply("You already control an active global raid buff. Another chatter must claim this one.")
        else:
            if item_id in {"basic_sword", "basic_bow", "apprentice_tome", "overclocked_sword", "overclocked_bow", "overclocked_tome"}:
                purchased_item = config.weapon_names.display(item_id)
                await ctx.reply(f"You purchased {purchased_item}! It was added to your raid inventory. Use !raid equip {item_id.replace('_', ' ')} before attacking.")
            elif item_id == "potion":
                await ctx.reply(f"{config.item_names.potion} acquired! Your next {config.potion_attacks} raid attacks will deal {config.potion_multiplier:g}× damage automatically.")
            elif item_id == "second_wind":
                await ctx.reply(f"{config.item_names.second_wind} acquired! After your normal attack, it grants one additional attack in a stream.")
            elif item_id == "berserk":
                await ctx.reply(f"{config.item_names.berserk} acquired! Your next raid attack this stream deals {config.berserk_multiplier:g}× damage, cannot crit, and overrides {config.item_names.potion}. It costs {config.berserk_durability_cost} weapon durability and has a {config.berserk_shatter_chance:.0%} chance to shatter a standard weapon to 0 durability. You can repair it.")
            elif item_id == "lucky_dice":
                await ctx.reply(f"{config.item_names.lucky_dice} acquired! Your next raid attack rolls base damage from half the normal floor up to double the normal ceiling.")
            elif item_id == "fools_card":
                await ctx.reply(f"{config.item_names.fools_card} acquired! Your next raid attack will gain or lose between {abs(config.fools_card_points_min):,} and {config.fools_card_points_max:,} points.")
            elif item_id == "blessing":
                await self.bot.services.raid_bosses.send_announcement(broadcaster_id, f"@{chatter.name} purchased {config.item_names.blessing}! Everyone's subsequent raid attacks this stream deal +{(config.blessing_multiplier - 1):.0%} damage.", "purple")
            elif item_id == "ancient_pact":
                await self.bot.services.raid_bosses.send_announcement(broadcaster_id, f"@{chatter.name} activated {config.item_names.ancient_pact}! Everyone's base attack ceiling increases by {config.ancient_pact_ceiling_bonus:,} for the rest of this stream.", "purple")
            elif item_id == "flag_bearer":
                await ctx.reply(f"{config.item_names.flag_bearer} acquired! Your next raid attack will be sacrificed to empower the next {config.flag_bearer_charges} eligible attacks from other players. You cannot use {config.item_names.second_wind} to attack this boss again after raising the flag this stream. Unused charges expire when this stream ends.")

    @raid.command(name="craft")
    async def craft(self, ctx: commands.Context, *, item: str | None = None) -> None:
        context = self.get_context(ctx)

        if context is None:
            return
        if not item:
            await ctx.reply("Use !raid craft sword, !raid craft bow, or !raid craft tome. The highest available next tier will be crafted.")
            return

        chatter = ctx.chatter
        result = await self.bot.services.raid_bosses.craft(context[0], str(chatter.id), chatter.name, item, context[1])

        if result == "invalid":
            await ctx.reply("That is not a crafting recipe. Use !raid shop to view recipes.")
        elif result == "materials":
            await ctx.reply("You need two copies of the previous weapon tier to craft that item.")
        elif result == "insufficient":
            await ctx.reply("You do not have enough loyalty points for that crafting fee.")
        else:
            crafted_item_id = result.split(":", 1)[1]
            crafted_item = context[1].weapon_names.display(crafted_item_id)
            await ctx.reply(f"You crafted {crafted_item}! Use !raid equip {crafted_item_id.replace('_', ' ')} to wield it.")

    @raid.command(name="equip")
    async def equip(self, ctx: commands.Context, *, weapon: str | None = None) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        if not weapon:
            await ctx.reply("Use !raid equip sword, !raid equip bow, or !raid equip spellbook.")
            return

        chatter = ctx.chatter
        weapon_id = self.bot.services.raid_bosses.normalize_item(weapon, context[1])
        equipped = await self.bot.services.raid_bosses.equip(context[0], str(chatter.id), chatter.name, weapon_id)

        if not equipped:
            await ctx.reply("You do not own that weapon. Use !raid shop to see the available equipment.")
            return

        equipped_item = context[1].weapon_names.display(weapon_id)
        await ctx.reply(f"You equipped your {equipped_item}.")

    @raid.command(name="sell")
    async def sell(self, ctx: commands.Context, *, weapon: str | None = None) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        if not weapon:
            await ctx.reply("Use !raid sell <weapon or consumable> to sell one item for half its value.")
            return

        chatter = ctx.chatter
        result = await self.bot.services.raid_bosses.sell(context[0], str(chatter.id), chatter.name, weapon, context[1])

        if result == "invalid":
            await ctx.reply("That is not a recognized raid weapon or consumable.")
        elif result == "unsellable":
            await ctx.reply("Stream-wide buffs, Mythical and Blessed Unique weapons cannot be sold.")
        elif result == "not_owned":
            item_id = self.bot.services.raid_bosses.normalize_item(weapon, context[1])
            if item_id in CONSUMABLE_COLUMNS:
                await ctx.reply("You do not have enough unused charges to sell one of that consumable.")
            else:
                await ctx.reply("You do not own that weapon.")
        elif result == "equipped":
            await ctx.reply("That is your last copy and it is equipped. Unequip it before selling.")
        else:
            _, weapon_id, sale_value, balance = result.split(":", 3)
            labels = context[1].item_names if weapon_id in CONSUMABLE_COLUMNS else context[1].weapon_names
            sold_item = labels.display(weapon_id)
            await ctx.reply(f"You sold {sold_item} for {int(sale_value):,} points. New balance: {int(balance):,} points.")

    @raid.command(name="inventory")
    async def inventory(self, ctx: commands.Context) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        chatter = ctx.chatter
        weapons, equipped, durability, consumables = await self.bot.services.raid_bosses.get_inventory(context[0], str(chatter.id))
        weapon_text = ", ".join(f"{context[1].weapon_names.display(weapon)} x{quantity}" for weapon, quantity in weapons) if weapons else "none"
        max_durability = self.bot.services.raid_bosses.weapon_max_durability(equipped, context[1]) if equipped else 0
        durability_text = f"{durability}/{max_durability}" if equipped else "none"
        equipped_text = context[1].weapon_names.display(equipped) if equipped else "none"
        names = context[1].item_names
        await ctx.reply(f"Weapons: {weapon_text}. Equipped: {equipped_text}. Durability: {durability_text}. {names.potion}: {consumables['power']}; {names.second_wind}: {consumables['second_wind']}; {names.berserk}: {consumables['berserk']}; {names.lucky_dice}: {consumables['lucky_dice']}; {names.fools_card}: {consumables['fools_card']}.")

    @raid.command(name="unequip")
    async def unequip(self, ctx: commands.Context) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        unequipped = await self.bot.services.raid_bosses.unequip(context[0], str(ctx.chatter.id))

        if not unequipped:
            await ctx.reply("You do not currently have a raid weapon equipped.")
            return

        await ctx.reply("Your raid weapon has been unequipped. Future attacks will use base damage until you equip another weapon.")

    @raid.command(name="repair")
    async def repair(self, ctx: commands.Context, *, weapon: str | None = None) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        if not weapon:
            await ctx.reply("Use !raid repair sword, !raid repair bow, or !raid repair spellbook.")
            return

        chatter = ctx.chatter
        result = await self.bot.services.raid_bosses.repair(context[0], str(chatter.id), weapon, context[1])

        if result == "invalid":
            await ctx.reply("That is not a repairable raid weapon.")
        elif result == "not_owned":
            await ctx.reply("You do not own that weapon.")
        elif result == "full":
            await ctx.reply("That weapon already has full durability.")
        elif result == "insufficient":
            await ctx.reply("You do not have enough loyalty points for that repair.")
        else:
            weapon_id = self.bot.services.raid_bosses.normalize_item(weapon, context[1])
            repaired_item = context[1].weapon_names.display(weapon_id)
            durability = self.bot.services.raid_bosses.weapon_max_durability(weapon_id, context[1])
            await ctx.reply(f"Your {repaired_item} was repaired to {durability} durability for {result:,} points.")

    @raid.command(name="leaderboard")
    async def leaderboard(self, ctx: commands.Context) -> None:
        context = self.get_context(ctx)

        if context is None:
            return

        entries = await self.bot.services.raid_bosses.get_leaderboard(context[0])

        if not entries:
            await ctx.send("No one has damaged the current boss yet.")
            return

        leaderboard = " | ".join(f"{position}. {username}: {damage:,}" for position, (username, damage) in enumerate(entries, start=1))
        await ctx.send(f"Top raiders: {leaderboard}")

    @raid.command(name="spawn")
    async def spawn_boss(self, ctx: commands.Context, boss_tier: str | None = None, boss_type: str | None = None) -> None:
        context = self.get_context(ctx)

        if context is None or not can_manage_raid(ctx):
            return

        if boss_tier not in {"tutorial", "mini", "main"} or boss_type not in {"melee", "ranged", "magic", "random"}:
            await ctx.reply("Use !raid spawn <tutorial|mini|main> <melee|ranged|magic|random>.")
            return

        if boss_tier == "tutorial" and await self.bot.services.raid_bosses.has_completed_tutorial(context[0]):
            await ctx.reply("This channel has already completed its tutorial raid.")
            return

        if boss_type == "random":
            boss_type = random.choice(("melee", "ranged", "magic"))

        scheduled = await self.bot.services.raid_bosses.schedule_spawn(context[0], context[1], boss_tier, boss_type)

        if not scheduled:
            await ctx.reply("A boss is already active or approaching.")
            return

    @raid.command(name="nextstream")
    async def next_raid_stream(self, ctx: commands.Context) -> None:
        context = self.get_context(ctx)

        if context is None or not context[1].offline_testing_enabled or not can_manage_raid(ctx):
            return

        if await self.get_live_stream_id(context[0]) is not None:
            await ctx.reply("Offline raid-stream simulation is unavailable while the channel is live.")
            return

        event = await self.bot.services.raid_bosses.get_active_event(context[0])

        if event is None:
            await ctx.reply("There is no active boss. Use !raid spawn <tutorial|mini|main> <type|random> first.")
            return

        stream_id = self.get_offline_stream_id(event.id, event.streams_used + 1)
        active_event = event
        event, failed_reward = await self.bot.services.raid_bosses.register_stream(context[0], stream_id)

        if event is None:
            damage_dealt = active_event.max_hp - active_event.current_hp
            await ctx.send(raid_conclusion_message(active_event, damage_dealt, failed_reward, expired=True))
            return

        await ctx.send(f"Offline raid testing advanced to simulated stream {event.streams_used}. Everyone can use !raid attack again.")

    @raid.command(name="end")
    async def end_boss(self, ctx: commands.Context) -> None:
        context = self.get_context(ctx)

        if context is None or not can_manage_raid(ctx):
            return

        event = await self.bot.services.raid_bosses.get_active_event(context[0])

        if event is None:
            await ctx.reply("There is no active boss to end.")
            return

        if event.boss_tier == "mimic":
            await ctx.reply("The shared holiday hunt ends on victory or New Year’s Day.")
            return

        message = await self.bot.services.raid_bosses.end_encounter(context[0], event.id)
        if message is None:
            await ctx.reply("That encounter has already ended.")
            return
        await ctx.send(message)

    async def get_stream_id(self, broadcaster_id: str, config: RaidBossConfig) -> str | None:
        stream_id = await self.get_live_stream_id(broadcaster_id)

        if stream_id is not None or not config.offline_testing_enabled:
            return stream_id

        event = await self.bot.services.raid_bosses.get_active_event(broadcaster_id)

        if event is None:
            return None

        if event.boss_tier == "mimic":
            return None

        return self.get_offline_stream_id(event.id, max(event.streams_used, 1))

    async def get_live_stream_id(self, broadcaster_id: str) -> str | None:
        active_session = self.bot.services.stream_logs.active_sessions.get(str(broadcaster_id))

        if active_session is not None:
            return str(active_session.stream_id)

        try:
            broadcaster = self.bot.services.broadcasters.get_broadcasters().get(str(broadcaster_id))
            stream = await broadcaster.fetch_stream() if broadcaster is not None else None
        except Exception:
            LOGGER.exception("[Raid Bosses] Failed to resolve the active stream for broadcaster %s.", broadcaster_id)
            return None

        stream_id = getattr(stream, "id", None) or getattr(stream, "stream_id", None)
        return str(stream_id) if stream_id is not None else None

    @staticmethod
    def get_offline_stream_id(event_id: int, stream_number: int) -> str:
        return f"offline-test:{event_id}:{stream_number}"
