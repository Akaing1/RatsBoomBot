async def migrate(connection):
    await connection.execute("""
        CREATE TABLE raid_favorites (
            broadcaster_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            saved INTEGER NOT NULL,
            PRIMARY KEY (broadcaster_id, user_id)
        )
    """)
