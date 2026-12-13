async def migrate(connection):
    await connection.execute("""
        CREATE TABLE stream_start_posts (
            broadcaster_id TEXT NOT NULL,
            stream_id TEXT NOT NULL,
            PRIMARY KEY (broadcaster_id, stream_id)
        )
    """)
