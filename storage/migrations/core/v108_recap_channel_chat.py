"""Bound private chat reporting to one broadcaster and a UTC day range."""


async def migrate(connection):
    await connection.execute("""
        CREATE INDEX recap_channel_chat ON recap_daily (broadcaster_id, day, user_id, messages)
        WHERE messages > 0
    """)
