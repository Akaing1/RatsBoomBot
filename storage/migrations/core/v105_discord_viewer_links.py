async def migrate(connection):
    await connection.execute("""
        CREATE TABLE discord_viewer_links (
            user_id TEXT PRIMARY KEY NOT NULL,
            discord_id TEXT UNIQUE NOT NULL,
            username TEXT NOT NULL,
            generation TEXT NOT NULL DEFAULT (lower(hex(randomblob(16)))),
            linked_at INTEGER NOT NULL DEFAULT (unixepoch())
        )
    """)
    await connection.execute("""
        CREATE TABLE discord_viewer_attempts (
            user_id TEXT PRIMARY KEY NOT NULL,
            session_hash TEXT NOT NULL REFERENCES viewer_sessions(token_hash) ON DELETE CASCADE,
            state_hash TEXT,
            confirmation TEXT,
            discord_id TEXT,
            username TEXT,
            expires INTEGER NOT NULL
        )
    """)
    await connection.execute("CREATE INDEX discord_viewer_expiry ON discord_viewer_attempts(expires)")
