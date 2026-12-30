from bot.services.channels.youtube_uploads import UploadTrigger
from bot.services.stream.discord import DiscordStreams
from bot.services.channels.custom_commands import CustomCommandService
import asyncio
import logging

from bot.profiles import FeatureName, get_active_profile
from bot.services.channels import BroadcasterService, BroadcasterSettingsService, ChatIdentityService, ChatterIdentityService, ChatterStatsService, FeatureToggleService, LiveChatService, ProfileSettingsService
from bot.services.engagement import ClipService, CounterService, LeagueService, OverwatchService, RedeemService
from loyalty import PassivePointsService, PointsService
from viewer_queue import ViewerQueueService
from pets import PetService
from rpg_minigame import RaidBossService
from bot.services.stream import AdAnnouncementService, FirstChatShoutoutService, ShoutoutService, StreamLogService, TimerService
from bot.services.support import HelpService, ModerationService
from config.settings import settings
from bot.services.channels.achievements import AchievementService
from bot.services.channels.command_slowmode import CommandSlowmodeService
from bot.services.channels.quotes import QuoteService
from bot.services.stream.automatic_shoutouts import AutomaticShoutoutService
from bot.services.engagement.eight_ball import EightBallService

LOGGER = logging.getLogger("RatBoomBot")


class ServiceContainer:

    def __init__(self, bot, db, broadcaster_ids, league_db=None, *, upload_lookup=None, videos_list=None):
        self.bot = bot
        self.db = db
        self.discord = DiscordStreams()
        self._upload_lookup = upload_lookup
        self._videos_list = videos_list
        self.upload_trigger = None
        self._command_cleanup_task = None

        LOGGER.info("[Services] Creating service container.")

        self.broadcasters = BroadcasterService(bot, broadcaster_ids, db=db)
        self.broadcaster_settings = BroadcasterSettingsService(db)
        self.chat_identity = ChatIdentityService(bot, db)
        self.chatters = ChatterIdentityService(bot, db)
        self.achievements = AchievementService(db)
        self.command_slowmode = CommandSlowmodeService(db)
        self.custom_commands = CustomCommandService(db)
        self.quotes = QuoteService(db)
        self.eight_ball = EightBallService(db)
        self.chatter_stats = ChatterStatsService(bot, db, self.broadcasters)
        self.profile_settings = ProfileSettingsService(db)
        self.features = FeatureToggleService(db, self.profile_settings)
        self.live_chat = LiveChatService(db, bot=bot)
        self.stream_logs = StreamLogService(bot, self.broadcasters, settings.STREAM_LOGS_PATH)
        self.help = HelpService(bot)
        self.timers = TimerService(bot, self.broadcasters, self.broadcaster_settings)
        self.pets = PetService(db)
        self.points = PointsService(bot, db, self.chatter_stats, self.pets)
        self.passive_points = PassivePointsService(bot, db, self.points, self.chat_identity, self.features)
        self.raid_bosses = RaidBossService(
            bot, db, self.chatter_stats, self.points,
            pets=self.pets,
            enabled_provider=lambda broadcaster_id: self.features.is_enabled(broadcaster_id, FeatureName.RAID_BOSSES),
            config_provider=lambda broadcaster_id: (
                profile.raid_bosses if (profile := get_active_profile(broadcaster_id)) is not None else None
            ),
        )
        self.counters = CounterService(bot, db)
        self.ads = AdAnnouncementService(bot, self.broadcasters)
        self.viewer_queue = ViewerQueueService(bot, db)
        self.redeems = RedeemService(bot, db, self.points, self.counters)
        self.overwatch = OverwatchService(bot, db)
        self.league = LeagueService(bot, league_db or db)
        self.moderation = ModerationService(bot, db)
        self.shoutouts = ShoutoutService(bot)
        self.automatic_shoutouts = AutomaticShoutoutService(bot, self.shoutouts)
        self.first_chat_shoutouts = FirstChatShoutoutService(bot, db, self.shoutouts, self.stream_logs)
        self.clips = ClipService(bot)

        LOGGER.info("[Services] Service container created.")

    async def setup(self) -> None:
        LOGGER.info("[Services] Beginning service setup.")

        services = (
            ("CommandSlowmodeService", self.command_slowmode),
            ("CustomCommandService", self.custom_commands),
            ("BroadcasterService", self.broadcasters),
            ("BroadcasterSettingsService", self.broadcaster_settings),
            ("ChatIdentityService", self.chat_identity),
            ("ChatterIdentityService", self.chatters),
            ("ChatterStatsService", self.chatter_stats),
            ("ProfileSettingsService", self.profile_settings),
            ("FeatureToggleService", self.features),
            ("LiveChatService", self.live_chat),
            ("PetService", self.pets),
            ("PointsService", self.points),
            ("PassivePointsService", self.passive_points),
            ("RaidBossService", self.raid_bosses),
            ("CounterService", self.counters),
            ("ViewerQueueService", self.viewer_queue),
            ("RedeemService", self.redeems),
            ("OverwatchService", self.overwatch),
            ("LeagueService", self.league),
            ("ModerationService", self.moderation),
            ("FirstChatShoutoutService", self.first_chat_shoutouts),
            ("StreamLogService", self.stream_logs)
        )

        for name, service in services:
            LOGGER.info("[Services] Setting up %s.", name)

            try:
                await service.setup()
            except Exception:
                LOGGER.exception("[Services] Failed to set up %s.", name)
                raise

            LOGGER.info("[Services] %s setup complete.", name)

        for session in self.stream_logs.active_sessions.values():
            profile = get_active_profile(session.broadcaster_id)

            if profile is not None and self.features.is_enabled(session.broadcaster_id, FeatureName.RAID_BOSSES):
                await self.raid_bosses.restore_session(session.broadcaster_id, session.stream_id, profile.raid_bosses)

            if profile is not None and self.features.is_enabled(session.broadcaster_id, FeatureName.POINTS):
                await self.passive_points.start_for_stream(session.broadcaster_id, session.stream_id)

        LOGGER.info("[Services] Service setup completed.")

    async def start(self) -> None:
        LOGGER.info("[Services] Starting background services.")

        services = (
            ("TimerService", self.timers),
            ("AdAnnouncementService", self.ads),
            ("ShoutoutService", self.shoutouts),
            ("LeagueService", self.league),
            ("LiveChatService", self.live_chat)
        )

        for name, service in services:
            LOGGER.info("[Services] Starting %s.", name)

            try:
                await service.start()
            except Exception:
                LOGGER.exception("[Services] Failed to start %s.", name)
                raise

            LOGGER.info("[Services] %s started.", name)

        # Discovery owns the project budget and initializes it in LiveChatService.start.
        # No subscription registry or provider transport is installed by default.
        if (settings.DISCORD_MEDIA_ENABLED and settings.DISCORD_WEBHOOK_KEY
                and callable(self._upload_lookup) and callable(self._videos_list)
                and not self.live_chat._youtube_budget_failed and self.live_chat.discovery_budget is not None):
            if self.upload_trigger is None:
                self.upload_trigger = UploadTrigger(self, self.discord, self.live_chat.discovery_budget,
                                                    self._upload_lookup, self._videos_list)
            await self.upload_trigger.start()

        self.raid_bosses.start_holiday_clock()
        self._start_command_cleanup()
        LOGGER.info("[Services] Background services started.")

    def _start_command_cleanup(self):
        if self._command_cleanup_task is None or self._command_cleanup_task.done():
            self._command_cleanup_task = asyncio.create_task(
                self._cleanup_command_state(), name="command-state-cleanup")

    async def _cleanup_command_state(self):
        while True:
            self.custom_commands.prune_expired()
            self.command_slowmode.prune_expired()
            self.live_chat.prune_automod()
            if getattr(self, "points", None) is not None:
                self.points.prune_expired()
            await asyncio.sleep(60)

    async def _stop_command_cleanup(self):
        task = self._command_cleanup_task
        self._command_cleanup_task = None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def stop(self) -> None:
        LOGGER.info("[Shutdown] Stopping services.")
        if self.upload_trigger is not None:
            await self.upload_trigger.stop()
            self.upload_trigger = None
        await self._stop_command_cleanup()

        services = (
            ("AutomaticShoutoutService", self.automatic_shoutouts),
            ("TimerService", self.timers),
            ("AdAnnouncementService", self.ads),
            ("ShoutoutService", self.shoutouts),
            ("LeagueService", self.league),
            ("LiveChatService", self.live_chat),
            ("RaidBossService", self.raid_bosses),
            ("PassivePointsService", self.passive_points),
            ("StreamLogService", self.stream_logs)
        )

        for name, service in services:
            LOGGER.info("[Shutdown] Stopping %s.", name)

            try:
                await service.stop()
            except Exception:
                LOGGER.exception("[Shutdown] Failed while stopping %s.", name)

        LOGGER.info("[Shutdown] All services stopped.")
