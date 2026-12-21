async def migrate(connection):
    await connection.execute("""
        CREATE TABLE temporary_vips (
            broadcaster_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            redemption_id TEXT,
            grant_stream TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('pending', 'active', 'expired')),
            PRIMARY KEY (broadcaster_id, user_id)
        )
    """)
    await connection.execute("""
        CREATE TABLE temporary_vip_streams (
            broadcaster_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            stream_id TEXT NOT NULL,
            completed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (broadcaster_id, user_id, stream_id)
        )
    """)
    await connection.execute("""
        CREATE TABLE vip_redemption_receipts (
            broadcaster_id TEXT NOT NULL,
            redemption_id TEXT NOT NULL,
            PRIMARY KEY (broadcaster_id, redemption_id)
        )
    """)
