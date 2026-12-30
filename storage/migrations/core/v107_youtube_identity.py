"""Existing links remain unverified until fresh consent."""


async def migrate(connection):
    await connection.execute("ALTER TABLE youtube_chat_connections ADD COLUMN google_subject_key TEXT")
    await connection.execute("ALTER TABLE youtube_chat_connections ADD COLUMN google_client_id TEXT")
