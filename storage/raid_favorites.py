from storage.transactions import immediate_transaction


async def read_favorites(connection, channel_id):
    rows = await connection.fetchall("""
        SELECT user_id FROM raid_favorites WHERE broadcaster_id = ? AND saved = 1 ORDER BY user_id
    """, (channel_id,))
    return [row["user_id"] for row in rows]


async def get_raid_favorites(db, channel_id):
    async with db.acquire() as connection:
        return await read_favorites(connection, channel_id)


async def update_raid_favorites(db, channel_id, ids, *, saved=True, replace=False, legacy=False):
    ids = tuple(ids)
    async with db.acquire() as connection:
        async with immediate_transaction(connection):
            if replace:
                keep = f" AND user_id NOT IN ({','.join('?' for _ in ids)})" if ids else ""
                await connection.execute(
                    "UPDATE raid_favorites SET saved = 0 WHERE broadcaster_id = ? AND saved = 1" + keep,
                    (channel_id, *ids),
                )
            if ids:
                conflict = "DO NOTHING" if legacy else "DO UPDATE SET saved = excluded.saved WHERE raid_favorites.saved != excluded.saved"
                await connection.executemany(f"""
                    INSERT INTO raid_favorites (broadcaster_id, user_id, saved) VALUES (?, ?, ?)
                    ON CONFLICT (broadcaster_id, user_id) {conflict}
                """, [(channel_id, user_id, saved) for user_id in ids])
            favorites = await read_favorites(connection, channel_id)
            if len(favorites) > 100:
                raise ValueError("You can save up to 100 raid favorites.")
            return favorites
