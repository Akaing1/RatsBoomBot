"""Keep legacy announcements unconfirmed until an admin checks Discord."""


async def migrate(connection):
    await connection.execute("ALTER TABLE patch_notes ADD COLUMN discord_status TEXT")
    await connection.execute("ALTER TABLE patch_notes ADD COLUMN discord_attempt_at TEXT")
