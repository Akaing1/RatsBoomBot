async def migrate(connection):
    await connection.execute("""
        CREATE TABLE discord_interaction_receipts (
            interaction_id TEXT PRIMARY KEY NOT NULL,
            expires INTEGER NOT NULL
        )
    """)
    await connection.execute("CREATE INDEX discord_interaction_expiry ON discord_interaction_receipts(expires)")
