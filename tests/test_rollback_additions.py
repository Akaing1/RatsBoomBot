import asqlite
import pytest

from storage import migration_runner
from storage.migrations import MIGRATIONS


@pytest.mark.asyncio
async def test_uat_rollback_only_accepts_known_additive_prefixes(tmp_path, monkeypatch):
    monkeypatch.setattr(migration_runner, "MIGRATIONS", MIGRATIONS[:106])
    async with asqlite.create_pool(str(tmp_path / "rollback.db")) as db:
        await migration_runner.run_migrations(db)
        monkeypatch.setenv("ENVIRONMENT", "uat")
        for version, name, ddl in [
            (107, "youtube_identity", [
                "ALTER TABLE youtube_chat_connections ADD COLUMN google_subject_key TEXT",
                "ALTER TABLE youtube_chat_connections ADD COLUMN google_client_id TEXT"]),
            (108, "recap_channel_chat", [
                "CREATE INDEX recap_channel_chat ON recap_daily (broadcaster_id, day, user_id, messages) WHERE messages > 0"]),
            (109, "owner_activity", [
                "CREATE INDEX owner_streams ON recap_streams(broadcaster_id, first_seen)",
                "CREATE INDEX owner_categories ON recap_categories(broadcaster_id, interval_started_at, category)",
                "CREATE INDEX owner_commands ON recap_counts(broadcaster_id, year, amount) WHERE kind='command'"]),
        ]:
            async with db.acquire() as conn:
                await conn.execute("INSERT INTO schema_migrations(version,name) VALUES (?,?)", (version, name))
                await conn.commit()
            with pytest.raises(ValueError, match="unknown"):
                await migration_runner.run_migrations(db)
            async with db.acquire() as conn:
                for sql in ddl:
                    await conn.execute(sql)
                await conn.commit()
            await migration_runner.run_migrations(db)
            with monkeypatch.context() as production:
                production.setenv("ENVIRONMENT", "production")
                with pytest.raises(ValueError, match="unknown"):
                    await migration_runner.run_migrations(db)
        async with db.acquire() as conn:
            await conn.execute("UPDATE schema_migrations SET name='unrelated' WHERE version=109")
            await conn.commit()
        with pytest.raises(ValueError, match="unknown"):
            await migration_runner.run_migrations(db)
        async with db.acquire() as conn:
            await conn.execute("UPDATE schema_migrations SET name='owner_activity' WHERE version=109")
            await conn.execute("""INSERT INTO youtube_chat_connections
                (broadcaster_id, youtube_channel_id, youtube_channel_title, access_token, refresh_token,
                 expires_at, google_subject_key)
                VALUES ('owner', 'test', 'Test', 'fixture', 'fixture', '2099-01-01', 'verified')""")
            await conn.commit()
        with pytest.raises(ValueError, match="unknown"):
            await migration_runner.run_migrations(db)
