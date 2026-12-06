RECENT_CATEGORY_LIMIT = 5


async def setup_stream_categories(db) -> None:
    async with db.acquire() as connection:
        await connection.execute("""
            CREATE TABLE IF NOT EXISTS streamed_categories (
                broadcaster_id TEXT NOT NULL,
                category_id TEXT NOT NULL,
                stream_id TEXT NOT NULL,
                category_name TEXT NOT NULL,
                last_seen_at REAL NOT NULL,
                PRIMARY KEY (broadcaster_id, category_id, stream_id)
            ) WITHOUT ROWID
        """)
        await connection.commit()


async def record_stream_category(db, broadcaster_id: str, stream_id: str, category_id: str,
                                 category_name: str, observed_at: float) -> None:
    async with db.acquire() as connection:
        await connection.execute("""
            INSERT INTO streamed_categories (broadcaster_id, category_id, stream_id, category_name, last_seen_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (broadcaster_id, category_id, stream_id) DO UPDATE SET
                category_name = excluded.category_name, last_seen_at = excluded.last_seen_at
            WHERE excluded.last_seen_at > streamed_categories.last_seen_at
        """, (broadcaster_id, category_id, stream_id, category_name, observed_at))


async def recent_stream_categories(db, broadcaster_id: str, *, limit: int | None = RECENT_CATEGORY_LIMIT) -> list[dict]:
    if db is None:
        return []
    async with db.acquire() as connection:
        # SQLite takes category_name from a row with the maximum last_seen_at in each group.
        rows = await connection.fetchall("""
            WITH latest_stream AS (
                SELECT stream_id FROM streamed_categories
                WHERE broadcaster_id = ?1
                ORDER BY last_seen_at DESC, stream_id DESC LIMIT 1
            )
            SELECT category_id AS id, category_name AS name, COUNT(*) AS stream_count,
                   MAX(last_seen_at) AS last_streamed_at,
                   SUM(stream_id = (SELECT stream_id FROM latest_stream)) > 0 AS in_latest_stream
            FROM streamed_categories
            WHERE broadcaster_id = ?1
            GROUP BY category_id
            ORDER BY last_streamed_at DESC, category_id
            LIMIT ?2
        """, (str(broadcaster_id), limit if limit is not None else -1))
    return [dict(row) for row in rows]
