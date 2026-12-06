async def migrate(connection):
    await connection.execute("CREATE TABLE mimic_channels (broadcaster_id TEXT PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES raid_boss_events(id))")
    await connection.execute("CREATE TABLE mimic_gifts (broadcaster_id TEXT, user_id TEXT, PRIMARY KEY(broadcaster_id,user_id))")
    await connection.execute("CREATE UNIQUE INDEX one_holiday_mimic ON raid_boss_events(boss_tier) WHERE boss_tier='mimic'")
