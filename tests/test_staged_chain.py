"""Released v19 → private draft. Roll back each interrupted migration independently."""
import asyncio

import asqlite
import pytest

from storage import migration_runner
from storage.migrations import MIGRATIONS, Migration


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [108, 109, 110, 111])
async def test_staged_upgrade_interrupted_after_ddl(tmp_path, monkeypatch, version):
    step = MIGRATIONS[version - 1]

    async def interrupted(conn):
        await step.run(conn)
        raise asyncio.CancelledError()

    async with asqlite.create_pool(str(tmp_path / "staged.db")) as db:
        monkeypatch.setattr(migration_runner, "MIGRATIONS", MIGRATIONS[:107])
        await migration_runner.run_migrations(db)
        async with db.acquire() as conn:
            await conn.execute("""INSERT INTO youtube_upload_inbox
                (broadcaster_id,channel_id,video_id,completed) VALUES ('1','a','v',1)""")
            await conn.commit()
        monkeypatch.setattr(migration_runner, "MIGRATIONS", MIGRATIONS[:version-1] + (
            Migration(version, step.name, interrupted),))
        with pytest.raises(asyncio.CancelledError):
            await migration_runner.run_migrations(db)
        async with db.acquire() as conn:
            assert await migration_runner.get_applied_versions(conn) == set(range(1, version))
        monkeypatch.setattr(migration_runner, "MIGRATIONS", MIGRATIONS[:max(109,version)])
        await migration_runner.run_migrations(db)
        await migration_runner.run_migrations(db)
        async with db.acquire() as conn:
            assert await migration_runner.get_applied_versions(conn) == set(range(1, max(109,version)+1))
            assert (await conn.fetchone("SELECT completed FROM youtube_upload_inbox"))[0] == 1
            for table in ("analytics_visibility", "analytics_favorites"):
                assert bool(await conn.fetchone("SELECT 1 FROM sqlite_master WHERE name=?", (table,))) == (version >= 110)
            assert bool(await conn.fetchone("SELECT 1 FROM sqlite_master WHERE name='stream_samples'")) == (version >= 111)
            assert (await conn.fetchone("PRAGMA integrity_check"))[0] == "ok"
