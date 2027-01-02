"""Private, prospective stream/day aggregates. No historical backfill."""


async def migrate(connection):
    await connection.execute("""
        CREATE TABLE stream_samples (
            broadcaster_id TEXT NOT NULL,
            day TEXT NOT NULL,
            stream_id TEXT NOT NULL,
            last_seen INTEGER NOT NULL,
            samples INTEGER NOT NULL,
            viewer_sum INTEGER NOT NULL,
            peak INTEGER NOT NULL,
            covered_seconds INTEGER NOT NULL,
            PRIMARY KEY (broadcaster_id, day, stream_id)
        ) WITHOUT ROWID
    """)
