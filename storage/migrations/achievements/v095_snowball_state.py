async def migrate(connection):
    await connection.execute("""
        CREATE TABLE snowball_state_2026 (
            channel TEXT NOT NULL, user_id TEXT NOT NULL,
            layers INTEGER NOT NULL DEFAULT 0 CHECK(layers BETWEEN 0 AND 5),
            roll_ready REAL NOT NULL DEFAULT 0, warned INTEGER NOT NULL DEFAULT 0,
            throw_ready REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(channel,user_id)
        )
    """)
