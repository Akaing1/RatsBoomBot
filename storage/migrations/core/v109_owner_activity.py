"""Owner and reporting-window indexes for existing observations."""


async def migrate(connection):
    await connection.execute("CREATE INDEX owner_streams ON recap_streams(broadcaster_id, first_seen)")
    await connection.execute("CREATE INDEX owner_categories ON recap_categories(broadcaster_id, interval_started_at, category)")
    await connection.execute("""CREATE INDEX owner_commands ON recap_counts(broadcaster_id, year, amount)
                              WHERE kind='command'""")
