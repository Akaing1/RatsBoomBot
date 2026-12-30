from datetime import date

import asqlite
import pytest

from storage.migration_runner import run_migrations
from test_public_chatter_profiles import FakeChatterStats
from test_viewer_result_isolation import browser, sign_in
from web.viewer import routers as viewer
from web.viewer.activity import DAILY_MESSAGES, viewer_activity


async def test_activity_bounds_and_index(tmp_path):
    async with asqlite.create_pool(str(tmp_path / "days.db")) as db:
        profile = {"identity": {"user_id": "1"}}
        today = date(2026, 1, 4)  # Sunday, 112 days including today.
        assert await viewer_activity(db, profile, "1", today=today) is None
        await run_migrations(db)
        async with db.acquire() as conn:
            await conn.executemany("INSERT INTO recap_daily(user_id, day, broadcaster_id, messages) VALUES (?,?,?,?)", [
                ("1", "2025-09-14", "a", 100), ("1", "2025-09-15", "a", 2),
                ("1", "2026-01-04", "b", 4), ("1", "2026-01-04", "a", 1),
                ("1", "2026-01-05", "a", 100), ("2", "2026-01-04", "a", 100),
                ("1", "2026-01-03", "a", 0), ("1", "2026-01-04", "", 100),
            ])
            for channel in (None, "a"):
                plan = await conn.fetchall("EXPLAIN QUERY PLAN " + DAILY_MESSAGES,
                                           ("1", "2025-09-15", "2026-01-04", channel, channel))
                assert any("SEARCH recap_daily" in row[3] and "user_id=? AND day>? AND day<?" in row[3] for row in plan)
                assert not any("SCAN " in row[3] or "TEMP B-TREE" in row[3] for row in plan)
        assert await viewer_activity(db, profile, "2", today=today) is None
        assert await viewer_activity(db, profile, "1", today=today) == {
            "start": "2025-09-15", "today": "2026-01-04", "counts": {"2025-09-15": 2, "2026-01-04": 5}}
        profile["channel"] = {"id": "a"}
        assert (await viewer_activity(db, profile, "1", today=today))["counts"]["2026-01-04"] == 1
        assert (await viewer_activity(db, profile, "1", today=date(2026, 1, 5)))["start"] == "2025-09-22"


async def test_verified_profile_activity_only(browser, monkeypatch):
    services = viewer.get_bot().services
    services.db = viewer.get_db()
    async with services.db.acquire() as db:
        await db.execute("""INSERT INTO recap_daily(user_id, day, broadcaster_id, messages)
                            VALUES ('user-1', date('now'), 'channel-1', 3), ('user-1', date('now'), 'other', 8) ON CONFLICT DO UPDATE SET messages=excluded.messages""")

    async def global_profile(value):
        return await FakeChatterStats().get_global_profile("alice")

    services.chatter_stats.get_global_profile = global_profile
    contexts = []
    render = viewer.templates.TemplateResponse

    def capture(*args, **kwargs):
        contexts.append(kwargs["context"])
        return render(*args, **kwargs)

    monkeypatch.setattr(viewer.templates, "TemplateResponse", capture)
    paths = ["/chatters/alice", "/chatters/alice/channels/testchannel"]
    for path in paths:
        assert (await browser.get(path)).status_code == 200
        assert contexts[-1]["viewer_activity"] is None
    await sign_in(browser, "bob")
    for path in paths:
        assert (await browser.get(path)).status_code == 200
        assert contexts[-1]["viewer_activity"] is None
    await sign_in(browser, "alice")
    for path, total in zip(["/me", *paths], [11, 11, 3]):
        response = await browser.get(path)
        assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
        assert list(contexts[-1]["viewer_activity"]["counts"].values()) == [total]
    async with services.db.acquire() as db:
        await db.execute("UPDATE viewer_sessions SET expires_at=0")
    assert (await browser.get("/me")).status_code == 303
    for path in paths:
        assert (await browser.get(path)).status_code == 200
        assert contexts[-1]["viewer_activity"] is None


@pytest.mark.parametrize("path", ["/me", "/chatters/alice", "/chatters/alice/channels/testchannel"])
async def test_expiry_during_activity_read(browser, monkeypatch, path):
    services = viewer.get_bot().services
    services.db = viewer.get_db()

    async def global_profile(value):
        return await FakeChatterStats().get_global_profile("alice")

    async def expire(*args):
        async with services.db.acquire() as db:
            await db.execute("UPDATE viewer_sessions SET expires_at=0")
        return await viewer_activity(*args)

    services.chatter_stats.get_global_profile = global_profile
    await sign_in(browser, "alice")
    monkeypatch.setattr(viewer, "viewer_activity", expire)
    response = await browser.get(path)
    assert response.status_code == 401
    assert "data-chat-days" not in response.text
