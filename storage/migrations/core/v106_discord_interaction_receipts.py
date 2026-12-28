async def migrate(connection):
    await connection.execute("ALTER TABLE discord_destinations ADD COLUMN commands_revision INTEGER NOT NULL DEFAULT 0")
    await connection.execute("""
        CREATE TABLE discord_interaction_receipts (
            interaction_id TEXT PRIMARY KEY NOT NULL,
            expires INTEGER NOT NULL
        )
    """)
    await connection.execute("CREATE INDEX discord_interaction_expiry ON discord_interaction_receipts(expires)")
    # A webhook grant alone is not consent for private profile commands.
    await connection.execute("""
        CREATE TABLE discord_interaction_destinations (
            destination_id INTEGER PRIMARY KEY REFERENCES discord_destinations(id) ON DELETE CASCADE
        )
    """)
