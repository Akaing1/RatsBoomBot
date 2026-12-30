import asyncio
import json
import logging
import re
import secrets
import sqlite3
import time
from collections import OrderedDict, defaultdict, deque
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
import grpc

from bot.profiles import get_active_profile
from bot.shared_chat import is_shared_message, twitch_command_text
from bot.services.channels.chat_notices import notification_details
from bot.services.channels.dashboard_activity import DashboardActivityHistory
from bot.services.channels.stream_together import StreamTogetherService
from bot.services.channels import youtube_live_chat_pb2
from bot.services.channels.youtube_discovery import DiscoveryBudget, Permit
from bot.services.stream.youtube_announcement import LiveBinding, verified_live
from config.settings import settings
from web.shared.youtube_oauth import YOUTUBE_API_URL, YOUTUBE_TOKEN_URL, YouTubeChannel, YouTubeTokenResponse, fetch_youtube_channel

LOGGER = logging.getLogger("RatBoomBot")
CHAT_VIEWS = {"chat", "commands", "both"}
TWITCH_EMOTE_CDN_URL = "https://static-cdn.jtvnw.net/emoticons/v2/{id}/{format}/dark/2.0"
TWITCH_API_URL = "https://api.twitch.tv/helix"
SEVENTV_API_URL = "https://7tv.io/v3"
SEVENTV_EVENT_API_URL = "https://events.7tv.io/v3"
SEVENTV_EMOTE_CDN_URL = "https://cdn.7tv.app/emote/{id}/2x.webp"
SEVENTV_REFRESH_SECONDS = 300
SEVENTV_RECONNECT_SECONDS = 10
SEVENTV_EMOTE_ID = re.compile(r"^[A-Za-z0-9]+$")
TWITCH_EMOTE_CACHE_SECONDS = 300
TWITCH_BADGE_CACHE_SECONDS = 3600
YOUTUBE_CLIENT_ERRORS = {"invalid_client", "unauthorized_client"}
YOUTUBE_CLIENT_ERROR_DETAIL = "YouTube OAuth client configuration needs administrator attention."


@dataclass(frozen=True)
class ChatSegment:
    type: str
    text: str
    url: str | None = None
    provider: str | None = None


@dataclass(frozen=True)
class ChatBadge:
    name: str
    title: str
    url: str | None = None
    url_2x: str | None = None
    url_4x: str | None = None


@dataclass(frozen=True)
class UnifiedChatMessage:
    id: str
    platform: str
    kind: str
    username: str
    display_name: str
    message: str
    timestamp: str
    color: str | None = None
    badges: tuple[ChatBadge | str, ...] = ()
    segments: tuple[ChatSegment, ...] = ()
    accent: str | None = None
    deleted: bool = False
    mentioned: bool = False
    is_bot: bool = False
    is_redeem: bool = False
    reward_id: str = ""
    user_id: str = ""
    notice: str = ""
    notice_type: str = ""
    notice_label: str = ""
    is_shared: bool = False
    source_channel_id: str = ""
    source_channel_login: str = ""
    source_channel_name: str = ""
    source_message_id: str = ""
    bits: int = 0
    gigantified_emote: bool = False
    watch_streak: int = 0

    def as_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["badges"] = list(payload["badges"])
        payload["segments"] = list(payload["segments"])
        return payload


@dataclass(repr=False)
class YouTubeConnection:
    broadcaster_id: str
    channel_id: str
    channel_title: str
    access_token: str
    refresh_token: str
    expires_at: str
    connected_at: str = ""
    subject_key: str = ""
    client_id: str = ""


@dataclass(frozen=True)
class YouTubeChatState:
    configured: bool
    connected: bool
    channel_id: str | None
    channel_title: str | None
    status: str
    detail: str
    reauth_required: bool = False
    discovery_available: bool = False
    independent: bool = False
    generation: str = ""
    identity_verified: bool = False


def normalize_chat_view(view: str | None) -> str:
    return view if view in CHAT_VIEWS else "both"


def message_matches_view(message: UnifiedChatMessage, view: str) -> bool:
    view = normalize_chat_view(view)
    return view == "both" or (view == "chat" and message.kind == "chat") or (view == "commands" and message.kind == "command")


class YouTubeBudgetPause(ValueError):
    def __init__(self, detail, delay=None):
        super().__init__(detail)
        self.delay = delay


class YouTubeReconnectRequired(ValueError):
    """Google authorization must be renewed by the channel owner."""


async def _finish_youtube_change(change):
    """Keep the account lock until the database and cache agree, even on repeated cancellation."""
    task = asyncio.create_task(change)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            # Read the completed child's exception below, after checking cancellation.
            break
    if cancelled:
        # A failed refresh must not turn watcher shutdown into another retry.
        if not task.cancelled():
            task.exception()
        raise asyncio.CancelledError
    return task.result()


class LiveChatService:
    DELETE_TTL_SECONDS = 120
    DELETE_LIMIT = 1000
    # Local fallback when Twitch's resolution event is lost during a disconnect.
    AUTOMOD_RETENTION = timedelta(minutes=10)
    AUTOMOD_PENDING_LIMIT = 250
    AUTOMOD_RESOLVED_LIMIT = 1000

    def __init__(self, db, *, bot=None):
        self.db = db
        self.bot = bot
        self.deleted_ids = defaultdict(OrderedDict)
        self.chat_preferences: dict[str, dict] = {}
        self.shared_chat_rosters: dict[str, tuple[float, list[dict]]] = {}
        self.shared_chat_active: dict[str, bool] = {}
        self.shared_chat_hosts: dict[str, str] = {}
        self.stream_together = StreamTogetherService(bot, db=db)
        self._shared_chat_roster_locks: dict[str, asyncio.Lock] = {}
        self._preferences_lock = asyncio.Lock()
        self.connections: dict[str, YouTubeConnection] = {}
        self.youtube_statuses: dict[str, tuple[str, str]] = {}
        self.youtube_reauth_required: set[str] = set()
        self.discovery_budget: DiscoveryBudget | None = None
        self._youtube_budget_failed = False
        self._youtube_independent: set[str] = set()
        self._youtube_checked_at: dict[str, float] = {}
        self._youtube_manual: dict[str, Permit] = {}
        self._youtube_wakes: dict[str, asyncio.Event] = {}
        self.active_youtube_chat_ids: dict[str, str] = {}
        self._youtube_announcements: dict[str, asyncio.Task] = {}
        self.widget_tokens: dict[str, str] = {}
        self.token_broadcasters: dict[str, str] = {}
        self.messages: dict[str, deque[UnifiedChatMessage]] = defaultdict(lambda: deque(maxlen=250))
        self._pin_locks = defaultdict(asyncio.Lock)
        self.pinned_messages: dict[str, dict[str, object]] = {}
        self.activity_history = DashboardActivityHistory(db)
        self.mod_actions = self.activity_history.mod_actions
        self.automod_messages: dict[str, dict[str, dict[str, object]]] = defaultdict(dict)
        self._resolved_automod: dict[str, OrderedDict[str, datetime]] = defaultdict(OrderedDict)
        self.message_ids: dict[str, set[str]] = defaultdict(set)
        self.message_id_order: dict[str, deque[str]] = defaultdict(deque)
        self.command_response_ids: dict[str, set[str]] = defaultdict(set)
        self.command_response_id_order: dict[str, deque[str]] = defaultdict(deque)
        self.subscribers: dict[str, set[asyncio.Queue]] = defaultdict(set)
        self.youtube_page_tokens: dict[str, tuple[str, str]] = {}
        # Keep replay protection independent of busy Twitch traffic and display history.
        # Bounded per broadcaster; retained across transport/cursor/auth renewals.
        self.youtube_message_ids: dict[str, set[str]] = defaultdict(set)
        self.youtube_message_id_order: dict[str, deque[str]] = defaultdict(deque)
        self.youtube_replay_chat_ids: dict[str, str] = {}
        self._youtube_generations: dict[str, str] = {}
        self.youtube_refresh_locks: dict[str, asyncio.Lock] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.seventv_tasks: dict[str, asyncio.Task] = {}
        self.seventv_global_task: asyncio.Task | None = None
        self.seventv_global_emotes: dict[str, ChatSegment] = {}
        self.seventv_channel_emotes: dict[str, dict[str, ChatSegment]] = {}
        self.seventv_set_ids: dict[str, str] = {}
        self.twitch_emote_cache: dict[str, tuple[float, list[dict[str, str]], bool]] = {}
        self.twitch_emote_owner_images: dict[str, str] = {}
        self.twitch_badge_cache: dict[str, tuple[float, dict[tuple[str, str], ChatBadge]]] = {}
        self.twitch_badge_tasks: dict[str, asyncio.Task] = {}
        self.client: httpx.AsyncClient | None = None
        self.started = False

    async def setup(self) -> None:
        await self.activity_history.setup()
        for broadcaster_id, messages in self.activity_history.commands.items():
            for message in messages:
                self.message_ids[broadcaster_id].add(message['id'])
                self.message_id_order[broadcaster_id].append(message['id'])
        async with self.db.acquire() as connection:
            connection_rows = await connection.fetchall(
                "SELECT broadcaster_id, youtube_channel_id, youtube_channel_title, access_token, refresh_token, expires_at, connected_at, google_subject_key, google_client_id FROM youtube_chat_connections"
            )
            widget_rows = await connection.fetchall("SELECT broadcaster_id, token FROM chat_widget_tokens")
            preference_rows = await connection.fetchall("SELECT broadcaster_id, preferences_json FROM channel_chat_preferences")
            pinned_rows = await connection.fetchall("SELECT broadcaster_id, message_json FROM pinned_chat_messages")

        self.connections = {
            str(row["broadcaster_id"]): YouTubeConnection(
                broadcaster_id=str(row["broadcaster_id"]),
                channel_id=str(row["youtube_channel_id"]),
                channel_title=str(row["youtube_channel_title"]),
                access_token=str(row["access_token"]),
                refresh_token=str(row["refresh_token"]),
                expires_at=str(row["expires_at"]), connected_at=str(row["connected_at"]),
                subject_key=row["google_subject_key"] or "", client_id=row["google_client_id"] or ""
            )
            for row in connection_rows
        }
        self.widget_tokens = {str(row["broadcaster_id"]): str(row["token"]) for row in widget_rows}
        from bot.chat_preferences import normalize_chat_preferences
        self.chat_preferences = {}
        for row in preference_rows:
            try:
                self.chat_preferences[str(row["broadcaster_id"])] = normalize_chat_preferences(json.loads(row["preferences_json"]))
            except (ValueError, TypeError):
                LOGGER.warning("[Live Chat] Ignoring invalid chat preferences for %s.", row["broadcaster_id"])
        self.token_broadcasters = {token: broadcaster_id for broadcaster_id, token in self.widget_tokens.items()}
        self.pinned_messages = {
            str(row["broadcaster_id"]): json.loads(str(row["message_json"]))
            for row in pinned_rows
        }
        LOGGER.info("[Live Chat] Loaded %d YouTube connection(s) and %d OBS widget token(s).", len(self.connections), len(self.widget_tokens))

    async def start(self) -> None:
        if settings.YOUTUBE_CONFIGURED:
            await self._start_youtube_budget()
        self.started = True
        self.client = httpx.AsyncClient(timeout=20)
        self.seventv_global_task = asyncio.create_task(self._refresh_seventv_global_loop(), name="seventv-global-emotes")

        services = getattr(self.bot, "services", None)
        broadcasters = getattr(services, "broadcasters", None)

        if broadcasters is not None:
            for broadcaster_id in broadcasters.get_broadcasters():
                broadcaster_id = str(broadcaster_id)
                self._ensure_seventv_watcher(broadcaster_id)
                self._ensure_twitch_badge_loader(broadcaster_id)

        if not settings.YOUTUBE_CONFIGURED:
            LOGGER.warning("[Live Chat] YouTube OAuth is not configured; Twitch feeds and OBS widgets remain available.")
            return

        for broadcaster_id in self.connections:
            if broadcaster_id not in self._youtube_independent and not self._twitch_stream_is_live(broadcaster_id):
                continue
            self._start_watcher(broadcaster_id)

    async def stop(self) -> None:
        self.started = False
        await self.activity_history.flush()
        tasks = tuple(self.tasks.values()) + tuple(self.seventv_tasks.values()) + tuple(self.twitch_badge_tasks.values())

        tasks += tuple(self._youtube_announcements.values())
        if self.seventv_global_task is not None:
            tasks += (self.seventv_global_task,)

        for task in tasks:
            task.cancel()

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        self.tasks.clear()
        self._youtube_wakes.clear()
        self._youtube_manual.clear()
        self.seventv_tasks.clear()
        self.twitch_badge_tasks.clear()
        self.seventv_global_task = None
        self.active_youtube_chat_ids.clear()
        self.youtube_page_tokens.clear()

        if self.client is not None:
            await self.client.aclose()
            self.client = None

    def publish_twitch(self, payload, *, notice=None) -> UnifiedChatMessage:
        broadcaster_id = str(payload.broadcaster.id)
        self._ensure_seventv_watcher(broadcaster_id)
        chatter = payload.chatter
        message_text = str(payload.text)
        username = str(getattr(chatter, "name", None) or "unknown")
        display_name = str(getattr(chatter, "display_name", None) or username)
        if getattr(payload, "anonymous", False):
            username = display_name = "Anonymous"
        self._ensure_twitch_badge_loader(broadcaster_id)
        source = getattr(payload, "source_broadcaster", None)
        shared = is_shared_message(payload)
        source_id = str(source.id) if source else broadcaster_id
        self._ensure_twitch_badge_loader(source_id)
        badges = self._twitch_message_badges(source_id, payload)

        timestamp = getattr(payload, "timestamp", None)
        timestamp_value = timestamp.isoformat() if hasattr(timestamp, "isoformat") else datetime.now(UTC).isoformat()
        message_id = str(getattr(payload, "id", None) or secrets.token_urlsafe(12))
        color = getattr(payload, "color", None)
        reward_id = getattr(payload, "channel_points_id", None)
        kind = "chat"
        if not notice:
            if self._consume_command_response(broadcaster_id, message_id):
                kind = "command"
            elif source is None:  # TwitchIO ignores sourced messages, including same-channel echoes.
                kind = self._classify(broadcaster_id, twitch_command_text(payload), twitch=True)
        message = UnifiedChatMessage(
            id=f"twitch:{message_id}",
            is_shared=shared,
            source_channel_id=source_id,
            source_channel_login=str(getattr(source or payload.broadcaster, "name", "") or ""),
            source_channel_name=str(getattr(source or payload.broadcaster, "display_name", "") or getattr(source or payload.broadcaster, "name", "") or source_id),
            source_message_id=str(getattr(payload, "source_id", "") or message_id),
            platform="twitch",
            kind=kind,
            username=username,
            display_name=display_name,
            message=message_text,
            timestamp=timestamp_value,
            color=str(getattr(color, "html", color) or "") or None,
            bits=max(0, int(getattr(getattr(payload, 'cheer', None), 'bits', 0) or 0)),
            gigantified_emote=str(getattr(payload, 'type', '')) == 'power_ups_gigantified_emote',
            user_id="" if getattr(payload, "anonymous", False) else str(getattr(chatter, "id", "") or ""),
            **(notice or {}),
            badges=badges,
            segments=self.twitch_message_segments(broadcaster_id, payload, message_text),
            accent=self._twitch_message_accent(payload),
            mentioned=any(
                getattr(fragment, "type", None) == "mention"
                and str(getattr(getattr(fragment, "mention", None), "id", "")) == broadcaster_id
                for fragment in (getattr(payload, "fragments", None) or ())
            ),
            is_bot=self._has_chat_bot_badge(payload, badges) or self._is_chat_bot(getattr(chatter, "id", None)),
            reward_id=str(reward_id or "") if not notice else "",
            is_redeem=bool(reward_id)
            or str(getattr(payload, "type", "")) in {"channel_points_highlighted", "channel_points_sub_only"}
        )
        published = self.publish(broadcaster_id, message)
        if published and not shared and (message.notice_type or message.bits):
            kind = message.notice_type
            bundled_gift = kind == "sub_gift" and getattr(getattr(payload, "sub_gift", None), "community_gift_id", None)
            if kind in {"sub", "resub", "sub_gift", "community_sub_gift"} and not bundled_gift:
                self._save_community_activity(broadcaster_id, {
                    "id": message.id, "kind": kind, "username": username, "user_label": display_name,
                    "occurred_at": timestamp_value, "label": message.notice_label, "detail": message.notice,
                })
            elif message.bits and not notice:
                self._save_community_activity(broadcaster_id, {
                    "id": message.id, "kind": "bits", "username": username, "user_label": display_name,
                    "occurred_at": timestamp_value, "label": f"{message.bits:,} {'Bit' if message.bits == 1 else 'Bits'}",
                })
        return message

    def publish_twitch_notification(self, payload):
        kind = str(getattr(payload, "notice_type", ""))
        data = getattr(payload, kind, None)
        if data is None and kind.startswith("shared_chat_"):
            data = getattr(payload, kind.replace("shared_chat_", "shared_", 1), None)
        details = notification_details(kind, getattr(payload, "system_message", ""), data,
                                       shared=is_shared_message(payload))
        if details is None:
            return None
        return self.publish_twitch(payload, notice=details)

    def publish_redemption(self, *, broadcaster_id, redemption_id, user_id, username,
                           reward_title, user_input=None, redeemed_at=None, cost=None, reward_id=None):
        cost_text = f" · {cost:,} points" if isinstance(cost, int) else ""
        message = UnifiedChatMessage(
            id=f"twitch:redeem:{redemption_id or secrets.token_urlsafe(12)}", platform="twitch", kind="chat",
            user_id=str(user_id), username=str(username), display_name=str(username),
            message=str(user_input or ""), is_redeem=True, reward_id=str(reward_id or ""),
            notice=f"Redeemed {reward_title}{cost_text}", notice_type="redemption", notice_label="Redeem",
            timestamp=redeemed_at.isoformat() if hasattr(redeemed_at, "isoformat") else datetime.now(UTC).isoformat()
        )
        self.publish(str(broadcaster_id), message)
        return message

    @staticmethod
    def _has_chat_bot_badge(payload, badges: tuple[ChatBadge, ...]) -> bool:
        badge_set_ids = {
            str(getattr(badge, "set_id", "") or "").casefold().replace("_", "-")
            for badge in (getattr(payload, "badges", ()) or ())
        }
        badge_set_ids.update(badge.name.casefold().replace("_", "-") for badge in badges)
        if badge_set_ids.intersection({"bot", "chatbot", "chat-bot"}):
            return True

        return any(
            badge.title.casefold().replace("-", " ") in {"bot", "chatbot", "chat bot", "chat bot badge"}
            for badge in badges
        )

    def _is_chat_bot(self, user_id) -> bool:
        if user_id is None or self.bot is None:
            return False
        user_id = str(user_id)
        if user_id == str(getattr(self.bot, "bot_id", "")):
            return True
        chat_identity = getattr(getattr(self.bot, "services", None), "chat_identity", None)
        is_custom_bot = getattr(chat_identity, "is_custom_bot", None)
        return bool(callable(is_custom_bot) and is_custom_bot(user_id))

    @staticmethod
    def _badge_label(set_id: str) -> str:
        labels = {
            "broadcaster": "Broadcaster",
            "moderator": "Mod",
            "vip": "VIP",
            "subscriber": "Subscriber",
            "founder": "Founder",
            "bits": "Bits",
            "staff": "Staff",
            "admin": "Admin",
            "global_mod": "Global Mod",
            "partner": "Partner",
            "turbo": "Turbo",
            "bot": "Chat Bot",
            "chatbot": "Chat Bot",
            "chat-bot": "Chat Bot",
            "artist-badge": "Artist"
        }
        return labels.get(set_id, set_id.replace("-", " ").replace("_", " ").title())

    def _twitch_message_badges(self, broadcaster_id: str, payload) -> tuple[ChatBadge, ...]:
        catalog = self.twitch_badge_cache.get(broadcaster_id, (0.0, {}))[1]
        badges = []

        for badge in (getattr(payload, "source_badges", ()) if is_shared_message(payload) else getattr(payload, "badges", ())) or ():
            set_id = str(getattr(badge, "set_id", "") or "")
            version = str(getattr(badge, "id", "") or "")

            if not set_id:
                continue

            badges.append(catalog.get(
                (set_id, version),
                ChatBadge(set_id, self._badge_label(set_id))
            ))

        if badges or is_shared_message(payload):
            return tuple(badges)

        chatter = payload.chatter

        for role, set_id in (
            ("broadcaster", "broadcaster"),
            ("moderator", "moderator"),
            ("vip", "vip"),
            ("subscriber", "subscriber")
        ):
            if self._chatter_has_role(chatter, role):
                badges.append(ChatBadge(set_id, self._badge_label(set_id)))

        return tuple(badges)

    @staticmethod
    def _chatter_has_role(chatter, role: str) -> bool:
        return bool(getattr(chatter, f"is_{role}", False) or getattr(chatter, role, False))

    @staticmethod
    def _twitch_message_accent(payload) -> str | None:
        chatter = payload.chatter
        if is_shared_message(payload):
            badges = {str(getattr(badge, "set_id", "")) for badge in (getattr(payload, "source_badges", ()) or ())}
            for badge, accent in (("broadcaster", "broadcaster"), ("staff", "staff"), ("moderator", "moderator"), ("vip", "vip"), ("artist-badge", "artist"), ("subscriber", "subscriber"), ("founder", "subscriber")):
                if badge in badges:
                    return accent
            return None
        message_type = str(getattr(payload, "type", "") or "")
        badge_names = {
            str(getattr(badge, "set_id", "") or "")
            for badge in (getattr(payload, "badges", ()) or ())
        }

        if message_type == "user_intro" or bool(getattr(payload, "first_message", False)):
            return "first-time"
        if LiveChatService._chatter_has_role(chatter, "broadcaster"):
            return "broadcaster"
        if badge_names.intersection({"staff", "admin", "global_mod"}):
            return "staff"
        if LiveChatService._chatter_has_role(chatter, "moderator"):
            return "moderator"
        if LiveChatService._chatter_has_role(chatter, "vip"):
            return "vip"
        if "artist-badge" in badge_names:
            return "artist"
        if LiveChatService._chatter_has_role(chatter, "subscriber") or "founder" in badge_names:
            return "subscriber"
        return None

    def twitch_message_segments(self, broadcaster_id: str, payload, message_text: str) -> tuple[ChatSegment, ...]:
        fragments = getattr(payload, "fragments", None)

        if not fragments:
            if not message_text:
                return ()
            return self._apply_seventv_emotes(broadcaster_id, (ChatSegment("text", message_text),))

        segments: list[ChatSegment] = []

        for fragment in fragments:
            text = str(getattr(fragment, "text", ""))
            if getattr(fragment, 'type', None) == 'cheermote':
                segments.append(ChatSegment('cheermote', text, provider='twitch'))
                continue
            emote = getattr(fragment, "emote", None)
            gif = getattr(fragment, "gif", None)
            if getattr(fragment, "type", None) == "gif":
                url = str(getattr(gif, "asset", gif) or "")
                if url.startswith("https://"):
                    # Twitch requires the original GIF URL, including its query string.
                    segments.append(ChatSegment("gif", text or "GIF", url, "twitch"))
                    continue
                segments.append(ChatSegment('text', text or 'GIF'))
                continue

            if getattr(fragment, "type", None) == "emote" and emote is not None:
                emote_id = str(getattr(emote, "id", ""))
                formats = tuple(getattr(emote, "format", ()) or ())

                if emote_id:
                    image_format = "animated" if "animated" in formats else "static"
                    segments.append(ChatSegment(
                        "emote",
                        text,
                        TWITCH_EMOTE_CDN_URL.format(id=quote(emote_id, safe=""), format=image_format),
                        "twitch"
                    ))
                    continue

            if text:
                segments.append(ChatSegment("text", text))

        return self._apply_seventv_emotes(broadcaster_id, tuple(segments))

    def _apply_seventv_emotes(self, broadcaster_id: str, segments: tuple[ChatSegment, ...]) -> tuple[ChatSegment, ...]:
        if not segments:
            return segments
        emotes = dict(self.seventv_global_emotes)
        emotes.update(self.seventv_channel_emotes.get(str(broadcaster_id), {}))
        return self.apply_emote_catalog(segments, emotes)

    @staticmethod
    def apply_emote_catalog(segments: tuple[ChatSegment, ...], emotes: dict[str, ChatSegment]) -> tuple[ChatSegment, ...]:
        if not emotes:
            return segments

        rendered: list[ChatSegment] = []

        for segment in segments:
            if segment.type != "text":
                rendered.append(segment)
                continue

            for token in re.split(r"(\s+)", segment.text):
                if not token:
                    continue

                rendered.append(emotes.get(token) or ChatSegment("text", token))

        return tuple(rendered)

    def _ensure_seventv_watcher(self, broadcaster_id: str) -> None:
        broadcaster_id = str(broadcaster_id)

        if not self.started or self.client is None or broadcaster_id in self.seventv_tasks:
            return

        task = asyncio.create_task(self._watch_seventv_channel(broadcaster_id), name=f"seventv-emotes-{broadcaster_id}")
        self.seventv_tasks[broadcaster_id] = task

    async def _refresh_seventv_global_loop(self) -> None:
        while self.started:
            try:
                await self._refresh_seventv_global()
            except asyncio.CancelledError:
                raise
            except httpx.TransportError as error:
                LOGGER.warning("[Live Chat] 7TV global emote refresh failed (%s); retrying in %ss.",
                               type(error).__name__, SEVENTV_REFRESH_SECONDS)
            except Exception:
                LOGGER.warning("[Live Chat] Unable to refresh 7TV global emotes.", exc_info=True)

            await asyncio.sleep(SEVENTV_REFRESH_SECONDS)

    async def _refresh_seventv_global(self) -> None:
        if self.client is None:
            return

        response = await self.client.get(f"{SEVENTV_API_URL}/emote-sets/global")
        response.raise_for_status()
        self.seventv_global_emotes = self._parse_seventv_emotes(response.json())

    async def _refresh_seventv_channel(self, broadcaster_id: str) -> str | None:
        if self.client is None:
            return None

        response = await self.client.get(f"{SEVENTV_API_URL}/users/twitch/{quote(str(broadcaster_id), safe='')}")

        if response.status_code == 404:
            self.seventv_channel_emotes[str(broadcaster_id)] = {}
            self.seventv_set_ids.pop(str(broadcaster_id), None)
            return None

        response.raise_for_status()
        emote_set = response.json().get("emote_set") or {}
        set_id = str(emote_set.get("id") or "")
        self.seventv_channel_emotes[str(broadcaster_id)] = self._parse_seventv_emotes(emote_set)

        if set_id:
            self.seventv_set_ids[str(broadcaster_id)] = set_id
            return set_id

        self.seventv_set_ids.pop(str(broadcaster_id), None)
        return None

    async def _refresh_seventv_set(self, broadcaster_id: str, set_id: str) -> None:
        if self.client is None:
            return

        response = await self.client.get(f"{SEVENTV_API_URL}/emote-sets/{quote(set_id, safe='')}")
        response.raise_for_status()
        self.seventv_channel_emotes[str(broadcaster_id)] = self._parse_seventv_emotes(response.json())

    @staticmethod
    def _parse_seventv_emotes(emote_set: dict) -> dict[str, ChatSegment]:
        result: dict[str, ChatSegment] = {}

        for entry in emote_set.get("emotes", ()):
            data = entry.get("data") or entry.get("emote") or entry
            name = str(entry.get("name") or entry.get("alias") or data.get("name") or "")
            emote_id = str(data.get("id") or entry.get("id") or "")

            if not name or not SEVENTV_EMOTE_ID.fullmatch(emote_id):
                continue

            result[name] = ChatSegment(
                "emote",
                name,
                SEVENTV_EMOTE_CDN_URL.format(id=emote_id),
                "7tv"
            )

        return result

    @staticmethod
    def _parse_twitch_emotes(payload: dict, scope: str) -> list[dict[str, str]]:
        emotes = []

        for entry in payload.get("data", ()):
            name = str(entry.get("name") or "")
            emote_id = str(entry.get("id") or "")

            if not name or not emote_id:
                continue

            formats = entry.get("format") or ()
            image_format = "animated" if "animated" in formats else "static"
            emotes.append({
                "id": emote_id,
                "name": name,
                "url": TWITCH_EMOTE_CDN_URL.format(id=quote(emote_id, safe=""), format=image_format),
                "provider": "twitch",
                "scope": scope,
                "owner_id": str(entry.get("owner_id") or "")
            })

        return emotes

    async def shared_chat_participants(self, broadcaster_id: str, *, refresh: bool = False):
        """Cache Twitch's session roster across dashboard and dock connections."""
        async with self._shared_chat_roster_locks.setdefault(broadcaster_id, asyncio.Lock()):
            now = time.monotonic()
            cached_at, previous = self.shared_chat_rosters.get(broadcaster_id, (0, []))
            if not refresh and now - cached_at < 30:
                return previous
            token = (getattr(self.bot, "tokens", {}).get(broadcaster_id) or {}).get("token")
            if not token or self.client is None:
                return previous
            try:
                async with asyncio.timeout(3):
                    payload = await self._fetch_twitch_emote_page(
                        str(token), "/shared_chat/session", {"broadcaster_id": broadcaster_id})
                    sessions = payload.get("data", [])
                    self.shared_chat_active[broadcaster_id] = bool(sessions)
                    host = str(sessions[0].get("host_broadcaster_id") or "") if sessions else ""
                    if re.fullmatch(r"[0-9]{1,25}", host):
                        self.shared_chat_hosts[broadcaster_id] = host
                    else:
                        self.shared_chat_hosts.pop(broadcaster_id, None)
                    ids = {str(entry["broadcaster_id"]) for entry in sessions[0].get("participants", [])} if sessions else set()
                    ids.discard(broadcaster_id)
                    names = {entry["id"]: entry["name"] for entry in previous}
                    missing = ids - names.keys()
                    if missing:
                        names.update(await self._fetch_twitch_owner_names(str(token), missing))
                    roster = [{"id": key, "name": names.get(key, key)} for key in sorted(ids)]
                    await self.stream_together.remember_participants(broadcaster_id, ids)
            except (httpx.HTTPError, TimeoutError, RuntimeError):
                # A transient failure must not remove the user's channel toggles.
                roster = previous
            self.shared_chat_rosters[broadcaster_id] = (time.monotonic(), roster)
            return roster

    async def _fetch_twitch_emote_page(self, access_token: str, path: str, params: dict[str, object]) -> dict:
        if self.client is None:
            raise RuntimeError("Live chat HTTP client is unavailable.")

        response = await self.client.get(
            f"{TWITCH_API_URL}{path}",
            params=params,
            headers={"Authorization": f"Bearer {access_token}", "Client-Id": settings.CLIENT_ID}
        )
        response.raise_for_status()
        return response.json()

    @classmethod
    def _parse_twitch_badges(cls, payload: dict) -> dict[tuple[str, str], ChatBadge]:
        badges = {}

        for badge_set in payload.get("data", ()):
            set_id = str(badge_set.get("set_id") or "")

            if not set_id:
                continue

            for version in badge_set.get("versions", ()):
                version_id = str(version.get("id") or "")

                if not version_id:
                    continue

                badges[(set_id, version_id)] = ChatBadge(
                    name=set_id,
                    title=str(version.get("title") or cls._badge_label(set_id)),
                    url=str(version.get("image_url_1x") or "") or None,
                    url_2x=str(version.get("image_url_2x") or "") or None,
                    url_4x=str(version.get("image_url_4x") or "") or None
                )

        return badges

    async def _load_twitch_badges(self, broadcaster_id: str) -> None:
        try:
            token = (getattr(self.bot, "tokens", {}).get(broadcaster_id) or {}).get("token")

            if not token or self.client is None:
                return

            global_payload, channel_payload = await asyncio.gather(
                self._fetch_twitch_emote_page(str(token), "/chat/badges/global", {}),
                self._fetch_twitch_emote_page(str(token), "/chat/badges", {"broadcaster_id": broadcaster_id})
            )
            catalog = self._parse_twitch_badges(global_payload)
            catalog.update(self._parse_twitch_badges(channel_payload))
            self.twitch_badge_cache[broadcaster_id] = (time.monotonic(), catalog)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.warning("[Live Chat] Unable to load Twitch badges for %s.", broadcaster_id, exc_info=True)
        finally:
            current = self.twitch_badge_tasks.get(broadcaster_id)

            if current is asyncio.current_task():
                self.twitch_badge_tasks.pop(broadcaster_id, None)

    def _ensure_twitch_badge_loader(self, broadcaster_id: str) -> None:
        if not self.started or self.client is None:
            return
        if not (getattr(self.bot, "tokens", {}).get(broadcaster_id) or {}).get("token"):
            return

        cached = self.twitch_badge_cache.get(broadcaster_id)

        if cached is not None and time.monotonic() - cached[0] < TWITCH_BADGE_CACHE_SECONDS:
            return
        if broadcaster_id in self.twitch_badge_tasks:
            return

        self.twitch_badge_tasks[broadcaster_id] = asyncio.create_task(
            self._load_twitch_badges(broadcaster_id),
            name=f"twitch-badges-{broadcaster_id}"
        )

    async def _fetch_twitch_user_emotes(self, broadcaster_id: str, access_token: str) -> list[dict[str, str]]:
        emotes = []
        params = {"user_id": broadcaster_id, "broadcaster_id": broadcaster_id}

        while True:
            payload = await self._fetch_twitch_emote_page(access_token, "/chat/emotes/user", dict(params))
            emotes.extend(self._parse_twitch_emotes(payload, "available"))
            cursor = str((payload.get("pagination") or {}).get("cursor") or "")

            if not cursor:
                break

            params["after"] = cursor

        owner_names = await self._fetch_twitch_owner_names(access_token, {
            emote["owner_id"] for emote in emotes if emote["owner_id"] not in {"", "0"}
        })

        for emote in emotes:
            owner_id = emote["owner_id"]
            if owner_id in {"", "0"}:
                emote["group"] = "Twitch Global"
                emote["group_key"] = "twitch:global"
            else:
                emote["group"] = owner_names.get(owner_id, "Unavailable Twitch channel")
                emote["group_key"] = f"twitch:{owner_id}"
                emote["group_image"] = self.twitch_emote_owner_images.get(owner_id, "")

        return emotes

    async def _fetch_twitch_owner_names(self, access_token: str, owner_ids: set[str]) -> dict[str, str]:
        names = {}
        ordered_ids = sorted(owner_id for owner_id in owner_ids if owner_id.isdigit())

        for offset in range(0, len(ordered_ids), 100):
            users = await self._fetch_twitch_owner_batch(access_token, ordered_ids[offset:offset + 100])

            names.update({
                str(user.get("id")): str(user.get("display_name") or user.get("login") or user.get("id"))
                for user in users if user.get("id")
            })
            self.twitch_emote_owner_images.update({
                str(user["id"]): str(user.get("profile_image_url") or "")
                for user in users if user.get("id")
            })

        return names

    async def _fetch_twitch_owner_batch(self, access_token: str, owner_ids: list[str]) -> list[dict]:
        if not owner_ids:
            return []

        try:
            payload = await self._fetch_twitch_emote_page(access_token, "/users", {"id": owner_ids})
            return list(payload.get("data", ()))
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 400 and len(owner_ids) > 1:
                midpoint = len(owner_ids) // 2
                left, right = await asyncio.gather(
                    self._fetch_twitch_owner_batch(access_token, owner_ids[:midpoint]),
                    self._fetch_twitch_owner_batch(access_token, owner_ids[midpoint:])
                )
                return left + right

            if error.response.status_code == 400:
                LOGGER.info("[Live Chat] Twitch emote owner %s is no longer resolvable.", owner_ids[0])
                return []

            LOGGER.warning("[Live Chat] Unable to resolve Twitch emote owner names.", exc_info=True)
            return []
        except Exception:
            LOGGER.warning("[Live Chat] Unable to resolve Twitch emote owner names.", exc_info=True)
            return []

    async def _fetch_basic_twitch_emotes(self, broadcaster_id: str, access_token: str) -> list[dict[str, str]]:
        global_payload, channel_payload = await asyncio.gather(
            self._fetch_twitch_emote_page(access_token, "/chat/emotes/global", {}),
            self._fetch_twitch_emote_page(access_token, "/chat/emotes", {"broadcaster_id": broadcaster_id})
        )
        channel_emotes = self._parse_twitch_emotes(channel_payload, "channel")
        global_emotes = self._parse_twitch_emotes(global_payload, "global")
        owner_names = await self._fetch_twitch_owner_names(access_token, {broadcaster_id})
        channel_name = owner_names.get(broadcaster_id, "This channel")

        for emote in channel_emotes:
            emote["owner_id"] = broadcaster_id
            emote["group"] = channel_name
            emote["group_key"] = f"twitch:{broadcaster_id}"
            emote["group_image"] = self.twitch_emote_owner_images.get(broadcaster_id, "")

        for emote in global_emotes:
            emote["group"] = "Twitch Global"
            emote["group_key"] = "twitch:global"

        return channel_emotes + global_emotes

    async def get_emote_catalog(self, broadcaster_id: str) -> dict[str, object]:
        broadcaster_id = str(broadcaster_id)
        now = time.monotonic()
        cached = self.twitch_emote_cache.get(broadcaster_id)

        if cached is None or now - cached[0] >= TWITCH_EMOTE_CACHE_SECONDS:
            twitch_emotes: list[dict[str, str]] = []
            complete_twitch_catalog = False
            token = (getattr(self.bot, "tokens", {}).get(broadcaster_id) or {}).get("token")

            if token and self.client is not None:
                try:
                    twitch_emotes = await self._fetch_twitch_user_emotes(broadcaster_id, str(token))
                    complete_twitch_catalog = True
                except httpx.HTTPStatusError as error:
                    if error.response.status_code not in {401, 403}:
                        LOGGER.warning("[Live Chat] Unable to load Twitch user emotes for %s.", broadcaster_id, exc_info=True)

                    try:
                        twitch_emotes = await self._fetch_basic_twitch_emotes(broadcaster_id, str(token))
                    except Exception:
                        LOGGER.warning("[Live Chat] Unable to load fallback Twitch emotes for %s.", broadcaster_id, exc_info=True)
                except Exception:
                    LOGGER.warning("[Live Chat] Unable to load Twitch emotes for %s.", broadcaster_id, exc_info=True)

            cached = (now, twitch_emotes, complete_twitch_catalog)
            self.twitch_emote_cache[broadcaster_id] = cached

        _, twitch_emotes, complete_twitch_catalog = cached
        seventv_channel = self.seventv_channel_emotes.get(broadcaster_id, {})
        emotes = list(twitch_emotes)
        emotes.extend({
            "name": name, "url": item.url or "", "provider": "7tv", "scope": "channel",
            "group": "7TV", "group_key": "7tv"
        } for name, item in seventv_channel.items())
        emotes.extend({
            "name": name, "url": item.url or "", "provider": "7tv", "scope": "global",
            "group": "7TV", "group_key": "7tv"
        } for name, item in self.seventv_global_emotes.items())

        for item in twitch_emotes:
            if "group" not in item:
                item["group"] = "Twitch Global" if item["scope"] == "global" else "Twitch"
                item["group_key"] = "twitch:global" if item["scope"] == "global" else "twitch:unknown"

        unique = {(item["provider"], item["url"], item["name"]): item for item in emotes if item["url"]}
        sorted_emotes = sorted(unique.values(), key=lambda item: (
            item["provider"] == "7tv", item.get("group", "").casefold(), item["name"].casefold(), item["name"]
        ))

        return {
            "emotes": sorted_emotes,
            "personal_group_key": f"twitch:{broadcaster_id}",
            "complete_twitch_catalog": complete_twitch_catalog,
            "twitch_reconnect_required": not complete_twitch_catalog
        }

    async def _watch_seventv_channel(self, broadcaster_id: str) -> None:
        retry_delay = SEVENTV_RECONNECT_SECONDS
        try:
            while self.started:
                try:
                    set_id = await self._refresh_seventv_channel(broadcaster_id)

                    if set_id is None:
                        retry_delay = SEVENTV_RECONNECT_SECONDS
                        await asyncio.sleep(SEVENTV_REFRESH_SECONDS)
                        continue

                    await self._watch_seventv_set(broadcaster_id, set_id)
                    retry_delay = SEVENTV_RECONNECT_SECONDS
                except asyncio.CancelledError:
                    raise
                except httpx.TransportError as error:
                    LOGGER.warning(
                        "[Live Chat] 7TV connection failed for broadcaster %s (%s); retrying in %ss.",
                        broadcaster_id, type(error).__name__, retry_delay
                    )
                    await asyncio.sleep(retry_delay)
                    retry_delay = min(300, retry_delay * 2)
                except Exception:
                    LOGGER.warning(
                        "[Live Chat] 7TV emote updates failed for broadcaster %s; retrying.",
                        broadcaster_id,
                        exc_info=True
                    )
                    await asyncio.sleep(SEVENTV_RECONNECT_SECONDS)
        finally:
            current = self.seventv_tasks.get(broadcaster_id)

            if current is asyncio.current_task():
                self.seventv_tasks.pop(broadcaster_id, None)

    async def _watch_seventv_set(self, broadcaster_id: str, set_id: str) -> None:
        stream_task = asyncio.create_task(self._stream_seventv_updates(broadcaster_id, set_id))

        try:
            while self.started:
                done, _ = await asyncio.wait((stream_task,), timeout=SEVENTV_REFRESH_SECONDS)

                if stream_task in done:
                    await stream_task
                    return

                current_set_id = await self._refresh_seventv_channel(broadcaster_id)

                if current_set_id != set_id:
                    return
        finally:
            if not stream_task.done():
                stream_task.cancel()
                await asyncio.gather(stream_task, return_exceptions=True)

    async def _stream_seventv_updates(self, broadcaster_id: str, set_id: str) -> None:
        if self.client is None:
            return

        subscription = quote(f"emote_set.update<object_id={set_id}>", safe="")
        event_url = f"{SEVENTV_EVENT_API_URL}@{subscription}"
        event_type = ""
        data_lines: list[str] = []
        timeout = httpx.Timeout(20, read=None)

        async with self.client.stream("GET", event_url, headers={"Accept": "text/event-stream"}, timeout=timeout) as response:
            response.raise_for_status()

            async for line in response.aiter_lines():
                if not self.started:
                    return

                if line.startswith("event:"):
                    event_type = line.removeprefix("event:").strip().casefold()
                elif line.startswith("data:"):
                    data_lines.append(line.removeprefix("data:").lstrip())
                elif not line:
                    should_refresh = event_type == "dispatch"

                    if data_lines and not should_refresh:
                        try:
                            event_data = json.loads("\n".join(data_lines))
                            should_refresh = event_data.get("type") == "emote_set.update"
                        except (AttributeError, json.JSONDecodeError):
                            pass

                    if should_refresh:
                        await self._refresh_seventv_set(broadcaster_id, set_id)

                    event_type = ""
                    data_lines.clear()

    def tag_command_response(self, broadcaster_id: str, message_id: str) -> None:
        broadcaster_id = str(broadcaster_id)
        message_id = str(message_id)

        if not message_id or message_id in self.command_response_ids[broadcaster_id]:
            return

        self.command_response_ids[broadcaster_id].add(message_id)
        self.command_response_id_order[broadcaster_id].append(message_id)

        while len(self.command_response_id_order[broadcaster_id]) > 1000:
            expired_id = self.command_response_id_order[broadcaster_id].popleft()
            self.command_response_ids[broadcaster_id].discard(expired_id)

    def _consume_command_response(self, broadcaster_id: str, message_id: str) -> bool:
        broadcaster_id = str(broadcaster_id)
        message_id = str(message_id)

        if message_id not in self.command_response_ids.get(broadcaster_id, set()):
            return False

        self.command_response_ids[broadcaster_id].discard(message_id)
        return True

    def _recent_deletions(self, channel):
        ids = self.deleted_ids[channel]
        cutoff = time.monotonic() - self.DELETE_TTL_SECONDS
        while ids and next(iter(ids.values())) <= cutoff:
            ids.popitem(last=False)
        return ids

    def publish(self, broadcaster_id: str, message: UnifiedChatMessage) -> bool:
        broadcaster_id = str(broadcaster_id)

        if message.id in self._recent_deletions(broadcaster_id):
            return False
        if message.platform == "youtube" and message.id in self.youtube_message_ids[broadcaster_id]:
            return False
        if message.id in self.message_ids[broadcaster_id]:
            return False

        if message.platform == "youtube":
            self.youtube_message_ids[broadcaster_id].add(message.id)
            self.youtube_message_id_order[broadcaster_id].append(message.id)
            while len(self.youtube_message_id_order[broadcaster_id]) > 5000:
                expired_id = self.youtube_message_id_order[broadcaster_id].popleft()
                self.youtube_message_ids[broadcaster_id].discard(expired_id)

        self.message_ids[broadcaster_id].add(message.id)
        self.message_id_order[broadcaster_id].append(message.id)

        while len(self.message_id_order[broadcaster_id]) > 1000:
            expired_id = self.message_id_order[broadcaster_id].popleft()
            self.message_ids[broadcaster_id].discard(expired_id)

        self.messages[broadcaster_id].append(message)
        if message.kind == "command" and not message.deleted:
            self.activity_history.commands[broadcaster_id].append(message.as_dict())
            self.activity_history.changed(broadcaster_id, 'commands')

        for queue in tuple(self.subscribers.get(broadcaster_id, ())):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(message)

        return True

    def history(self, broadcaster_id: str, view: str = "both") -> list[dict[str, object]]:
        if normalize_chat_view(view) == 'commands':
            return list(self.activity_history.commands.get(str(broadcaster_id), ()))
        return [message.as_dict() for message in self.messages.get(str(broadcaster_id), ())
                if not message.deleted and message_matches_view(message, view)]

    def publish_dashboard_notice(self, broadcaster_id: str, message: str, *, settings_path: str) -> None:
        notice = {"event": "dashboard-chat-notice", "message": message, "settings_path": settings_path}
        for queue in self.subscribers.get(str(broadcaster_id), ()):
            if not queue.full():
                queue.put_nowait(notice)

    def clear_chat(self, broadcaster_id: str, *, platform: str = "twitch") -> None:
        """Clear selected chat history and notify open dashboards."""
        broadcaster_id = str(broadcaster_id)
        messages = self.messages[broadcaster_id]
        self.messages[broadcaster_id] = deque(
            (message for message in messages if platform != "both" and message.platform != platform), maxlen=messages.maxlen)
        commands = self.activity_history.commands.get(broadcaster_id, ())
        remaining = deque((message for message in commands
                           if platform != 'both' and message.get('platform') != platform), maxlen=100)
        if len(remaining) != len(commands):
            self.activity_history.commands[broadcaster_id] = remaining
            self.activity_history.changed(broadcaster_id, 'commands')
        for queue in tuple(self.subscribers.get(broadcaster_id, ())):
            if queue.full():
                queue.get_nowait()
            queue.put_nowait({"event": "chat-clear", "platform": platform})

    def _is_deleted(self, channel: str, message_id: str) -> bool:
        return message_id in self._recent_deletions(channel) or any(
            message.id == message_id and message.deleted for message in self.messages.get(channel, ())
        )

    def find_message(self, broadcaster_id: str, message_id: str) -> dict[str, object] | None:
        message_id = str(message_id)
        return next(
            (message.as_dict() for message in reversed(self.messages.get(str(broadcaster_id), ()))
             if message.id == message_id and not message.deleted),
            None
        )

    async def pin_message(self, broadcaster_id: str, message: dict[str, object]) -> bool:
        broadcaster_id = str(broadcaster_id)
        message_id = str(message.get("id", ""))
        if not message_id or message.get("deleted") or self._is_deleted(broadcaster_id, message_id):
            return False
        # A cancelled dashboard request must not leave a committed pin outside
        # the cache. Deletions rely on the lock or cache to locate that write.
        task = asyncio.create_task(self._persist_pin(broadcaster_id, message_id, message))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def _persist_pin(self, broadcaster_id: str, message_id: str, message: dict[str, object]) -> bool:
        # A Twitch response and a local deletion may arrive in either order.
        # Serialize persistence, but let remove_message mark the ID immediately.
        async with self._pin_locks[broadcaster_id]:
            async with self.db.acquire() as connection:
                if self._is_deleted(broadcaster_id, message_id):
                    return False
                await connection.execute(
                    """
                    INSERT INTO pinned_chat_messages (broadcaster_id, message_id, message_json, pinned_at)
                    VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(broadcaster_id) DO UPDATE SET
                        message_id = excluded.message_id,
                        message_json = excluded.message_json,
                        pinned_at = CURRENT_TIMESTAMP
                    """,
                    (broadcaster_id, message_id, json.dumps(message, separators=(",", ":")))
                )
                await connection.commit()
            if self._is_deleted(broadcaster_id, message_id):
                # remove_message has queued a matching DELETE behind this write.
                self.pinned_messages.pop(broadcaster_id, None)
                return False
            self.pinned_messages[broadcaster_id] = message
            return True

    async def clear_pinned_message(self, broadcaster_id: str, *, message_id: str | None = None) -> None:
        broadcaster_id = str(broadcaster_id)
        async with self._pin_locks[broadcaster_id]:
            if message_id is None or self.pinned_messages.get(broadcaster_id, {}).get("id") == message_id:
                self.pinned_messages.pop(broadcaster_id, None)
            async with self.db.acquire() as connection:
                if message_id is None:
                    await connection.execute("DELETE FROM pinned_chat_messages WHERE broadcaster_id = ?", (broadcaster_id,))
                else:
                    await connection.execute(
                        "DELETE FROM pinned_chat_messages WHERE broadcaster_id = ? AND message_id = ?",
                        (broadcaster_id, message_id)
                    )
                await connection.commit()

    def get_pinned_message(self, broadcaster_id: str) -> dict[str, object] | None:
        broadcaster_id = str(broadcaster_id)
        message = self.pinned_messages.get(broadcaster_id)
        if message and (message.get("deleted") or self._is_deleted(broadcaster_id, str(message.get("id")))):
            return None
        return message

    async def remove_message(self, broadcaster_id: str, message_id: str) -> None:
        broadcaster_id = str(broadcaster_id)
        # EventSub deletion can arrive while the original is awaiting moderation.
        ids = self._recent_deletions(broadcaster_id)
        ids[message_id] = time.monotonic()
        ids.move_to_end(message_id)
        if len(ids) > self.DELETE_LIMIT:
            ids.popitem(last=False)
        commands = self.activity_history.commands.get(broadcaster_id, ())
        remaining = deque((message for message in commands if message['id'] != message_id), maxlen=100)
        if len(remaining) != len(commands):
            self.activity_history.commands[broadcaster_id] = remaining
            self.activity_history.changed(broadcaster_id, 'commands')
        messages = self.messages.get(broadcaster_id)
        if messages is not None:
            deleted_message = None
            updated_messages = deque(maxlen=messages.maxlen)
            for message in messages:
                if message.id == message_id:
                    message = replace(message, deleted=True)
                    deleted_message = message
                updated_messages.append(message)
            self.messages[broadcaster_id] = updated_messages
            if deleted_message is not None:
                for queue in tuple(self.subscribers.get(broadcaster_id, ())):
                    if queue.full():
                        try:
                            queue.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    queue.put_nowait(deleted_message)
        if self._pin_locks[broadcaster_id].locked() or self.pinned_messages.get(broadcaster_id, {}).get("id") == message_id:
            await asyncio.shield(self.clear_pinned_message(broadcaster_id, message_id=message_id))

    def record_mod_action(self, payload) -> None:
        broadcaster = getattr(payload, "broadcaster", None)
        broadcaster_id = getattr(broadcaster, "id", None)
        if broadcaster_id is None:
            return
        action_key = str(getattr(payload, "action", None) or "moderation")
        action_labels = {
            "vip": "VIP",
            "emoteonly": "Enabled emote-only mode", "emoteonlyoff": "Disabled emote-only mode",
            "followers": "Enabled followers-only mode", "followersoff": "Disabled followers-only mode",
            "uniquechat": "Enabled unique-chat mode", "uniquechatoff": "Disabled unique-chat mode",
            "slow": "Enabled slow mode", "slowoff": "Disabled slow mode",
            "subscribers": "Enabled subscribers-only mode", "subscribersoff": "Disabled subscribers-only mode",
            "add_blocked_term": "Added blocked term", "remove_blocked_term": "Removed blocked term",
            "add_permitted_term": "Added permitted term", "remove_permitted_term": "Removed permitted term",
            "approve_unban_request": "Approved unban request", "deny_unban_request": "Denied unban request",
            "shared_chat_ban": "Shared-chat ban", "shared_chat_unban": "Shared-chat unban",
            "shared_chat_timeout": "Shared-chat timeout", "shared_chat_untimeout": "Shared-chat untimeout",
            "shared_chat_delete": "Shared-chat message deletion"
        }
        action = action_labels.get(action_key, action_key.replace("_", " ").title())
        moderator = getattr(payload, "moderator", None)
        detail = None
        detail_attributes = {
            "add_blocked_term": "automod_terms", "remove_blocked_term": "automod_terms",
            "add_permitted_term": "automod_terms", "remove_permitted_term": "automod_terms",
            "approve_unban_request": "unban_request", "deny_unban_request": "unban_request",
            "shared_chat_ban": "shared_ban", "shared_chat_unban": "shared_unban",
            "shared_chat_timeout": "shared_timeout", "shared_chat_untimeout": "shared_untimeout",
            "shared_chat_delete": "shared_delete"
        }
        for attribute in (detail_attributes.get(action_key, action_key), "ban", "timeout", "delete", "warn", "unban", "untimeout", "mod", "unmod", "vip", "unvip"):
            candidate = getattr(payload, attribute, None)
            if candidate is not None:
                detail = candidate
                break

        def user_summary(user) -> tuple[str | None, str | None, str | None]:
            if user is None:
                return None, None, None
            login = getattr(user, "name", None)
            display_name = getattr(user, "display_name", None) or login
            label = (
                f"{display_name} ({login})"
                if display_name and login and str(display_name).casefold() != str(login).casefold()
                else display_name or login
            )
            user_id = getattr(user, "id", None)
            return label, str(login) if login else None, str(user_id) if user_id is not None else None

        target = getattr(detail, "user", None)
        # Some actions supply a PartialUser directly, whose user() method fetches the full profile.
        if target is None or callable(target):
            target = detail
        target_name, target_login, _ = user_summary(target)
        moderator_name, moderator_login, _ = user_summary(moderator)
        reason = getattr(detail, "reason", None)
        expires_at = getattr(detail, "expires_at", None)
        source_broadcaster = getattr(payload, "source_broadcaster", None)
        source_name, _, source_id = user_summary(source_broadcaster)
        is_shared_action = action_key.startswith("shared_chat_")
        self.mod_actions[str(broadcaster_id)].appendleft({
            "id": secrets.token_urlsafe(9),
            "action": action,
            "action_key": action_key,
            "moderator": moderator_name or "Twitch",
            "moderator_login": moderator_login,
            "target": target_name,
            "target_login": target_login,
            "reason": reason,
            "expires_at": expires_at.isoformat() if expires_at is not None else None,
            "message": getattr(detail, "text", None) if action_key in {"delete", "shared_chat_delete"} else None,
            "note": getattr(detail, "text", None) if action_key in {"approve_unban_request", "deny_unban_request"} else None,
            "follow_duration": getattr(detail, "follow_duration", None),
            "wait_time": getattr(detail, "wait_time", None),
            "viewer_count": getattr(detail, "viewer_count", None),
            "terms": list(getattr(detail, "terms", None) or ()),
            "term_list": getattr(detail, "list", None),
            "from_automod": getattr(detail, "from_automod", None),
            "chat_rules": list(getattr(detail, "chat_rules", None) or ()),
            "source_channel": source_name if is_shared_action and source_id != str(broadcaster_id) else None,
            "timestamp": datetime.now(UTC).isoformat()
        })
        self.activity_history.changed(broadcaster_id, 'mod_actions')

    def prune_automod(self, channel: str | None = None) -> None:
        """Expire lost updates on dashboard read and while a channel is idle."""
        cutoff = datetime.now(UTC) - self.AUTOMOD_RETENTION
        cutoff_text = cutoff.isoformat()
        channels = {channel} if channel is not None else self.automod_messages.keys() | self._resolved_automod.keys()
        for channel_id in channels:
            pending = self.automod_messages.get(channel_id)
            if pending is not None:
                # All held_at values below are normalized to UTC before storage.
                for message_id, message in list(pending.items()):
                    if message["held_at"] <= cutoff_text:
                        del pending[message_id]
                if not pending:
                    del self.automod_messages[channel_id]
            resolved = self._resolved_automod.get(channel_id)
            if resolved is not None:
                while resolved and next(iter(resolved.values())) <= cutoff:
                    resolved.popitem(last=False)
                if not resolved:
                    del self._resolved_automod[channel_id]

    def hold_automod_message(self, payload) -> None:
        broadcaster_id = str(payload.broadcaster.id)
        message_id = str(payload.message_id)
        now = datetime.now(UTC)
        held_at = getattr(payload, "held_at", None) or now
        held_at = held_at.astimezone(UTC) if held_at.tzinfo else held_at.replace(tzinfo=UTC)
        resolved_at = self._resolved_automod.get(broadcaster_id, {}).get(message_id)
        cutoff = now - self.AUTOMOD_RETENTION
        if held_at <= cutoff or (resolved_at is not None and resolved_at > cutoff):
            return
        pending = self.automod_messages[broadcaster_id]
        if message_id in pending:
            return
        user = payload.user
        pending[message_id] = {
            "id": message_id,
            "username": str(user.name),
            "display_name": str(getattr(user, "display_name", None) or user.name),
            "message": str(payload.text),
            "reason": str(getattr(payload, "reason", None) or getattr(payload, "category", None) or "AutoMod"),
            "level": getattr(payload, "level", None),
            "held_at": min(held_at, now).isoformat()
        }
        if len(pending) > self.AUTOMOD_PENDING_LIMIT:
            del pending[min(pending, key=lambda key: pending[key]["held_at"])]

    def resolve_automod_message(self, broadcaster_id: str, message_id: str) -> None:
        broadcaster_id, message_id = str(broadcaster_id), str(message_id)
        self.automod_messages.get(broadcaster_id, {}).pop(message_id, None)
        # Updates can precede the hold or be followed by its replay on reconnect.
        resolved = self._resolved_automod[broadcaster_id]
        resolved[message_id] = datetime.now(UTC)
        resolved.move_to_end(message_id)
        if len(resolved) > self.AUTOMOD_RESOLVED_LIMIT:
            resolved.popitem(last=False)

    def record_community_activity(self, broadcaster_id, kind, user, *, occurred_at=None, viewer_count=None):
        broadcaster_id = str(broadcaster_id)
        timestamp = (occurred_at or datetime.now(UTC)).isoformat()
        username = str(user.name)
        self._save_community_activity(broadcaster_id, {
            "id": f"{kind}:{user.id}:{timestamp}",
            "kind": kind,
            "username": username,
            "user_label": str(getattr(user, "display_name", None) or username),
            "occurred_at": timestamp,
            "viewer_count": viewer_count,
        })

    def _save_community_activity(self, broadcaster_id, entry):
        history = self.activity_history.community_events[broadcaster_id]
        if any(saved["id"] == entry["id"] for saved in history):
            return
        history.append(entry)
        self.activity_history.changed(broadcaster_id, "community_events")

    def get_community_activity(self, broadcaster_id: str) -> list[dict[str, object]]:
        return list(self.activity_history.community_events.get(str(broadcaster_id), ()))

    def get_moderation_activity(self, broadcaster_id: str) -> dict[str, list[dict[str, object]]]:
        broadcaster_id = str(broadcaster_id)
        self.prune_automod(broadcaster_id)
        return {
            "mod_actions": list(self.mod_actions.get(broadcaster_id, ())),
            "automod": sorted(
                self.automod_messages.get(broadcaster_id, {}).values(),
                key=lambda item: str(item.get("held_at", "")),
                reverse=True
            )
        }

    def subscribe(self, broadcaster_id: str) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=100)
        self.subscribers[str(broadcaster_id)].add(queue)
        return queue

    def unsubscribe(self, broadcaster_id: str, queue: asyncio.Queue) -> None:
        broadcaster_id = str(broadcaster_id)
        channel_subscribers = self.subscribers.get(broadcaster_id)

        if channel_subscribers is None:
            return

        channel_subscribers.discard(queue)

        if not channel_subscribers:
            self.subscribers.pop(broadcaster_id, None)

    async def get_or_create_widget_token(self, broadcaster_id: str) -> str:
        broadcaster_id = str(broadcaster_id)
        existing = self.widget_tokens.get(broadcaster_id)

        if existing:
            return existing

        return await self.regenerate_widget_token(broadcaster_id)

    async def regenerate_widget_token(self, broadcaster_id: str) -> str:
        broadcaster_id = str(broadcaster_id)
        token = secrets.token_urlsafe(32)

        async with self.db.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO chat_widget_tokens (broadcaster_id, token, created_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(broadcaster_id) DO UPDATE SET token = excluded.token, created_at = CURRENT_TIMESTAMP
                """,
                (broadcaster_id, token)
            )

        previous = self.widget_tokens.get(broadcaster_id)

        if previous:
            self.token_broadcasters.pop(previous, None)

        self.widget_tokens[broadcaster_id] = token
        self.token_broadcasters[token] = broadcaster_id
        return token

    def resolve_widget_token(self, token: str) -> str | None:
        return self.token_broadcasters.get(token)

    def get_chat_preferences(self, broadcaster_id: str) -> dict | None:
        preferences = self.chat_preferences.get(str(broadcaster_id))
        return {key: list(value) if isinstance(value, list) else value for key, value in preferences.items()} if preferences else None

    async def set_chat_preferences(self, broadcaster_id: str, preferences) -> dict:
        from bot.chat_preferences import normalize_chat_preferences
        preferences = normalize_chat_preferences(preferences)
        broadcaster_id = str(broadcaster_id)
        async with self._preferences_lock:
            async with self.db.acquire() as connection:
                await connection.execute("""
                    INSERT INTO channel_chat_preferences (broadcaster_id, preferences_json) VALUES (?, ?)
                    ON CONFLICT(broadcaster_id) DO UPDATE SET preferences_json = excluded.preferences_json
                """, (broadcaster_id, json.dumps(preferences)))
            self.chat_preferences[broadcaster_id] = preferences
            # Wake existing SSE connections, without adding another polling loop.
            for queue in tuple(self.subscribers.get(broadcaster_id, ())):
                if queue.full():
                    queue.get_nowait()
                queue.put_nowait({"event": "chat-preferences"})
        return self.get_chat_preferences(broadcaster_id)

    def _youtube_owner(self, broadcaster_id: str) -> str:
        connection = self.connections.get(broadcaster_id)
        # A new OAuth callback can also reserve a channel lookup before linking.
        return f"{broadcaster_id}:{connection.channel_id}:{connection.connected_at}" if connection else f"{broadcaster_id}:"

    async def _start_youtube_budget(self) -> None:
        self._youtube_independent.clear()
        self.discovery_budget = None
        self._youtube_budget_failed = False
        path = getattr(settings, "YOUTUBE_DISCOVERY_BUDGET_PATH", "")
        if not path:
            return
        try:
            self.discovery_budget = await asyncio.to_thread(DiscoveryBudget, Path(path))
            enabled = await asyncio.to_thread(self.discovery_budget.enabled_owners)
        except (OSError, sqlite3.Error, ValueError):
            self._youtube_budget_failed = True
            LOGGER.error("[Live Chat] YouTube quota ledger unavailable. YouTube requests paused.")
            return
        self._youtube_independent.update(
            owner for owner in self.connections if self._youtube_owner(owner) in enabled
        )

    async def _budget_call(self, method, *args, **kwargs):
        if self._youtube_budget_failed:
            raise YouTubeBudgetPause("YouTube quota accounting is unavailable.")
        try:
            return await asyncio.to_thread(method, *args, **kwargs)
        except (OSError, sqlite3.Error) as error:
            raise YouTubeBudgetPause("YouTube quota accounting is unavailable.") from error

    def _validate_youtube_settings(self, owner, expected_channel_id):
        if not self.started or not settings.YOUTUBE_CONFIGURED or not self.discovery_budget or self._youtube_budget_failed:
            raise ValueError("Independent YouTube discovery is unavailable.")
        connection = self.connections.get(owner)
        if not connection or (expected_channel_id is not None and connection.channel_id != expected_channel_id):
            raise ValueError("The linked YouTube channel changed. Reload Settings.")

    async def set_youtube_discovery(self, owner, enabled: bool, *, expected_channel_id=None) -> None:
        owner = str(owner)
        async with self.youtube_refresh_locks.setdefault(owner, asyncio.Lock()):
            self._validate_youtube_settings(owner, expected_channel_id)
            if enabled:
                self._check_youtube_link(owner)
            await _finish_youtube_change(self._set_youtube_discovery_locked(owner, enabled))

    async def _set_youtube_discovery_locked(self, owner, enabled):
        await self._budget_call(self.discovery_budget.set_enabled, self._youtube_owner(owner), enabled)
        if enabled:
            self._youtube_independent.add(owner)
            if self.started and owner not in self.tasks:
                self.youtube_statuses[owner] = ("waiting", "Checking for an active YouTube livestream.")
                self._start_watcher(owner)
        else:
            self._forget_youtube_discovery(owner)
            if not self._twitch_stream_is_live(owner):
                await self.stop_youtube_for_twitch_stream(owner)

    def _forget_youtube_discovery(self, owner):
        self._cancel_youtube_announcement(owner)
        self._youtube_independent.discard(owner)
        self._youtube_manual.pop(owner, None)
        wake = self._youtube_wakes.pop(owner, None)
        if wake:
            wake.set()

    async def _revoke_youtube_discovery(self, owner):
        self._youtube_checked_at.pop(owner, None)
        if self.discovery_budget:
            # Do not carry consent through a new authorization, even for a previously linked account.
            if owner in self.connections:
                await self._budget_call(self.discovery_budget.set_enabled, self._youtube_owner(owner), False)
        was_independent = owner in self._youtube_independent
        self._forget_youtube_discovery(owner)
        if was_independent and not self._twitch_stream_is_live(owner):
            await self.stop_youtube_for_twitch_stream(owner)

    async def recheck_youtube(self, owner, *, expected_channel_id=None) -> None:
        owner = str(owner)
        async with self.youtube_refresh_locks.setdefault(owner, asyncio.Lock()):
            self._validate_youtube_settings(owner, expected_channel_id)
            self._check_youtube_link(owner)
            if owner not in self._youtube_independent:
                raise ValueError("Enable independent YouTube discovery first.")
            if owner in self.active_youtube_chat_ids:
                raise ValueError("YouTube chat is already attached.")
            if owner in self.tasks and owner not in self._youtube_wakes:
                raise ValueError("YouTube is already checking or reconnecting.")
            permit = await self._budget_call(
                self.discovery_budget.reserve, self._youtube_owner(owner), "liveBroadcasts.list",
                int(time.time()), manual=True,
            )
            self._check_youtube_link(owner)
            if not self.started or owner in self.active_youtube_chat_ids or not permit:
                raise ValueError("A YouTube check is pending, on cooldown or out of quota. Try again later.")
            self._youtube_manual[owner] = permit
            if owner not in self.tasks:
                self._start_watcher(owner)
            else:
                self._youtube_wakes.setdefault(owner, asyncio.Event()).set()

    async def reserve_youtube_lookup(self, owner) -> None:
        await self._youtube_permit(str(owner), "channels.list")

    async def _youtube_permit(self, owner, operation, *, optional=False):
        if self._youtube_budget_failed:
            raise YouTubeBudgetPause("YouTube quota accounting is unavailable.")
        if self.discovery_budget is None:
            return None
        permit = await self._budget_call(
            self.discovery_budget.reserve, self._youtube_owner(owner), operation, int(time.time()),
            legacy=owner not in self._youtube_independent,
        )
        if not permit:
            if optional:
                return None
            if await self._budget_call(self.discovery_budget.exhausted, int(time.time()), operation):
                raise YouTubeBudgetPause("YouTube API quota is exhausted until the daily reset.",
                                         self._seconds_until_youtube_quota_reset())
            raise YouTubeBudgetPause("Waiting for the next YouTube check.")
        await self._validate_youtube_permit(owner, permit)
        return permit

    async def _validate_youtube_permit(self, owner, permit):
        if not await self._budget_call(self.discovery_budget.current, permit) or permit.owner != self._youtube_owner(owner):
            raise YouTubeBudgetPause("The YouTube discovery settings changed.")
        if permit.operation != "channels.list":
            self._check_youtube_link(owner)

    async def _youtube_quota_error(self, reason):
        if self.discovery_budget and reason in {"quotaExceeded", "dailyLimitExceeded"}:
            await self._budget_call(self.discovery_budget.quota_exceeded, int(time.time()))

    async def _wait_youtube(self, owner, delay, *, discovering):
        if owner not in self._youtube_independent or not discovering:
            await asyncio.sleep(delay)
            return
        wake = self._youtube_wakes.setdefault(owner, asyncio.Event())
        try:
            now = int(time.time())
            due = await self._budget_call(self.discovery_budget.due, self._youtube_owner(owner), now)
            delay = max(delay, due - now)
        except YouTubeBudgetPause as error:
            self.youtube_statuses[owner] = ("unavailable", str(error))
        try:
            await asyncio.wait_for(wake.wait(), timeout=delay)
        except TimeoutError:
            pass
        finally:
            if self._youtube_wakes.get(owner) is wake:
                self._youtube_wakes.pop(owner)

    def youtube_generation(self, owner: str) -> str:
        # Process-local by design. A restart invalidates outstanding forms and callbacks.
        if owner not in self._youtube_generations:
            self._youtube_generations[owner] = secrets.token_urlsafe(24)
        return self._youtube_generations[owner]

    def _check_youtube_generation(self, owner: str, expected: str | None) -> None:
        if expected is not None and expected != self.youtube_generation(owner):
            raise ValueError("The YouTube connection changed. Reload Settings and try again.")

    def get_youtube_state(self, broadcaster_id: str) -> YouTubeChatState:
        broadcaster_id = str(broadcaster_id)
        connection = self.connections.get(broadcaster_id)
        waiting = (
            "Waiting for an active YouTube livestream."
            if broadcaster_id in self._youtube_independent or self._twitch_stream_is_live(broadcaster_id)
            else "Waiting for the Twitch stream to go live."
        )
        status, detail = self.youtube_statuses.get(
            broadcaster_id,
            ("waiting", waiting) if connection else ("disconnected", "Connect a YouTube channel to include its live chat.")
        )
        return YouTubeChatState(
            configured=settings.YOUTUBE_CONFIGURED,
            connected=connection is not None,
            channel_id=connection.channel_id if connection else None,
            channel_title=connection.channel_title if connection else None,
            status=status,
            detail=detail,
            reauth_required=connection is not None and broadcaster_id in self.youtube_reauth_required,
            discovery_available=self.discovery_budget is not None and not self._youtube_budget_failed,
            independent=broadcaster_id in self._youtube_independent,
            generation=self.youtube_generation(broadcaster_id) if settings.YOUTUBE_OPENID_ENABLED else "",
            identity_verified=bool(settings.YOUTUBE_OPENID_ENABLED and connection and connection.subject_key and connection.client_id == settings.YOUTUBE_CLIENT_ID),
        )

    def get_youtube_delivery_state(self, broadcaster_id: str) -> dict:
        """Public chat health, separate from the persisted account link."""
        broadcaster_id = str(broadcaster_id)
        state = self.get_youtube_state(broadcaster_id)
        receiving = bool(state.connected and not state.reauth_required
                         and state.status == "live"
                         and self.active_youtube_chat_ids.get(broadcaster_id))
        return {"linked": state.connected, "receiving": receiving,
                "reauth_required": state.reauth_required,
                "status": state.status, "detail": state.detail}

    def require_youtube_reauthorization(self, broadcaster_id: str, detail: str) -> None:
        broadcaster_id = str(broadcaster_id)
        self.active_youtube_chat_ids.pop(broadcaster_id, None)
        self.youtube_page_tokens.pop(broadcaster_id, None)
        self.youtube_reauth_required.add(broadcaster_id)
        self._youtube_manual.pop(broadcaster_id, None)
        self._youtube_wakes.pop(broadcaster_id, None)
        self.youtube_statuses[broadcaster_id] = ("unavailable", detail)
        watcher = self.tasks.get(broadcaster_id)
        if watcher and watcher is not asyncio.current_task():
            watcher.cancel()

    def _check_youtube_link(self, broadcaster_id: str) -> None:
        if broadcaster_id in self.youtube_reauth_required:
            raise YouTubeReconnectRequired(self.youtube_statuses[broadcaster_id][1])

    async def check_youtube_authorization(self, broadcaster_id: str) -> bool:
        """Validate a linked account even offline; transient failures remain retryable."""
        broadcaster_id = str(broadcaster_id)
        if not settings.YOUTUBE_CONFIGURED:
            return False
        lock = self.youtube_refresh_locks.setdefault(broadcaster_id, asyncio.Lock())
        async with lock:
            if broadcaster_id not in self.connections:
                return False
            if broadcaster_id in self.youtube_reauth_required:
                return True
            checked = self._youtube_checked_at.get(broadcaster_id)
            if self.discovery_budget and checked is not None and time.monotonic() - checked < 300:
                return False
            try:
                connection = await self._refresh_access_token_if_needed(broadcaster_id)
                try:
                    await self.reserve_youtube_lookup(broadcaster_id)
                    channel = await fetch_youtube_channel(connection.access_token)
                except httpx.HTTPStatusError as error:
                    if error.response.status_code != 401:
                        raise
                    # An expired access token can still have a valid refresh grant.
                    connection.expires_at = datetime.now(UTC).isoformat()
                    connection = await self._refresh_access_token_if_needed(broadcaster_id)
                    await self.reserve_youtube_lookup(broadcaster_id)
                    channel = await fetch_youtube_channel(connection.access_token)
                if channel.channel_id != connection.channel_id:
                    raise YouTubeReconnectRequired("Reconnect YouTube to verify the linked channel.")
            except YouTubeReconnectRequired as error:
                self.require_youtube_reauthorization(broadcaster_id, str(error))
                return True
            except httpx.HTTPStatusError as error:
                reason, _ = self._youtube_error_details(error.response)
                await self._youtube_quota_error(reason)
                if reason in YOUTUBE_CLIENT_ERRORS:
                    raise
                if error.response.status_code != 401 and reason not in {"insufficientPermissions", "insufficientLivePermissions"}:
                    raise
                self.require_youtube_reauthorization(broadcaster_id, "Reconnect YouTube to restore chat permissions.")
                return True
            self._youtube_checked_at[broadcaster_id] = time.monotonic()
            return False

    async def connect_youtube(self, broadcaster_id: str, channel: YouTubeChannel, token: YouTubeTokenResponse, *, expected_generation: str | None = None) -> YouTubeChatState:
        broadcaster_id = str(broadcaster_id)
        lock = self.youtube_refresh_locks.setdefault(broadcaster_id, asyncio.Lock())
        async with lock:
            self._check_youtube_generation(broadcaster_id, expected_generation)
            current = self.connections.get(broadcaster_id)
            if not settings.YOUTUBE_OPENID_ENABLED and current and current.subject_key:
                raise ValueError("Disconnect before replacing a verified Google account.")
            if settings.YOUTUBE_OPENID_ENABLED:
                if not token.subject_key or token.client_id != settings.YOUTUBE_CLIENT_ID:
                    raise ValueError("Unverified Google identity.")
                if current and (current.channel_id != channel.channel_id or
                                (current.subject_key and (current.subject_key != token.subject_key or
                                                          current.client_id != token.client_id))):
                    raise ValueError("Disconnect before switching accounts.")
            return await _finish_youtube_change(self._connect_youtube_locked(broadcaster_id, channel, token))

    async def _connect_youtube_locked(self, broadcaster_id: str, channel: YouTubeChannel, token: YouTubeTokenResponse) -> YouTubeChatState:
        broadcaster_id = str(broadcaster_id)
        connection = YouTubeConnection(
            broadcaster_id, channel.channel_id, channel.title, token.access_token, token.refresh_token,
            token.expires_at, datetime.now(UTC).isoformat(timespec="microseconds"),
            token.subject_key if settings.YOUTUBE_OPENID_ENABLED else "",
            token.client_id if settings.YOUTUBE_OPENID_ENABLED else "",
        )
        await self._revoke_youtube_discovery(broadcaster_id)

        async with self.db.acquire() as database_connection:
            await database_connection.execute(
                """
                INSERT INTO youtube_chat_connections (
                    broadcaster_id, youtube_channel_id, youtube_channel_title,
                    access_token, refresh_token, expires_at, connected_at, google_subject_key, google_client_id, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(broadcaster_id) DO UPDATE SET
                    connected_at = excluded.connected_at,
                    google_subject_key = excluded.google_subject_key,
                    google_client_id = excluded.google_client_id,
                    youtube_channel_id = excluded.youtube_channel_id,
                    youtube_channel_title = excluded.youtube_channel_title,
                    access_token = excluded.access_token,
                    refresh_token = excluded.refresh_token,
                    expires_at = excluded.expires_at,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (broadcaster_id, channel.channel_id, channel.title, token.access_token, token.refresh_token, token.expires_at, connection.connected_at,
                 connection.subject_key or None, connection.client_id or None)
            )

        task = self.tasks.get(broadcaster_id)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if self.tasks.get(broadcaster_id) is task:
                self.tasks.pop(broadcaster_id)
        self.active_youtube_chat_ids.pop(broadcaster_id, None)
        self.youtube_page_tokens.pop(broadcaster_id, None)
        if settings.YOUTUBE_OPENID_ENABLED:
            self._youtube_generations[broadcaster_id] = secrets.token_urlsafe(24)
        self.connections[broadcaster_id] = connection
        self.youtube_reauth_required.discard(broadcaster_id)
        self.youtube_statuses[broadcaster_id] = (
            "waiting", "Waiting for an active YouTube livestream." if self._twitch_stream_is_live(broadcaster_id)
            else "Waiting for the Twitch stream to go live."
        )

        if self.started and settings.YOUTUBE_CONFIGURED and self._twitch_stream_is_live(broadcaster_id):
            self._start_watcher(broadcaster_id)

        LOGGER.info("[Live Chat] Connected YouTube channel %s to broadcaster %s.", channel.channel_id, broadcaster_id)
        return self.get_youtube_state(broadcaster_id)

    async def disconnect_youtube(self, broadcaster_id: str, *, expected_generation: str | None = None) -> None:
        broadcaster_id = str(broadcaster_id)
        lock = self.youtube_refresh_locks.setdefault(broadcaster_id, asyncio.Lock())
        async with lock:
            self._check_youtube_generation(broadcaster_id, expected_generation)
            await _finish_youtube_change(self._disconnect_youtube_locked(broadcaster_id))

    async def _disconnect_youtube_locked(self, broadcaster_id: str) -> None:
        broadcaster_id = str(broadcaster_id)
        async with self.db.acquire() as connection:
            await connection.execute("DELETE FROM youtube_chat_connections WHERE broadcaster_id = ?", (broadcaster_id,))

        try:
            await self._revoke_youtube_discovery(broadcaster_id)
        except YouTubeBudgetPause:
            # Ledger failures must never keep credentials linked. A fresh link also clears consent.
            self._forget_youtube_discovery(broadcaster_id)
            LOGGER.error("[Live Chat] Could not clear the disconnected YouTube discovery preference.")
        if settings.YOUTUBE_OPENID_ENABLED:
            self._youtube_generations[broadcaster_id] = secrets.token_urlsafe(24)
        self.connections.pop(broadcaster_id, None)
        task = self.tasks.pop(broadcaster_id, None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.youtube_reauth_required.discard(broadcaster_id)
        self.youtube_page_tokens.pop(broadcaster_id, None)
        self.youtube_statuses.pop(broadcaster_id, None)
        self.active_youtube_chat_ids.pop(broadcaster_id, None)
        self.youtube_message_ids.pop(broadcaster_id, None)
        self.youtube_message_id_order.pop(broadcaster_id, None)
        self.youtube_replay_chat_ids.pop(broadcaster_id, None)
        LOGGER.info("[Live Chat] Disconnected YouTube from broadcaster %s.", broadcaster_id)

    def _start_watcher(self, broadcaster_id: str) -> None:
        if str(broadcaster_id) in self.youtube_reauth_required:
            return
        existing = self.tasks.pop(str(broadcaster_id), None)

        if existing:
            existing.cancel()

        task = asyncio.create_task(self._watch_youtube(str(broadcaster_id)), name=f"youtube-chat-{broadcaster_id}")
        self.tasks[str(broadcaster_id)] = task

    def _twitch_stream_is_live(self, broadcaster_id: str) -> bool:
        services = getattr(self.bot, "services", None)
        stream_logs = getattr(services, "stream_logs", None)
        return bool(stream_logs and stream_logs.get_active_session(str(broadcaster_id)))

    def start_youtube_for_twitch_stream(self, broadcaster_id: str) -> None:
        broadcaster_id = str(broadcaster_id)
        if not self.started or not settings.YOUTUBE_CONFIGURED or broadcaster_id not in self.connections:
            return
        if broadcaster_id not in self.tasks and broadcaster_id not in self.youtube_reauth_required:
            self.youtube_statuses[broadcaster_id] = ("waiting", "Waiting for an active YouTube livestream.")
            self._start_watcher(broadcaster_id)

    async def stop_youtube_for_twitch_stream(self, broadcaster_id: str) -> None:
        broadcaster_id = str(broadcaster_id)
        if broadcaster_id in self._youtube_independent:
            return
        task = self.tasks.pop(broadcaster_id, None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.active_youtube_chat_ids.pop(broadcaster_id, None)
        self.youtube_page_tokens.pop(broadcaster_id, None)
        if broadcaster_id in self.connections and broadcaster_id not in self.youtube_reauth_required:
            self.youtube_statuses[broadcaster_id] = ("waiting", "Waiting for the Twitch stream to go live.")

    async def _watch_youtube(self, broadcaster_id: str) -> None:
        known_chat_id: str | None = None
        retry_delay = settings.YOUTUBE_CHAT_DISCOVERY_SECONDS
        try:
            while self.started and broadcaster_id in self.connections:
                delay = settings.YOUTUBE_CHAT_DISCOVERY_SECONDS
                resume_stream = False
                try:
                    self._check_youtube_link(broadcaster_id)
                    live_chat_id = known_chat_id or await self._find_active_live_chat(broadcaster_id)
                    self._check_youtube_link(broadcaster_id)
                    if live_chat_id is None:
                        self.youtube_statuses[broadcaster_id] = ("waiting", "Waiting for an active YouTube livestream.")
                    else:
                        if self.youtube_replay_chat_ids.get(broadcaster_id) != live_chat_id:
                            self.youtube_message_ids.pop(broadcaster_id, None)
                            self.youtube_message_id_order.pop(broadcaster_id, None)
                            self.youtube_replay_chat_ids[broadcaster_id] = live_chat_id
                        known_chat_id = live_chat_id
                        if self.active_youtube_chat_ids.get(broadcaster_id) != live_chat_id:
                            self.youtube_statuses[broadcaster_id] = ("waiting", "Connecting to YouTube live chat.")
                        self.active_youtube_chat_ids[broadcaster_id] = live_chat_id
                        LOGGER.info("[Live Chat] Attached to YouTube live chat for broadcaster %s.", broadcaster_id,
                                    extra={"broadcaster_id": broadcaster_id, "category": "LIVE_CHAT"})
                        ended = await self._stream_live_chat(broadcaster_id, live_chat_id)
                        if ended is False:
                            # Polling already respected YouTube\'s interval. Keep sending available
                            # and resume streaming at the saved cursor without rediscovery.
                            resume_stream = True
                            continue
                        if ended is not False:
                            known_chat_id = None
                            self.youtube_statuses[broadcaster_id] = ("waiting", "Waiting for an active YouTube livestream.")
                            self.youtube_page_tokens.pop(broadcaster_id, None)
                        retry_delay = settings.YOUTUBE_CHAT_DISCOVERY_SECONDS
                except asyncio.CancelledError:
                    raise
                except YouTubeBudgetPause as error:
                    self.youtube_statuses[broadcaster_id] = ("unavailable" if error.delay else "waiting", str(error))
                    delay = error.delay or delay
                except YouTubeReconnectRequired as error:
                    self.require_youtube_reauthorization(broadcaster_id, str(error))
                    LOGGER.warning("[Live Chat] YouTube authorization requires reconnect for broadcaster %s.", broadcaster_id)
                    return
                except httpx.HTTPStatusError as error:
                    status_code = error.response.status_code
                    reason, _ = self._youtube_error_details(error.response)
                    if status_code in {400, 401} and reason == "invalid_grant":
                        self.require_youtube_reauthorization(broadcaster_id, "Reconnect YouTube: Google authorization expired or was revoked.")
                        return
                    if reason in YOUTUBE_CLIENT_ERRORS:
                        detail = YOUTUBE_CLIENT_ERROR_DETAIL
                        delay = retry_delay
                        retry_delay = min(300, retry_delay * 2)
                    elif reason in {"quotaExceeded", "dailyLimitExceeded"}:
                        detail = "YouTube API quota is exhausted. Chat discovery will resume after the daily reset."
                        delay = self._seconds_until_youtube_quota_reset()
                    elif status_code == 401 or reason in {"insufficientPermissions", "insufficientLivePermissions"}:
                        self.require_youtube_reauthorization(broadcaster_id, "Reconnect YouTube to restore chat permissions.")
                        return
                    elif reason in {"liveChatEnded", "liveChatDisabled", "liveChatNotFound"} or status_code == 404:
                        known_chat_id = None
                        self.youtube_page_tokens.pop(broadcaster_id, None)
                        detail = "YouTube chat ended or is unavailable; checking for a new livestream."
                    elif status_code == 400 and known_chat_id:
                        # A saved cursor may no longer be accepted after an outage.
                        self.youtube_page_tokens.pop(broadcaster_id, None)
                        detail = "YouTube rejected the chat request; retrying with a fresh cursor."
                    else:
                        detail = {
                            "liveStreamingNotEnabled": "YouTube live streaming is not enabled for the connected channel."
                        }.get(reason, "YouTube is temporarily unavailable; retrying automatically.")
                        delay = retry_delay
                        retry_delay = min(300, retry_delay * 2)
                    self.youtube_statuses[broadcaster_id] = ("error" if status_code >= 500 else "unavailable", detail)
                    LOGGER.warning("[Live Chat] YouTube chat unavailable for broadcaster %s (HTTP %s, %s).",
                                   broadcaster_id, status_code, reason or "unknown")
                except Exception as error:
                    self.youtube_statuses[broadcaster_id] = ("error", "YouTube chat is temporarily unavailable; retrying automatically.")
                    LOGGER.warning("[Live Chat] YouTube watcher failed for broadcaster %s (%s); retrying.",
                                   broadcaster_id, type(error).__name__)
                    delay = retry_delay
                    retry_delay = min(300, retry_delay * 2)
                finally:
                    if not resume_stream:
                        self._cancel_youtube_announcement(broadcaster_id)
                        self.active_youtube_chat_ids.pop(broadcaster_id, None)
                await self._wait_youtube(broadcaster_id, delay, discovering=known_chat_id is None)
        finally:
            self.active_youtube_chat_ids.pop(broadcaster_id, None)
            if self.tasks.get(broadcaster_id) is asyncio.current_task():
                self.tasks.pop(broadcaster_id, None)

    @staticmethod
    def _seconds_until_youtube_quota_reset() -> float:
        pacific_now = datetime.now(ZoneInfo("America/Los_Angeles"))
        next_reset = (pacific_now + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
        return max(60.0, (next_reset.astimezone(UTC) - pacific_now.astimezone(UTC)).total_seconds())

    def _cancel_youtube_announcement(self, owner):
        task = self._youtube_announcements.get(owner)
        if task is not None:
            task.cancel()

    def _live_announcement_sender(self, owner):
        if (self.started and settings.DISCORD_MEDIA_ENABLED and settings.DISCORD_WEBHOOK_KEY
                and self.discovery_budget is not None and not self._youtube_budget_failed
                and owner in self._youtube_independent and owner not in self.youtube_reauth_required):
            return getattr(getattr(self.bot, "services", None), "discord", None)
        return None

    def _queue_youtube_announcement(self, sender, link, generation, chat_id, item):
        owner = link.broadcaster_id
        previous = self._youtube_announcements.get(owner)
        if previous is not None and not previous.done():
            return

        def current():
            connection = self.connections.get(owner)
            return (self._live_announcement_sender(owner) is sender
                    and self.active_youtube_chat_ids.get(owner) == chat_id
                    and self.youtube_generation(owner) == generation
                    and connection is not None and connection.channel_id == link.channel_id
                    and connection.connected_at == link.connected_at)

        async def announce():
            try:
                async with asyncio.timeout(30):
                    await verified_live(sender, self.bot.services, link, item, is_current=current)
            except Exception:
                LOGGER.warning("[Live Chat] Discord live announcement unavailable.")

        def finished(task):
            if self._youtube_announcements.get(owner) is task:
                self._youtube_announcements.pop(owner)

        task = asyncio.create_task(announce(), name="youtube-live-announcement")
        self._youtube_announcements[owner] = task
        task.add_done_callback(finished)

    async def _find_active_live_chat(self, broadcaster_id: str) -> str | None:
        self._check_youtube_link(broadcaster_id)
        permit = self._youtube_manual.pop(broadcaster_id, None)
        if permit is None:
            permit = await self._youtube_permit(broadcaster_id, "liveBroadcasts.list")
        live_chat_id = None
        failed = True
        try:
            params = dict(permit.params) if permit else {"part": "id,snippet", "broadcastStatus": "active", "broadcastType": "all"}
            sender = self._live_announcement_sender(broadcaster_id)
            link = None
            if (sender is not None and permit and not permit.legacy
                    and permit.owner == self._youtube_owner(broadcaster_id)
                    and params.get("broadcastStatus") == "active"):
                connection = self.connections.get(broadcaster_id)
                if connection and connection.connected_at:
                    link = LiveBinding(broadcaster_id, connection.channel_id, connection.connected_at)
                    generation = self.youtube_generation(broadcaster_id)
                    params["part"] = "id,snippet,status"
            response = await self._youtube_get(
                broadcaster_id, "/liveBroadcasts", {**params, "maxResults": 10},
                **({"permit": permit} if permit else {}),
            )
            self._check_youtube_link(broadcaster_id)
            live_chat_id = self._matching_youtube_chat(broadcaster_id, response)
            failed = False
        finally:
            if permit:
                try:
                    due = await self._budget_call(
                        self.discovery_budget.finish, permit, int(time.time()), live=bool(live_chat_id), failed=failed,
                    )
                except YouTubeBudgetPause:
                    # Never hide the original cancellation or authorization failure.
                    if not failed:
                        raise
        if permit and due is None:
            raise YouTubeBudgetPause("The YouTube discovery settings changed.")
        # Only the watcher that attaches this exact chat can authorize delivery.
        items = response.get("items", [])
        if (link and live_chat_id and isinstance(items, list) and len(items) == 1
                and not response.get("nextPageToken") and self._live_announcement_sender(broadcaster_id) is sender):
            self._queue_youtube_announcement(sender, link, generation, live_chat_id, items[0])
        if not live_chat_id and broadcaster_id in self._youtube_independent:
            await self._youtube_upcoming(broadcaster_id)
        return live_chat_id

    async def _youtube_upcoming(self, owner):
        permit = await self._youtube_permit(owner, "upcoming", optional=True)
        if not permit:
            return
        response = await self._youtube_get(
            owner, "/liveBroadcasts", {**dict(permit.params), "maxResults": 50}, permit=permit,
        )
        await self._validate_youtube_permit(owner, permit)
        starts = []
        for item in response.get("items", []):
            snippet = item.get("snippet") or {}
            if snippet.get("channelId") != self.connections[owner].channel_id:
                continue
            try:
                scheduled = datetime.fromisoformat(snippet["scheduledStartTime"])
                if scheduled.tzinfo and scheduled.timestamp() > time.time() - 1800:
                    starts.append(int(scheduled.timestamp()))
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        # Only a complete schedule response can invalidate an earlier start hint.
        if starts or not response.get("nextPageToken"):
            await self._budget_call(
                self.discovery_budget.schedule, permit.owner, min(starts, default=None),
                partial_since=int(time.time()) - 1800 if response.get("nextPageToken") else None,
            )

    def _matching_youtube_chat(self, broadcaster_id, response):
        if broadcaster_id in self._youtube_independent and response.get("nextPageToken"):
            raise YouTubeBudgetPause("More active broadcasts are available. Waiting for one unambiguous chat.")
        expected_channel = self.connections[broadcaster_id].channel_id
        mismatch = False
        matches = set()
        for item in response.get("items", []):
            snippet = item.get("snippet") or {}
            if not snippet.get("channelId"):
                continue
            if snippet["channelId"] != expected_channel:
                mismatch = True
                continue
            if snippet.get("liveChatId"):
                if broadcaster_id not in self._youtube_independent:
                    return str(snippet["liveChatId"])
                matches.add(str(snippet["liveChatId"]))

        if len(matches) > 1:
            raise YouTubeBudgetPause("Multiple YouTube livestreams are active. Waiting for one chat.")
        if matches:
            return matches.pop()
        if mismatch:
            raise YouTubeReconnectRequired("Reconnect YouTube to verify the linked channel.")
        return None

    async def _stream_live_chat(self, broadcaster_id: str, live_chat_id: str) -> bool:
        """Receive new messages as YouTube publishes them, with REST polling as a fallback."""
        saved_chat, saved_token = self.youtube_page_tokens.get(broadcaster_id, (None, None))
        page_token = saved_token if saved_chat == live_chat_id else None
        authentication_retried = False
        deadline_retry_delay = 1.0

        try:
            async with grpc.aio.secure_channel("youtube.googleapis.com:443", grpc.ssl_channel_credentials()) as channel:
                stream_list = channel.unary_stream(
                    "/youtube.api.v3.V3DataLiveChatMessageService/StreamList",
                    request_serializer=youtube_live_chat_pb2.LiveChatMessageListRequest.SerializeToString,
                    response_deserializer=youtube_live_chat_pb2.LiveChatMessageListResponse.FromString,
                )

                while self.started and broadcaster_id in self.connections:
                    connection = await self._ensure_access_token(broadcaster_id)
                    request = youtube_live_chat_pb2.LiveChatMessageListRequest(
                        live_chat_id=live_chat_id,
                        part=["id", "snippet", "authorDetails"],
                        page_token=page_token,
                    )
                    expires_at = datetime.fromisoformat(connection.expires_at.replace("Z", "+00:00"))
                    # End even a quiet stream before its credentials expire, then refresh and resume.
                    lifetime = max(1.0, (expires_at - datetime.now(UTC)).total_seconds() - 60)
                    await self._youtube_permit(broadcaster_id, "streamList")
                    stream = stream_list(
                        request, metadata=(("authorization", f"Bearer {connection.access_token}"),),
                        timeout=lifetime,
                    )

                    try:
                        async for response in stream:
                            self._check_youtube_link(broadcaster_id)
                            authentication_retried = False
                            deadline_retry_delay = 1.0
                            await self._receive_youtube_batch(
                                broadcaster_id, [self._stream_message_item(item) for item in response.items],
                                offline=bool(response.offline_at),
                            )
                            if response.next_page_token:
                                page_token = response.next_page_token
                                self.youtube_page_tokens[broadcaster_id] = (live_chat_id, page_token)
                            if response.offline_at:
                                return True
                    except grpc.aio.AioRpcError as error:
                        self._youtube_reconnecting(broadcaster_id)
                        if error.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
                            await asyncio.sleep(deadline_retry_delay)
                            deadline_retry_delay = min(30.0, deadline_retry_delay * 2)
                            continue
                        if error.code() == grpc.StatusCode.UNAUTHENTICATED and not authentication_retried:
                            connection.expires_at = datetime.now(UTC).isoformat()
                            authentication_retried = True
                            continue
                        raise

                    # YouTube may close an otherwise healthy stream. Resume at its last token.
                    self._youtube_reconnecting(broadcaster_id)
                    await asyncio.sleep(1)
        except grpc.aio.AioRpcError as error:
            if error.code() in {grpc.StatusCode.NOT_FOUND, grpc.StatusCode.FAILED_PRECONDITION}:
                LOGGER.info(
                    "[Live Chat] YouTube message stream closed for broadcaster %s (%s).",
                    broadcaster_id, error.code().name,
                    extra={"broadcaster_id": broadcaster_id, "category": "LIVE_CHAT"}
                )
                return True
            LOGGER.warning(
                "[Live Chat] YouTube streaming failed for broadcaster %s (%s); falling back to polling.",
                broadcaster_id, error.code().name,
                extra={"broadcaster_id": broadcaster_id, "category": "LIVE_CHAT"}
            )
            if error.code() == grpc.StatusCode.UNAUTHENTICATED:
                self.connections[broadcaster_id].expires_at = datetime.now(UTC).isoformat()
            return await self._poll_live_chat(broadcaster_id, live_chat_id, page_token=page_token)
        return True

    @staticmethod
    def _stream_message_item(item) -> dict:
        snippet = item.snippet
        author = item.author_details
        if snippet.type == youtube_live_chat_pb2.LiveChatMessageSnippet.TypeWrapper.TOMBSTONE:
            return {"id": item.id, "snippet": {"type": "tombstone"}}
        message = snippet.display_message
        return {
            "id": item.id,
            "snippet": {
                "displayMessage": message,
                "hasDisplayContent": snippet.has_display_content if snippet.HasField("has_display_content") else bool(message),
                "publishedAt": snippet.published_at,
            },
            "authorDetails": {
                "channelId": author.channel_id,
                "displayName": author.display_name,
                "isVerified": author.is_verified,
                "isChatOwner": author.is_chat_owner,
                "isChatSponsor": author.is_chat_sponsor,
                "isChatModerator": author.is_chat_moderator,
            },
        }

    async def _poll_live_chat(self, broadcaster_id: str, live_chat_id: str, *, page_token: str | None = None) -> bool:
        """Use polling temporarily, then retry the streaming transport."""
        resume_stream_at = time.monotonic() + 120
        while self.started and broadcaster_id in self.connections:
            params = {"part": "id,snippet,authorDetails", "liveChatId": live_chat_id, "maxResults": 200}
            if page_token:
                params["pageToken"] = page_token
            payload = await self._youtube_get(broadcaster_id, "/liveChat/messages", params)
            self._check_youtube_link(broadcaster_id)
            await self._receive_youtube_batch(
                broadcaster_id, payload.get("items", []), offline=bool(payload.get("offlineAt")),
            )
            page_token = payload.get("nextPageToken")
            if page_token:
                self.youtube_page_tokens[broadcaster_id] = (live_chat_id, page_token)
            if payload.get("offlineAt"):
                return True
            interval = max(1.0, int(payload.get("pollingIntervalMillis", 5000)) / 1000)
            await asyncio.sleep(interval)
            if time.monotonic() >= resume_stream_at:
                return False
        return True

    def _youtube_reconnecting(self, broadcaster_id: str) -> None:
        if broadcaster_id not in self.youtube_reauth_required:
            self.youtube_statuses[broadcaster_id] = ("waiting", "Reconnecting to YouTube live chat.")

    async def _receive_youtube_batch(self, broadcaster_id: str, items: list[dict], *, offline: bool) -> None:
        if broadcaster_id in self.youtube_reauth_required:
            return
        if not offline:
            # Empty responses also confirm the transport is working for a quiet chat.
            self.youtube_statuses[broadcaster_id] = ("live", "Receiving YouTube live-chat messages.")

        # Apply silent deletions before display filtering or replay deduplication.
        visible = []
        for item in items:
            if item.get("snippet", {}).get("type") == "tombstone":
                if item.get("id"):
                    await self.remove_message(broadcaster_id, f"youtube:{item['id']}")
            else:
                visible.append(item)
        self._publish_youtube_items(broadcaster_id, visible)

    def _publish_youtube_items(self, broadcaster_id: str, items: list[dict]) -> None:
        duplicates = 0
        for item in items:
            snippet = item.get("snippet", {})
            message_text = str(snippet.get("displayMessage") or "").strip()

            if not snippet.get("hasDisplayContent", bool(message_text)) or not message_text:
                continue

            author = item.get("authorDetails", {})
            username = str(author.get("channelId") or "unknown")
            display_name = str(author.get("displayName") or username)
            badges = []

            for key, label in (
                ("isChatOwner", "Owner"),
                ("isChatModerator", "Mod"),
                ("isChatSponsor", "Member"),
                ("isVerified", "Verified")
            ):
                if author.get(key):
                    badges.append(label)

            message = UnifiedChatMessage(
                id=f"youtube:{item.get('id') or secrets.token_urlsafe(12)}",
                platform="youtube",
                kind=self._classify(broadcaster_id, message_text),
                username=username,
                display_name=display_name,
                message=message_text,
                timestamp=str(snippet.get("publishedAt") or datetime.now(UTC).isoformat()),
                badges=tuple(badges)
            )
            if not self.publish(broadcaster_id, message):
                duplicates += 1
        if duplicates:
            LOGGER.info("[Live Chat] Suppressed %s replayed YouTube messages for broadcaster %s.",
                        duplicates, broadcaster_id)

    async def _youtube_get(self, broadcaster_id: str, path: str, params: dict[str, object], *, permit=None) -> dict:
        if self.client is None:
            raise RuntimeError("YouTube HTTP client is not running.")

        connection = await self._ensure_access_token(broadcaster_id)
        if permit:
            await self._validate_youtube_permit(broadcaster_id, permit)
        else:
            await self._youtube_permit(broadcaster_id, "messages.list")
        response = await self.client.get(
            f"{YOUTUBE_API_URL}{path}",
            params=params,
            headers={"Authorization": f"Bearer {connection.access_token}"}
        )

        if response.status_code == 401:
            connection.expires_at = datetime.now(UTC).isoformat()
            connection = await self._ensure_access_token(broadcaster_id)
            await self._youtube_permit(broadcaster_id, "broadcast.retry" if permit else "messages.list")
            if permit:
                await self._validate_youtube_permit(broadcaster_id, permit)
            response = await self.client.get(
                f"{YOUTUBE_API_URL}{path}",
                params=params,
                headers={"Authorization": f"Bearer {connection.access_token}"}
            )

        if response.status_code >= 400:
            await self._youtube_quota_error(self._youtube_error_details(response)[0])
        response.raise_for_status()
        return response.json()

    async def send_youtube_message(self, broadcaster_id: str, message: str) -> dict:
        broadcaster_id = str(broadcaster_id)
        lock = self.youtube_refresh_locks.setdefault(broadcaster_id, asyncio.Lock())
        async with lock:
            try:
                return await self._send_youtube_message_locked(broadcaster_id, message)
            except httpx.HTTPStatusError as error:
                reason, _ = self._youtube_error_details(error.response)
                await self._youtube_quota_error(reason)
                if reason in YOUTUBE_CLIENT_ERRORS:
                    # The dashboard maps a generic HTTP 401 to an owner reconnect.
                    raise ValueError(YOUTUBE_CLIENT_ERROR_DETAIL) from error
                raise

    async def _send_youtube_message_locked(self, broadcaster_id: str, message: str) -> dict:
        broadcaster_id = str(broadcaster_id)
        live_chat_id = self.active_youtube_chat_ids.get(broadcaster_id)

        if broadcaster_id not in self.connections:
            raise ValueError("Connect a YouTube channel before sending messages.")

        self._check_youtube_link(broadcaster_id)
        if live_chat_id is None:
            raise ValueError("No active YouTube live chat is available.")

        if self.client is None:
            raise RuntimeError("YouTube chat is not running.")

        connection = await self._refresh_access_token_if_needed(broadcaster_id)
        request = {
            "params": {"part": "snippet"},
            "json": {
                "snippet": {
                    "liveChatId": live_chat_id,
                    "type": "textMessageEvent",
                    "textMessageDetails": {"messageText": message}
                }
            }
        }
        await self._youtube_permit(broadcaster_id, "messages.insert")
        if self.active_youtube_chat_ids.get(broadcaster_id) != live_chat_id:
            raise ValueError("No active YouTube live chat is available.")
        response = await self.client.post(
            f"{YOUTUBE_API_URL}/liveChat/messages",
            headers={"Authorization": f"Bearer {connection.access_token}"},
            **request
        )

        if response.status_code == 401:
            connection.expires_at = datetime.now(UTC).isoformat()
            connection = await self._refresh_access_token_if_needed(broadcaster_id)
            await self._youtube_permit(broadcaster_id, "messages.insert")
            if self.active_youtube_chat_ids.get(broadcaster_id) != live_chat_id:
                raise ValueError("No active YouTube live chat is available.")
            response = await self.client.post(
                f"{YOUTUBE_API_URL}/liveChat/messages",
                headers={"Authorization": f"Bearer {connection.access_token}"},
                **request
            )

        reason, _ = self._youtube_error_details(response)
        if reason not in YOUTUBE_CLIENT_ERRORS and (
            response.status_code == 401 or reason in {"insufficientPermissions", "insufficientLivePermissions"}
        ):
            self.require_youtube_reauthorization(broadcaster_id, "Reconnect YouTube to restore chat permissions.")
        response.raise_for_status()
        return response.json()

    async def _ensure_access_token(self, broadcaster_id: str) -> YouTubeConnection:
        lock = self.youtube_refresh_locks.setdefault(broadcaster_id, asyncio.Lock())
        async with lock:
            return await self._refresh_access_token_if_needed(broadcaster_id)

    async def _refresh_access_token_if_needed(self, broadcaster_id: str) -> YouTubeConnection:
        self._check_youtube_link(broadcaster_id)
        connection = self.connections[broadcaster_id]
        expires_at = datetime.fromisoformat(connection.expires_at.replace("Z", "+00:00"))

        if expires_at > datetime.now(UTC) + timedelta(seconds=60):
            return connection

        if self.client is None:
            raise RuntimeError("YouTube HTTP client is not running.")

        # Google may rotate the refresh grant even if the requesting dashboard disconnects.
        await _finish_youtube_change(self._renew_youtube_token(broadcaster_id, connection))
        self._check_youtube_link(broadcaster_id)
        return connection

    async def _renew_youtube_token(self, broadcaster_id: str, connection: YouTubeConnection) -> None:
        response = await self.client.post(
            YOUTUBE_TOKEN_URL,
            data={
                "client_id": settings.YOUTUBE_CLIENT_ID,
                "client_secret": settings.YOUTUBE_CLIENT_SECRET,
                "refresh_token": connection.refresh_token,
                "grant_type": "refresh_token"
            }
        )
        if response.status_code in {400, 401}:
            try:
                reason = response.json().get("error")
            except (ValueError, AttributeError):
                reason = None
            if reason == "invalid_grant":
                self.require_youtube_reauthorization(broadcaster_id, "Reconnect YouTube: Google authorization expired or was revoked.")
                raise YouTubeReconnectRequired("Reconnect YouTube: Google authorization expired or was revoked.")
        response.raise_for_status()
        payload = response.json()
        access_token = payload.get("access_token")
        refresh_token = payload.get("refresh_token") or connection.refresh_token
        if not all(isinstance(token, str) and token.strip() for token in (access_token, refresh_token)):
            raise ValueError("Google returned an invalid token response.")
        expires_at = (datetime.now(UTC) + timedelta(seconds=int(payload.get("expires_in", 3600)))).isoformat()

        async with self.db.acquire() as database_connection:
            updated = await database_connection.fetchone(
                """
                UPDATE youtube_chat_connections
                SET access_token = ?, refresh_token = ?, expires_at = ?, updated_at = CURRENT_TIMESTAMP
                WHERE broadcaster_id = ? AND youtube_channel_id = ? AND access_token = ? AND refresh_token = ?
                RETURNING broadcaster_id
                """,
                (access_token, refresh_token, expires_at, broadcaster_id, connection.channel_id,
                 connection.access_token, connection.refresh_token)
            )

        if updated is None:
            detail = "Reconnect YouTube to verify the changed account."
            self.require_youtube_reauthorization(broadcaster_id, detail)
            raise YouTubeReconnectRequired(detail)
        connection.access_token = access_token
        connection.refresh_token = refresh_token
        connection.expires_at = expires_at

    @staticmethod
    def _youtube_error_details(response: httpx.Response) -> tuple[str | None, str | None]:
        try:
            payload = response.json()
            error = payload.get("error", {}) if isinstance(payload, dict) else {}
        except (TypeError, ValueError):
            return None, None

        if isinstance(error, str):
            return error, None
        if not isinstance(error, dict):
            return None, None
        reasons = error.get("errors") or []
        reason = reasons[0].get("reason") if reasons and isinstance(reasons[0], dict) else None
        message = error.get("message")
        return str(reason) if reason else None, str(message) if message else None

    def _classify(self, broadcaster_id: str, message: str, *, twitch=False) -> str:
        # The command registry also imports channel services during startup.
        from bot.command_resolution import is_channel_command

        prefix = settings.PREFIX or "!"
        stripped = message.lstrip()

        if not stripped.startswith(prefix):
            return "chat"

        body = stripped[len(prefix):]
        command_parts = body.split(maxsplit=1)
        if not command_parts:
            return "chat"
        invoked_with = command_parts[0].casefold()

        if self.bot is not None and self.bot.get_command(invoked_with) is not None:
            return "command"

        profile = get_active_profile(str(broadcaster_id))

        if profile is not None and invoked_with == profile.points.command_alias.casefold():
            return "command"

        # Preserve the overlay's whitespace tolerance for known commands, but
        # only infer extra Twitch commands where TwitchIO would parse a token.
        if twitch and stripped == message and not body[:1].isspace() and is_channel_command(self.bot, str(broadcaster_id), invoked_with,
                                         command_parts[1] if len(command_parts) > 1 else ""):
            return "command"

        return "chat"

