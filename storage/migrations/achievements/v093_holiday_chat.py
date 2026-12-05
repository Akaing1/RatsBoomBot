async def migrate(connection):
    await connection.execute("""
        INSERT INTO achievement_tiers VALUES ('snowball_2026',4,1), ('coal_2026',4,1)
    """)
    await connection.execute("""
        CREATE TABLE holiday_presents_2026 (
            broadcaster_id TEXT NOT NULL, user_id TEXT NOT NULL, day TEXT NOT NULL,
            amount INTEGER NOT NULL CHECK(amount BETWEEN 0 AND 500),
            PRIMARY KEY (broadcaster_id,user_id,day)
        )
    """)
    await connection.execute("""
        CREATE TABLE snowball_hits_2026 (user_id TEXT PRIMARY KEY, hits INTEGER NOT NULL)
    """)
