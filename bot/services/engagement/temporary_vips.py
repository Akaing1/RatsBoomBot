"""One temporary grant per account and channel. The redemption stream is a bonus."""
import asyncio
import logging

from storage.transactions import immediate_transaction

LOGGER = logging.getLogger("RatBoomBot")
DURATION = 10


class TemporaryVIPs:
    def __init__(self, bot, db):
        self.bot = bot
        self.db = db
        self.locks = {}

    def lock(self, channel):
        return self.locks.setdefault(channel, asyncio.Lock())

    async def reserve(self, channel, user, stream, redemption):
        async with self.db.acquire() as conn, immediate_transaction(conn):
            if redemption:
                claimed = await conn.fetchone("""
                    INSERT OR IGNORE INTO vip_redemption_receipts VALUES (?, ?) RETURNING redemption_id
                """, (channel, redemption))
                if not claimed:
                    return False
            await conn.execute("DELETE FROM temporary_vip_streams WHERE broadcaster_id=? AND user_id=?", (channel, user))
            await conn.execute("""
                INSERT OR REPLACE INTO temporary_vips VALUES (?, ?, ?, ?, 'pending')
            """, (channel, user, redemption, stream))
            return True

    async def forget(self, channel, user):
        async with self.db.acquire() as conn, immediate_transaction(conn):
            for table in ('temporary_vip_streams', 'temporary_vips'):
                await conn.execute(f"DELETE FROM {table} WHERE broadcaster_id=? AND user_id=?", (channel, user))

    async def activate(self, channel, user):
        async with self.db.acquire() as conn:
            await conn.execute("UPDATE temporary_vips SET state='active' WHERE broadcaster_id=? AND user_id=?", (channel, user))

    async def full_message(self, channel, username):
        message = f"@{username}, there are no VIP slots left in this channel."
        if self.db is None:
            return message
        async with self.db.acquire() as conn:
            row = await conn.fetchone("""
                SELECT MAX(used) AS furthest FROM (
                    SELECT COUNT(s.stream_id) AS used FROM temporary_vips v
                    LEFT JOIN temporary_vip_streams s USING (broadcaster_id, user_id)
                    WHERE v.broadcaster_id=? AND v.state='active' GROUP BY v.user_id
                )
            """, (channel,))
        if row['furthest'] is None:
            return message
        remaining = DURATION - row['furthest']
        if remaining <= 0:
            return message + " The next temporary slot is due to open at the end of this stream."
        unit = "stream" if remaining == 1 else "streams"
        return message + f" The next temporary slot is due to open after {remaining} more {unit} following this one."

    async def stream_changed(self, channel, stream, *, ended=False):
        async with self.lock(channel):
            async with self.db.acquire() as conn:
                pending = await conn.fetchall("""
                    SELECT user_id FROM temporary_vips WHERE broadcaster_id=? AND state='pending'
                """, (channel,))
            for row in pending:
                user = row['user_id']
                try:
                    broadcaster = self.bot.create_partialuser(channel)
                    async for vip in broadcaster.fetch_vips(user_ids=[user], max_results=1):
                        if str(vip.id) == user:
                            await self.activate(channel, user)
                            break
                    else:
                        await self.forget(channel, user)
                except Exception:
                    LOGGER.exception("Could not reconcile pending VIP %s in %s", user, channel)

            async with self.db.acquire() as conn, immediate_transaction(conn):
                # A different live ID also closes a stream whose offline event was missed.
                if not ended:
                    await conn.execute("""
                        UPDATE temporary_vip_streams SET completed=1 WHERE broadcaster_id=? AND stream_id<>?
                    """, (channel, stream))
                await conn.execute("""
                    INSERT OR IGNORE INTO temporary_vip_streams (broadcaster_id, user_id, stream_id)
                    SELECT broadcaster_id, user_id, ? FROM temporary_vips
                    WHERE broadcaster_id=? AND grant_stream<>? AND state='active'
                """, (stream, channel, stream))
                if ended:
                    await conn.execute("""
                        UPDATE temporary_vip_streams SET completed=1 WHERE broadcaster_id=? AND stream_id=?
                    """, (channel, stream))
                await conn.execute("""
                    UPDATE temporary_vips SET state='expired' WHERE broadcaster_id=? AND state='active'
                    AND user_id IN (SELECT user_id FROM temporary_vip_streams
                        WHERE broadcaster_id=? AND completed=1 GROUP BY user_id HAVING COUNT(*)>=?)
                """, (channel, channel, DURATION))
                expired = await conn.fetchall("""
                    SELECT user_id FROM temporary_vips WHERE broadcaster_id=? AND state='expired'
                """, (channel,))
            for row in expired:
                user = row['user_id']
                try:
                    broadcaster = self.bot.create_partialuser(channel)
                    async for vip in broadcaster.fetch_vips(user_ids=[user], max_results=1):
                        if str(vip.id) == user:
                            await broadcaster.remove_vip(user=user)
                            break
                    await self.forget(channel, user)
                except Exception:
                    LOGGER.exception("Retrying VIP expiry for %s in %s at the next stream boundary", user, channel)
