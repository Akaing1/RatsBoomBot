async def migrate(connection):
    await connection.execute("""
        CREATE TABLE discord_stream_posts (
            broadcaster_id TEXT NOT NULL,
            stream_id TEXT NOT NULL,
            guild_id TEXT NOT NULL,
            channel_id TEXT NOT NULL,
            message_id TEXT,
            PRIMARY KEY (broadcaster_id, stream_id, guild_id, channel_id)
        )
    """)
