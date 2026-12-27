async def migrate(connection):
    await connection.execute("""
        CREATE TABLE discord_destinations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            broadcaster_id TEXT NOT NULL,
            guild_id TEXT NOT NULL,
            channel_id TEXT NOT NULL,
            webhook_id TEXT UNIQUE NOT NULL,
            credential BLOB NOT NULL,
            events TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 0,
            revoking INTEGER NOT NULL DEFAULT 0,
            UNIQUE (broadcaster_id, guild_id, channel_id)
        )
    """)
    await connection.execute("""
        CREATE TABLE discord_oauth_states (
            digest TEXT PRIMARY KEY,
            broadcaster_id TEXT NOT NULL,
            expires INTEGER NOT NULL
        )
    """)
