"""Keep per-channel command revisions independent of deletions and renames."""


async def migrate(connection):
    await connection.execute("""
        CREATE TABLE custom_command_revisions (
            broadcaster_id TEXT PRIMARY KEY,
            last_revision INTEGER NOT NULL CHECK(last_revision > 0)
        )
    """)
    # Deleted commands leave no history. Start above legacy per-name revisions.
    await connection.execute("""
        INSERT INTO custom_command_revisions (broadcaster_id, last_revision)
        SELECT broadcaster_id, MAX(MAX(revision), ?) FROM custom_commands GROUP BY broadcaster_id
    """, ((1 << 32) - 1,))
