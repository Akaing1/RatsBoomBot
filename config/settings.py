import os

from dotenv import load_dotenv

load_dotenv()

VALID_BOT_DETECTION_MODES = {"learning", "shadow", "active"}
VALID_ENVIRONMENTS = {"local", "uat", "production"}
DEFAULT_BOT_SCOPES = "user:read:chat user:write:chat user:bot"
DEFAULT_CHANNEL_SCOPES = (
    "channel:bot "
    "user:read:chat "
    "user:write:chat "
    "moderator:manage:banned_users "
    "moderator:read:followers "
    "moderator:read:blocked_terms "
    "moderator:read:chat_settings "
    "moderator:read:unban_requests "
    "moderator:read:chat_messages "
    "moderator:read:warnings "
    "moderator:read:moderators "
    "moderator:read:vips "
    "channel:manage:vips "
    "channel:read:redemptions "
    "channel:read:subscriptions "
    "channel:read:ads "
    "clips:edit "
    "channel:manage:clips "
    "channel:manage:raids "
    "channel:manage:polls "
    "channel:manage:predictions "
    "channel:manage:moderators "
    "moderator:manage:announcements "
    "moderator:manage:automod "
    "moderator:manage:chat_messages "
    "moderator:manage:shoutouts"
)


class Settings:
    CLIENT_ID = os.getenv("CLIENT_ID")
    CLIENT_SECRET = os.getenv("CLIENT_SECRET")

    BOT_ID = os.getenv("BOT_ID")
    OWNER_ID = os.getenv("OWNER_ID")
    SERYBOT_USER_ID = os.getenv("SERYBOT_USER_ID", "402337290")

    PREFIX = os.getenv("PREFIX", "!")
    DATABASE_PATH = os.getenv("DATABASE_PATH", ".data/tokens.db")
    LEAGUE_DATABASE_PATH = os.getenv("LEAGUE_DATABASE_PATH", ".data/league.db")
    STREAM_LOGS_PATH = os.getenv("STREAM_LOGS_PATH", ".data/logs")
    DISCORD_PATCH_NOTES_WEBHOOK_URL = os.getenv("DISCORD_PATCH_NOTES_WEBHOOK_URL")
    # Legacy URLs are protected from cleanup only. They never enable sending.
    DISCORD_STREAM_ROUTES = os.getenv("DISCORD_STREAM_ROUTES", "[]")
    # Draft-only. Credentials in a shared host environment must never activate
    # authorization or delivery without a separately reviewed rollout.
    DISCORD_ANNOUNCEMENTS_ENABLED = False
    DISCORD_MEDIA_ENABLED = False
    DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "")
    DISCORD_CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "")
    DISCORD_REDIRECT_URI = os.getenv("DISCORD_REDIRECT_URI", "")
    DISCORD_WEBHOOK_KEY = os.getenv("DISCORD_WEBHOOK_KEY", "") if DISCORD_ANNOUNCEMENTS_ENABLED else ""
    DISCORD_VIEWER_REDIRECT_URI = os.getenv("DISCORD_VIEWER_REDIRECT_URI", "")
    # Staged only. Shared credentials and environment flags cannot activate these routes.
    DISCORD_VIEWER_LINKING_ENABLED = False
    DISCORD_INTERACTIONS_ENABLED = False
    DISCORD_PUBLIC_KEY = os.getenv("DISCORD_PUBLIC_KEY", "").strip()

    ADMIN_HOST = os.getenv("ADMIN_HOST", "127.0.0.1")
    ADMIN_PORT = int(os.getenv("ADMIN_PORT", "4345"))
    TWITCH_ADAPTER_PORT = int(os.getenv("TWITCH_ADAPTER_PORT", "4343"))
    ADMIN_BASE_URL = os.getenv("ADMIN_BASE_URL", f"http://{ADMIN_HOST}:{ADMIN_PORT}")
    PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", ADMIN_BASE_URL)
    DASHBOARD_BASE_URL = os.getenv("DASHBOARD_BASE_URL", ADMIN_BASE_URL)

    SESSION_SECRET = os.getenv("SESSION_SECRET")
    ADMIN_SESSION_MAX_AGE_SECONDS = int(os.getenv("ADMIN_SESSION_MAX_AGE_SECONDS", str(60 * 60 * 8)))
    CHANNEL_SESSION_MAX_AGE_SECONDS = int(os.getenv("CHANNEL_SESSION_MAX_AGE_SECONDS", str(60 * 60 * 24 * 30)))
    SESSION_COOKIE_DOMAIN = os.getenv("SESSION_COOKIE_DOMAIN") or None

    ENVIRONMENT = os.getenv("ENVIRONMENT", "local").strip().lower()
    SESSION_HTTPS_ONLY = os.getenv("SESSION_HTTPS_ONLY", "false").strip().lower() == "true"
    TRUST_PROXY_HEADERS = os.getenv("TRUST_PROXY_HEADERS", "false").strip().lower() == "true"

    BOT_REDIRECT_URI = os.getenv("BOT_REDIRECT_URI", f"{ADMIN_BASE_URL}/admin/oauth/bot")
    CHANNEL_REDIRECT_URI = os.getenv("CHANNEL_REDIRECT_URI", f"{ADMIN_BASE_URL}/admin/oauth/channel")
    PUBLIC_CHANNEL_REDIRECT_URI = os.getenv("PUBLIC_CHANNEL_REDIRECT_URI", f"{ADMIN_BASE_URL}/oauth/channel/connect")
    VIEWER_REDIRECT_URI = os.getenv("VIEWER_REDIRECT_URI", f"{PUBLIC_BASE_URL.rstrip('/')}/oauth/viewer/connect")
    # Staged only. Provider scopes must not change through deployment configuration.
    YOUTUBE_OPENID_ENABLED = False
    YOUTUBE_CLIENT_ID = os.getenv("YOUTUBE_CLIENT_ID")
    YOUTUBE_CLIENT_SECRET = os.getenv("YOUTUBE_CLIENT_SECRET")
    YOUTUBE_REDIRECT_URI = os.getenv("YOUTUBE_REDIRECT_URI", f"{DASHBOARD_BASE_URL}/oauth/youtube/connect")
    YOUTUBE_DISCOVERY_BUDGET_PATH = os.getenv("YOUTUBE_DISCOVERY_BUDGET_PATH", "").strip()
    YOUTUBE_CHAT_DISCOVERY_SECONDS = max(15, int(os.getenv("YOUTUBE_CHAT_DISCOVERY_SECONDS", "30")))

    @property
    def YOUTUBE_CONFIGURED(self) -> bool:
        return bool(self.YOUTUBE_CLIENT_ID and self.YOUTUBE_CLIENT_SECRET and self.YOUTUBE_REDIRECT_URI)

    BOT_SCOPES = " ".join(dict.fromkeys(f"{os.getenv('BOT_SCOPES') or DEFAULT_BOT_SCOPES} moderator:manage:announcements moderator:read:chatters".split()))

    CHANNEL_SCOPES = " ".join(dict.fromkeys(f"{os.getenv('CHANNEL_SCOPES') or DEFAULT_CHANNEL_SCOPES} user:read:chat user:write:chat user:read:emotes user:read:follows moderator:read:followers channel:manage:broadcast channel:edit:commercial channel:manage:ads channel:manage:vips channel:manage:moderators channel:manage:raids channel:manage:polls moderator:manage:automod moderator:manage:chat_messages moderator:manage:chat_settings moderator:manage:warnings channel:manage:clips channel:manage:predictions channel:manage:guest_star moderator:read:guest_star".split()))

    IGNORED_USERS = {
        user.strip().lower()
        for user in os.getenv("IGNORED_USERS", "").split(",")
        if user.strip()
    }

    BOT_DETECTION_MODE = os.getenv("BOT_DETECTION_MODE", "learning").strip().lower()


settings = Settings()

if not settings.SESSION_SECRET:
    raise ValueError("SESSION_SECRET must be configured in .env.")

if settings.ADMIN_SESSION_MAX_AGE_SECONDS <= 0:
    raise ValueError("ADMIN_SESSION_MAX_AGE_SECONDS must be greater than zero.")

if settings.CHANNEL_SESSION_MAX_AGE_SECONDS <= 0:
    raise ValueError("CHANNEL_SESSION_MAX_AGE_SECONDS must be greater than zero.")

if settings.BOT_DETECTION_MODE not in VALID_BOT_DETECTION_MODES:
    raise ValueError("BOT_DETECTION_MODE must be learning, shadow, or active.")

if settings.ENVIRONMENT not in VALID_ENVIRONMENTS:
    raise ValueError("ENVIRONMENT must be local, uat, or production.")

if settings.ENVIRONMENT in {"uat", "production"} and not settings.SESSION_HTTPS_ONLY:
    raise ValueError("SESSION_HTTPS_ONLY must be true in UAT and production.")
