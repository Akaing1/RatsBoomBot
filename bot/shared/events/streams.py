import logging

from twitchio.ext import commands

from bot.profiles import FeatureName, get_active_profile
from bot.services.stream.discord import DiscordStreams
from config.settings import settings
from rpg_minigame import raid_conclusion_message

LOGGER = logging.getLogger("RatBoomBot")


class StreamEvents(commands.Component):

    def __init__(self, bot):
        self.bot = bot
        self.discord = getattr(getattr(bot, "services", None), "discord", None) or DiscordStreams()

    @commands.Component.listener("stream_online")
    async def notify_discord(self, payload) -> None:
        # Separate TwitchIO listener so webhook latency cannot delay stream setup.
        services = self.bot.services
        if not self.discord.routes and not settings.DISCORD_WEBHOOK_KEY:
            return
        if services is None or getattr(payload, "type", None) != "live":
            return
        broadcaster = getattr(payload, "broadcaster", None)
        await self.discord.online(
            services.db, str(getattr(broadcaster, "id", "")), str(getattr(payload, "id", "")),
            str(getattr(broadcaster, "name", "") or ""), broadcaster,
        )

    @commands.Component.listener()
    async def event_stream_online(self, payload) -> None:
        services = self.bot.services

        if services is None:
            LOGGER.warning(
                "[Events] Stream online event received before services were initialized."
            )
            return

        broadcaster = getattr(payload, "broadcaster", None)
        broadcaster_id = getattr(broadcaster, "id", None)

        if broadcaster_id is None:
            broadcaster_id = getattr(payload, "broadcaster_id", None)

        stream_id = getattr(payload, "id", None)

        if stream_id is None:
            stream_id = getattr(payload, "stream_id", None)

        if broadcaster_id is None or stream_id is None:
            LOGGER.warning(
                "[Events] Could not start stream logger from payload: %r",
                payload
            )
            return

        broadcaster_id = str(broadcaster_id)
        stream_id = str(stream_id)
        update_live_state = getattr(getattr(services, "broadcasters", None), "update_live_state", None)
        if callable(update_live_state):
            update_live_state(broadcaster_id, True)
        channel_name = getattr(broadcaster, "name", None)

        LOGGER.info(
            "[Events] Stream started for %s (%s).",
            channel_name or "unknown",
            broadcaster_id
        )

        await services.stream_logs.start_session(broadcaster_id=broadcaster_id, stream_id=stream_id, channel_name=channel_name)
        services.live_chat.start_youtube_for_twitch_stream(broadcaster_id)
        await services.passive_points.start_for_stream(broadcaster_id, stream_id)
        profile = get_active_profile(broadcaster_id)
        if profile and profile.stream_start_messages and services.features.is_enabled(broadcaster_id, FeatureName.CHANNEL):
            try:
                await self.post_opening_messages(broadcaster_id, stream_id, profile.stream_start_messages)
            except Exception:
                LOGGER.exception("Could not post opening messages for channel %s", broadcaster_id)
        raids_enabled = profile is not None and services.features.is_enabled(broadcaster_id, FeatureName.RAID_BOSSES)

        if not raids_enabled:
            await services.raid_bosses.cancel_announcements(broadcaster_id)
            return

        active_event = await services.raid_bosses.get_active_event(broadcaster_id)
        event, failed_reward = await services.raid_bosses.register_stream(broadcaster_id, stream_id)

        if active_event is not None and event is None:
            damage_dealt = active_event.max_hp - active_event.current_hp
            await services.raid_bosses.send_announcement(
                broadcaster_id,
                raid_conclusion_message(active_event, damage_dealt, failed_reward, expired=True),
                "purple"
            )

            if raids_enabled:
                await services.raid_bosses.schedule_spawn(broadcaster_id, profile.raid_bosses, stream_id=stream_id)
        elif active_event is not None:
            await services.raid_bosses.start_reminders(broadcaster_id, stream_id)
        elif raids_enabled:
            await services.raid_bosses.schedule_spawn(broadcaster_id, profile.raid_bosses, stream_id=stream_id)

    async def post_opening_messages(self, channel_id, stream_id, messages):
        services = self.bot.services
        # EventSub can redeliver online events, including after a bot restart.
        async with services.db.acquire() as connection:
            claimed = await connection.fetchone(
                "INSERT OR IGNORE INTO stream_start_posts VALUES (?, ?) RETURNING stream_id",
                (channel_id, stream_id),
            )
        if claimed:
            channel = self.bot.create_partialuser(channel_id)
            for message in messages.splitlines():
                await services.chat_identity.send_message(channel, message)

    @commands.Component.listener()
    async def event_stream_offline(self, payload) -> None:
        services = self.bot.services

        if services is None:
            LOGGER.warning(
                "[Events] Stream offline event received before services were initialized."
            )
            return

        broadcaster = getattr(payload, "broadcaster", None)
        broadcaster_id = getattr(broadcaster, "id", None)

        if broadcaster_id is None:
            broadcaster_id = getattr(payload, "broadcaster_id", None)

        if broadcaster_id is None:
            LOGGER.warning(
                "[Events] Could not stop stream logger from payload: %r",
                payload
            )
            return

        broadcaster_id = str(broadcaster_id)
        update_live_state = getattr(getattr(services, "broadcasters", None), "update_live_state", None)
        if callable(update_live_state):
            update_live_state(broadcaster_id, False)
        channel_name = getattr(broadcaster, "name", None)

        LOGGER.info(
            "[Events] Stream ended for %s (%s).",
            channel_name or "unknown",
            broadcaster_id
        )

        await services.raid_bosses.expire_flag_bearer(broadcaster_id)
        await services.raid_bosses.cancel_announcements(broadcaster_id)
        await services.passive_points.stop_for_stream(broadcaster_id)
        await services.live_chat.stop_youtube_for_twitch_stream(broadcaster_id)
        await services.stream_logs.end_session(broadcaster_id)
        if getattr(services, "live_chat", None) is not None:
            await services.live_chat.clear_pinned_message(broadcaster_id)
