import logging
from dataclasses import dataclass

from twitchio.exceptions import HTTPException, MessageRejectedError

from storage.database import store_token
from storage.transactions import immediate_transaction

LOGGER = logging.getLogger("RatBoomBot")


@dataclass(frozen=True)
class ChatIdentityState:
    broadcaster_id: str
    premium_enabled: bool = False
    bot_user_id: str | None = None
    bot_login: str | None = None
    bot_display_name: str | None = None
    connected_at: str | None = None
    token_available: bool = False

    @property
    def connected(self) -> bool:
        return self.premium_enabled and self.bot_user_id is not None and self.token_available


class ChatIdentityService:

    def __init__(self, bot, db):
        self.bot = bot
        self.db = db
        self.identities: dict[str, ChatIdentityState] = {}

    async def setup(self) -> None:
        async with self.db.acquire() as connection:
            rows = await connection.fetchall(
                """
                SELECT identities.broadcaster_id, identities.premium_enabled, identities.bot_user_id,
                       identities.bot_login, identities.bot_display_name, identities.connected_at,
                       CASE WHEN tokens.user_id IS NULL THEN 0 ELSE 1 END AS token_available
                FROM channel_chat_identities AS identities
                LEFT JOIN tokens ON tokens.user_id = identities.bot_user_id
                """
            )

        self.identities = {
            str(row["broadcaster_id"]): ChatIdentityState(
                broadcaster_id=str(row["broadcaster_id"]),
                premium_enabled=bool(row["premium_enabled"]),
                bot_user_id=str(row["bot_user_id"]) if row["bot_user_id"] else None,
                bot_login=row["bot_login"],
                bot_display_name=row["bot_display_name"],
                connected_at=row["connected_at"],
                token_available=bool(row["token_available"])
            )
            for row in rows
        }
        LOGGER.info("[ChatIdentity] Loaded premium chat identity settings for %d channel(s).", len(self.identities))

    def get_state(self, broadcaster_id: str) -> ChatIdentityState:
        broadcaster_id = str(broadcaster_id)
        return self.identities.get(broadcaster_id, ChatIdentityState(broadcaster_id=broadcaster_id))

    def is_custom_bot(self, user_id: str) -> bool:
        user_id = str(user_id)
        return any(state.bot_user_id == user_id for state in self.identities.values())

    def custom_bot_broadcaster_id(self, user_id: str) -> str | None:
        user_id = str(user_id)
        state = next((state for state in self.identities.values() if state.bot_user_id == user_id), None)
        return state.broadcaster_id if state is not None else None

    async def set_premium_enabled(self, broadcaster_id: str, enabled: bool) -> ChatIdentityState:
        broadcaster_id = str(broadcaster_id)

        async with self.db.acquire() as connection:
            await connection.execute(
                """
                INSERT INTO channel_chat_identities (broadcaster_id, premium_enabled, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(broadcaster_id) DO UPDATE SET
                    premium_enabled = excluded.premium_enabled,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (broadcaster_id, int(enabled))
            )

        await self.setup()
        LOGGER.info("[ChatIdentity] Premium custom identity %s for broadcaster %s.", "enabled" if enabled else "disabled", broadcaster_id)
        return self.get_state(broadcaster_id)

    async def _retire_unused_token(self, connection, user_id: str | None) -> bool:
        if not user_id or user_id == str(self.bot.bot_id):
            return False
        if await connection.fetchone("SELECT 1 FROM channel_chat_identities WHERE bot_user_id = ?", (user_id,)):
            return False
        await connection.execute("DELETE FROM tokens WHERE user_id = ?", (user_id,))
        return True

    async def connect(self, broadcaster_id: str, user_id: str, login: str, display_name: str,
                      *, credentials: tuple[str, str] | None = None) -> ChatIdentityState:
        broadcaster_id = str(broadcaster_id)
        user_id = str(user_id)
        if user_id in {broadcaster_id, str(self.bot.bot_id)}:
            raise ValueError("Choose a dedicated Twitch bot account, not the broadcaster or RatsBoomBot account.")

        # A token without an assignment would be loaded as a broadcaster on restart.
        async with self.db.acquire() as connection, immediate_transaction(connection):
            row = await connection.fetchone(
                "SELECT bot_user_id FROM channel_chat_identities WHERE broadcaster_id = ? AND premium_enabled = 1",
                (broadcaster_id,),
            )
            if row is None:
                raise ValueError("Premium custom identity access is not enabled for this channel.")
            previous = row["bot_user_id"]
            if credentials is not None:
                await store_token(connection, user_id, *credentials)
            await connection.execute(
                """
                UPDATE channel_chat_identities
                SET bot_user_id = ?, bot_login = ?, bot_display_name = ?, connected_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE broadcaster_id = ?
                """,
                (user_id, login.lower(), display_name, broadcaster_id),
            )
            retired = await self._retire_unused_token(connection, previous)

        if retired:
            await self.bot.remove_token(previous)
        await self.setup()
        LOGGER.info("[ChatIdentity] Connected custom bot %s (%s) to broadcaster %s.", login, user_id, broadcaster_id)
        return self.get_state(broadcaster_id)

    async def disconnect(self, broadcaster_id: str, *, remove_channel: bool = False) -> str | None:
        broadcaster_id = str(broadcaster_id)
        async with self.db.acquire() as connection, immediate_transaction(connection):
            row = await connection.fetchone(
                "SELECT bot_user_id FROM channel_chat_identities WHERE broadcaster_id = ?", (broadcaster_id,)
            )
            previous = row["bot_user_id"] if row else None
            if remove_channel:
                await connection.execute("DELETE FROM channel_chat_identities WHERE broadcaster_id = ?", (broadcaster_id,))
                await connection.execute("DELETE FROM tokens WHERE user_id = ?", (broadcaster_id,))
            else:
                await connection.execute(
                    """
                    UPDATE channel_chat_identities
                    SET bot_user_id = NULL, bot_login = NULL, bot_display_name = NULL, connected_at = NULL, updated_at = CURRENT_TIMESTAMP
                    WHERE broadcaster_id = ?
                    """,
                    (broadcaster_id,),
                )
            retired = await self._retire_unused_token(connection, previous)

        if retired:
            await self.bot.remove_token(previous)
        if remove_channel:
            await self.bot.remove_token(broadcaster_id)
        await self.setup()
        LOGGER.info("[ChatIdentity] Disconnected custom bot from broadcaster %s.", broadcaster_id)
        return previous

    async def remove_channel(self, broadcaster_id: str) -> str | None:
        return await self.disconnect(broadcaster_id, remove_channel=True)

    def sender_id(self, broadcaster_id: str) -> str:
        state = self.get_state(broadcaster_id)
        return state.bot_user_id if state.connected and state.bot_user_id else str(self.bot.bot_id)

    async def send_message(self, broadcaster, message: str, *, reply_to_message_id: str | None = None, me: bool = False):
        broadcaster_id = str(broadcaster.id)
        sender_id = self.sender_id(broadcaster_id)
        content = (f"/me {message}" if me else message).strip()

        try:
            return await broadcaster.send_message(sender=sender_id, message=content, reply_to_message_id=reply_to_message_id)
        except Exception as error:
            # Twitch chat limits and moderation drops apply to this delivery;
            # changing sender is not a recovery for an expected rejection.
            if isinstance(error, MessageRejectedError) or isinstance(error, HTTPException) and error.status == 429:
                raise
            if sender_id == str(self.bot.bot_id):
                raise

            LOGGER.exception("[ChatIdentity] Custom bot message failed for broadcaster %s; falling back to RatsBoomBot.", broadcaster_id, extra={"broadcaster_id": broadcaster_id, "category": "CHAT_IDENTITY"})
            return await broadcaster.send_message(sender=self.bot.bot_id, message=content, reply_to_message_id=reply_to_message_id)

    async def send_announcement(self, broadcaster, message: str, color: str | None = None) -> None:
        broadcaster_id = str(broadcaster.id)
        sender_id = self.sender_id(broadcaster_id)

        try:
            await broadcaster.send_announcement(moderator=sender_id, message=message, color=color)
        except Exception:
            if sender_id == str(self.bot.bot_id):
                raise

            LOGGER.exception("[ChatIdentity] Custom bot announcement failed for broadcaster %s; falling back to RatsBoomBot.", broadcaster_id, extra={"broadcaster_id": broadcaster_id, "category": "CHAT_IDENTITY"})
            await broadcaster.send_announcement(moderator=self.bot.bot_id, message=message, color=color)
