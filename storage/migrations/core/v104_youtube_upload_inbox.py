"""Durable upload hints. No listener or worker registration."""

INBOX_SCHEMA = """
CREATE TABLE youtube_upload_inbox (
    broadcaster_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    video_id TEXT NOT NULL,
    binding TEXT,
    retry_until INTEGER,
    retry_at INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    completed INTEGER NOT NULL DEFAULT 0 CHECK (completed IN (0,1)),
    PRIMARY KEY (broadcaster_id, channel_id, video_id)
)
"""


async def migrate(connection):
    await connection.execute(INBOX_SCHEMA)
    await connection.execute("""
        CREATE INDEX youtube_upload_due ON youtube_upload_inbox(retry_at)
        WHERE completed=0 AND binding IS NOT NULL
    """)
