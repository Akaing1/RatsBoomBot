import logging

from twitchio.ext import commands

from bot.shared.events.community import award_cheer_points, award_sound_alert_points
from bot.services.stream.automatic_shoutouts import automatic_shoutout
from config.settings import settings
from bot.shared_chat import is_shared_message

LOGGER = logging.getLogger("RatBoomBot")


class ChatEvents(commands.Component):

    def __init__(self, bot):
        self.bot = bot

    @commands.Component.listener()
    async def event_chat_notification(self, payload) -> None:
        if self.bot.services is None:
            return
        try:
            self.bot.services.live_chat.publish_twitch_notification(payload)
        except Exception:
            LOGGER.exception("[Live Chat] Failed to publish Twitch chat notification.")
        if is_shared_message(payload):
            return
        kind = str(getattr(payload, "notice_type", ""))
        chatter = getattr(payload, "chatter", None)
        if kind == "watch_streak" or (kind == "resub" and getattr(getattr(payload, "resub", None), "streak_months", 0)):
            await automatic_shoutout(self.bot, str(payload.broadcaster.id), getattr(chatter, "id", None), getattr(chatter, "name", ""), "streak")

    @commands.Component.listener()
    async def event_message(self, payload) -> None:
        broadcaster_id = str(payload.broadcaster.id)
        broadcaster_name = payload.broadcaster.name
        chatter_id = str(payload.chatter.id)
        chatter_name = payload.chatter.name
        message = payload.text
        services = self.bot.services

        LOGGER.debug(
            "[Chat] [%s] %s: %s",
            broadcaster_name,
            chatter_name,
            message
        )

        if services is None:
            LOGGER.warning(
                "[Chat] Received chat message before services were initialized."
            )
            return

        # Relayed messages belong in the feed, but must not participate in this
        # channel's rewards, activity counters, timers, moderation or shoutouts.
        if is_shared_message(payload):
            try:
                services.live_chat.publish_twitch(payload)
            except Exception:
                LOGGER.exception("[Live Chat] Failed to publish shared message in %s.", broadcaster_id)
            return

        try:
            await services.chatters.observe(broadcaster_id, payload.chatter)
        except Exception:
            LOGGER.exception(
                "[Chatters] Failed to record identity for %s (%s) in %s.",
                chatter_name,
                chatter_id,
                broadcaster_name
            )

        try:
            await award_cheer_points(self.bot, payload)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to award cheer points to %s in broadcaster %s.",
                chatter_name,
                broadcaster_id
            )

        try:
            await award_sound_alert_points(self.bot, payload)
        except Exception:
            LOGGER.exception(
                "[Points] Failed to process Sound Alerts purchase in broadcaster %s.",
                broadcaster_id
            )

        try:
            await services.chatter_stats.track_message(payload)
        except Exception:
            LOGGER.exception("[Chatter Stats] Failed to count a message from %s in %s.", chatter_name, broadcaster_name)

        try:
            moderation_result = await services.moderation.evaluate_message(payload)
        except Exception:
            LOGGER.exception(
                "[Moderation] Failed to evaluate message from %s (%s) in %s.",
                chatter_name,
                chatter_id,
                broadcaster_name
            )
            moderation_result = None

        if moderation_result is not None and moderation_result.should_ban:
            if settings.BOT_DETECTION_MODE == "active":
                banned = await services.moderation.ban_user(payload, moderation_result)
                result_text = "Banned" if banned else "Failed to ban"

                services.stream_logs.write(
                    broadcaster_id,
                    "MODERATION",
                    (
                        f"{result_text} {chatter_name} ({chatter_id}) | "
                        f"Mode: active | "
                        f"Campaign: {moderation_result.campaign_id} | "
                        f"Source: {moderation_result.source} | "
                        f"Reason: {moderation_result.reason}"
                    )
                )

                return

            if settings.BOT_DETECTION_MODE == "shadow":
                LOGGER.warning(
                    "[Moderation] Shadow match: would ban %s (%s) in broadcaster %s for campaign %s. Reason: %s",
                    chatter_name,
                    chatter_id,
                    broadcaster_id,
                    moderation_result.campaign_id,
                    moderation_result.reason
                )

                await services.moderation.record_action(
                    broadcaster_id=broadcaster_id,
                    user_id=chatter_id,
                    username=chatter_name,
                    campaign_id=moderation_result.campaign_id,
                    fingerprint=moderation_result.fingerprint,
                    action=moderation_result.action,
                    reason=moderation_result.reason,
                    source=f"{moderation_result.source}_shadow",
                    message=message,
                    successful=False
                )

                services.stream_logs.write(
                    broadcaster_id,
                    "MODERATION",
                    (
                        f"Would ban {chatter_name} ({chatter_id}) | "
                        f"Mode: shadow | "
                        f"Campaign: {moderation_result.campaign_id} | "
                        f"Source: {moderation_result.source} | "
                        f"Reason: {moderation_result.reason}"
                    )
                )

                return

            LOGGER.info(
                "[Moderation] Learning-mode campaign match for %s (%s) in broadcaster %s. No action taken.",
                chatter_name,
                chatter_id,
                broadcaster_id
            )

            services.stream_logs.write(
                broadcaster_id,
                "MODERATION",
                (
                    f"Observed confirmed campaign match from "
                    f"{chatter_name} ({chatter_id}) | "
                    f"Mode: learning | "
                    f"Campaign: {moderation_result.campaign_id} | "
                    f"Source: {moderation_result.source} | "
                    f"Reason: {moderation_result.reason}"
                )
            )

            return

        try:
            services.live_chat.publish_twitch(payload)
        except Exception:
            LOGGER.exception(
                "[Live Chat] Failed to publish Twitch message from %s in broadcaster %s.",
                chatter_name,
                broadcaster_id
            )

        services.timers.track_message(payload)
        await services.raid_bosses.track_message(payload)

        first_chat_handled = False
        try:
            first_chat_handled = await services.first_chat_shoutouts.handle_message(
                broadcaster_id=broadcaster_id,
                user_id=chatter_id,
                username=chatter_name
            )
        except Exception:
            LOGGER.exception("[First Chat Shoutouts] Failed to process %s in %s.", chatter_name, broadcaster_name)

        if not first_chat_handled:
            source = getattr(payload, "source_broadcaster", None)
            if source is None or str(source.id) == broadcaster_id:
                bits = getattr(getattr(payload, "cheer", None), "bits", 0)
                if bits:
                    await automatic_shoutout(self.bot, broadcaster_id, chatter_id, chatter_name, "bits", int(bits))
                await automatic_shoutout(self.bot, broadcaster_id, chatter_id, chatter_name, "chat")

        try:
            await services.points.track_message(payload)
        except Exception:
            LOGGER.exception(
                "[Chat] Failed to process message rewards for %s in %s.",
                chatter_name,
                broadcaster_name
            )

        custom_commands = getattr(services, 'custom_commands', None)
        if custom_commands is not None:
            try:
                await custom_commands.handle_chat(self.bot, payload)
            except Exception:
                LOGGER.exception("[Custom Commands] Failed to process a chat trigger in %s.", broadcaster_id)
