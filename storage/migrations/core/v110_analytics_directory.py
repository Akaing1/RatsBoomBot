"""No existing broadcaster is enrolled. Revocations invalidate old form generations."""


async def migrate(connection):
    await connection.execute("""
        CREATE TABLE analytics_visibility (
            owner TEXT PRIMARY KEY NOT NULL,
            revision TEXT UNIQUE NOT NULL,
            listed INTEGER NOT NULL DEFAULT 0 CHECK(listed IN (0,1))
        ) WITHOUT ROWID
    """)
    await connection.execute("""
        CREATE INDEX analytics_listed ON analytics_visibility(revision) WHERE listed=1
    """)
    await connection.execute("""
        CREATE TABLE analytics_favorites (
            viewer TEXT NOT NULL, target TEXT NOT NULL CHECK(target<>viewer),
            revision TEXT NOT NULL, PRIMARY KEY(viewer,target)
        ) WITHOUT ROWID
    """)
    await connection.execute("CREATE INDEX analytics_saved_page ON analytics_favorites(viewer,revision,target)")
    await connection.execute("CREATE INDEX analytics_saved_target ON analytics_favorites(target)")
    await connection.execute("""
        CREATE TRIGGER analytics_unlist AFTER UPDATE OF listed ON analytics_visibility WHEN NEW.listed=0
        BEGIN DELETE FROM analytics_favorites WHERE target=OLD.owner; END
    """)
    # Invalidate even a first-time consent form. No listing record is required.
    await connection.execute("ALTER TABLE viewer_sessions ADD COLUMN directory_epoch INTEGER NOT NULL DEFAULT 0")
    await connection.execute("CREATE INDEX analytics_session_owner ON viewer_sessions(user_id)")
    for name, event, key in (
        ("disconnect", "DELETE ON tokens", "user_id"),
        ("removed", "DELETE ON streamer_setup", "broadcaster_id"),
        ("unfinished", "UPDATE OF status ON streamer_setup WHEN NEW.status <> 'finished'", "broadcaster_id"),
    ):
        await connection.execute(f"""
            CREATE TRIGGER analytics_{name} AFTER {event}
            BEGIN
                UPDATE viewer_sessions SET directory_epoch=directory_epoch+1 WHERE user_id=OLD.{key};
                UPDATE analytics_visibility SET listed=0, revision=lower(hex(randomblob(16)))
                    WHERE owner=OLD.{key};
                DELETE FROM analytics_favorites WHERE viewer=OLD.{key} OR target=OLD.{key};
            END
        """)
