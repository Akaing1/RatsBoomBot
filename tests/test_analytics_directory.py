import asyncio
import re
from types import SimpleNamespace

import asqlite
import httpx
import pytest
from fastapi import Request

from storage import migration_runner
from storage.migrations import MIGRATIONS, Migration
from storage.viewer_sessions import create_viewer_session, revoke_viewer_session
from web.app import create_app
from web.channel.routers import community as hub
from web.viewer import routers as viewer

URL = hub.PATH


def fields(page):
    return {key: re.search(f'name="{key}" value="([^"]*)"', page.text)[1]
            for key in ("csrf", "binding", "revision")}


def listing(page):
    return re.search('name="listing" value="([^"]*)"', page.text)[1]


@pytest.fixture
async def site(tmp_path, monkeypatch):
    app = create_app()
    async with asqlite.create_pool(str(tmp_path / "test.db")) as db:
        await migration_runner.run_migrations(db)
        active = {str(i): SimpleNamespace(id=str(i), login=f"stream{i}") for i in range(1, 5)}
        services = SimpleNamespace(broadcasters=SimpleNamespace(get_broadcasters=active.copy))
        monkeypatch.setattr(hub, "get_bot", lambda: SimpleNamespace(services=services))
        for module in (hub, viewer):
            monkeypatch.setattr(module, "get_db", lambda: db)
        tokens = {key: await create_viewer_session(db, key) for key in active}
        async with db.acquire() as conn:
            for key in active:
                await conn.execute("INSERT INTO tokens VALUES (?, 'fake','fake')", (key,))
                await conn.execute("INSERT INTO streamer_setup(broadcaster_id,status) VALUES (?,?)",
                                   (key, "active" if key=="4" else "finished"))
            await conn.execute("""INSERT INTO recap_streams VALUES
                ('2','private-id',date('now','-30 days')),('2','today',date('now')),
                ('2','old',date('now','-31 days')),('3','other',date('now','-2 days'))""")

        @app.get("/sign/{key}")
        async def sign(request: Request, key: str):
            request.session.update(viewer_user_id=key, viewer_server_token=tokens[key])

        @app.middleware("http")
        async def delegate(request, call_next):
            if request.headers.get("delegate"):
                request.state.channel_access = {"broadcaster_id": "2"}
            return await call_next(request)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as c:
            async def visit(key):
                await c.get("/sign/" + key)
                return await c.get(URL)
            yield c, visit, active, db, tokens


async def test_private_default_and_session_guards(site, monkeypatch):
    c, visit, active, db, tokens = site
    assert (await c.get(URL)).status_code == 404
    assert (await c.post(URL)).status_code == 404
    monkeypatch.setattr(hub, "ENABLED", True)
    assert (await c.get(URL)).status_code == 401
    assert (await visit("4")).status_code == 403
    page = await visit("1")
    assert "Hidden" in page.text and "@stream2" not in page.text
    assert "no-store" in page.headers["cache-control"]
    assert "Listing enabled." not in (await c.get(URL+"?notice=publish")).text
    payload = dict(fields(page), action="publish", consent="yes")
    assert (await c.get(URL, headers={"delegate":"1"})).status_code == 403
    assert (await c.post(URL, data=payload, headers={"delegate":"1"})).status_code == 403
    for bad, code in [({"csrf":"bad"},403),({"owner":"2"},400),({"consent":"no"},400)]:
        assert (await c.post(URL,data={**payload,**bad})).status_code == code
    await visit("2")
    assert (await c.post(URL, data=payload)).status_code == 409
    await visit("1")
    await revoke_viewer_session(db, tokens["1"])
    assert (await c.post(URL, data=payload)).status_code == 403
    assert (await c.get(URL)).status_code == 403


async def test_consent_save_revoke_and_stale_actions(site, monkeypatch):
    c, visit, active, db, tokens = site
    monkeypatch.setattr(hub, "ENABLED", True)
    publish = dict(fields(await visit("2")), action="publish", consent="yes")
    assert (await c.post(URL, data=publish)).status_code == 303
    page = await visit("1")
    assert "@stream2" in page.text and "1 stream</small>" not in page.text
    assert "private-id" not in page.text
    save = dict(fields(page), action="save", listing=listing(page))
    for r in await asyncio.gather(*(c.post(URL,data=save) for _ in range(4))):
        assert r.status_code == 303
    active["2"].display_name = "Public <name>"
    active["2"].login = "renamed"
    updated = await c.get(URL)
    assert "Public &lt;name&gt;" in updated.text and 'href="https://www.twitch.tv/renamed"' in updated.text
    assert "@renamed" in (await c.get(URL+"?favorites=true&q=RENAME")).text
    assert "@renamed" not in (await c.get(URL+"?q=unknown")).text
    assert (await c.post(URL, data={**save, "action":"remove"})).status_code == 303
    assert "@renamed" not in (await c.get(URL+"?favorites=true")).text
    await c.post(URL, data=save)
    await visit("3")
    assert "@renamed" not in (await c.get(URL+"?favorites=true&viewer=1")).text
    page = await visit("2")
    assert (await c.post(URL, data=dict(fields(page), action="revoke"))).status_code == 303
    assert (await c.post(URL, data=publish)).status_code == 409
    async with db.acquire() as conn:
        assert not await conn.fetchone("SELECT 1 FROM analytics_favorites")
    new = dict(fields(await c.get(URL)), action="publish", consent="yes")
    assert (await c.post(URL, data={**new,"share":"yes"})).status_code == 400
    await c.post(URL, data=new)
    page = await visit("1")
    assert "1 stream</small>" not in page.text and "private-id" not in page.text
    async with db.acquire() as conn:
        await conn.executemany("INSERT INTO recap_streams VALUES ('2',?,date('now','-1 day'))",
                               [(str(i),) for i in range(3)])
    assert "4 streams</small>" not in (await c.get(URL)).text
    async with db.acquire() as conn:
        await conn.execute("INSERT INTO recap_streams VALUES ('2','fourth',date('now','-1 day'))")
    assert "5 streams</small>" not in (await c.get(URL)).text
    assert (await c.post(URL, data=save)).status_code == 409
    assert "@renamed" not in (await c.get(URL+"?favorites=true")).text
    current = dict(save, listing=listing(page))
    await c.post(URL, data=current)
    active["2"].id="3"
    assert "@renamed" not in (await c.get(URL)).text
    assert (await c.post(URL, data=current)).status_code == 409
    active["2"].id="2"
    async with db.acquire() as conn:
        await conn.execute("DELETE FROM tokens WHERE user_id='2'")
        assert not await conn.fetchone("SELECT 1 FROM analytics_favorites")
        await conn.execute("INSERT INTO tokens VALUES ('2','fake','fake')")
    assert "@renamed" not in (await c.get(URL)).text


async def test_directory_rollback(tmp_path,monkeypatch):
    async def interrupted(conn):
        await MIGRATIONS[109].run(conn)
        raise RuntimeError("after triggers")
    async with asqlite.create_pool(str(tmp_path / "upgrade.db")) as db:
        with monkeypatch.context() as scope:
            scope.setattr(migration_runner, "MIGRATIONS", MIGRATIONS[:109]+(
                Migration(110, "analytics_directory", interrupted),))
            with pytest.raises(RuntimeError, match="after triggers"):
                await migration_runner.run_migrations(db)
        async with db.acquire() as conn:
            assert max(await migration_runner.get_applied_versions(conn)) == 109
            assert not await conn.fetchone("SELECT 1 FROM sqlite_master WHERE name LIKE 'analytics_%'")
        await migration_runner.run_migrations(db)
        await migration_runner.run_migrations(db)


@pytest.mark.parametrize("event", ["disconnect", "setup", "delete"])
async def test_old_first_publish_cannot_survive_reauthorization(site, monkeypatch, event):
    c, visit, active, db, tokens = site
    monkeypatch.setattr(hub, "ENABLED", True)
    form = dict(fields(await visit("2")), action="publish", consent="yes")
    async with db.acquire() as conn:
        if event == "disconnect":
            await conn.execute("DELETE FROM tokens WHERE user_id='2'")
            await conn.execute("INSERT INTO tokens VALUES ('2','fake','fake')")
        elif event == "setup":
            await conn.execute("UPDATE streamer_setup SET status='active' WHERE broadcaster_id='2'")
            await conn.execute("UPDATE streamer_setup SET status='finished' WHERE broadcaster_id='2'")
        else:
            await conn.execute("DELETE FROM streamer_setup WHERE broadcaster_id='2'")
            await conn.execute("INSERT INTO streamer_setup(broadcaster_id,status) VALUES ('2','finished')")
    assert (await c.post(URL, data=form)).status_code == 409
    assert "@stream2" not in (await visit("1")).text
    form.update(fields(await visit("2")))
    assert (await c.post(URL, data=form)).status_code == 303


async def test_search_precedes_pagination_and_no_private_details(site, monkeypatch):
    c, visit, active, db, tokens = site
    monkeypatch.setattr(hub, "ENABLED", True)
    monkeypatch.setattr(hub, "PAGE", 1)
    for key in ("2", "3"):
        data = dict(fields(await visit(key)), action="publish", consent="yes")
        assert (await c.post(URL, data=data)).status_code == 303
    first = await visit("1")
    link = re.search('href="([^"]*after=[^"]*)"', first.text)[1].replace("&amp;", "&")
    second = await c.get(link)
    for key in ("2", "3"):
        assert (f"@stream{key}" in first.text) != (f"@stream{key}" in second.text)
        result = await c.get(URL + "?q=@STREAM" + key)
        assert f"@stream{key}" in result.text and "Next page" not in result.text
        assert "private-id" not in result.text and "1 stream</small>" not in result.text


async def test_large_directory_bounded_windows_and_revocation(site, monkeypatch):
    import json
    from urllib.parse import parse_qs, urlsplit

    client, visit, active, db, tokens = site
    monkeypatch.setattr(hub, "ENABLED", True)
    size = 10000
    keys = [str(10000 + i) for i in range(size)]
    async with db.acquire() as conn:
        await conn.execute("BEGIN")
        await conn.executemany("INSERT INTO tokens VALUES (?, 'fake', 'fake')", [(k,) for k in keys])
        await conn.executemany("INSERT INTO streamer_setup(broadcaster_id,status) VALUES (?, 'finished')",
                               [(k,) for k in keys])
        await conn.executemany("INSERT INTO analytics_visibility VALUES (?,?,1)",
                               [(key, f"{i:032x}") for i, key in enumerate(keys)])
        await conn.executemany("INSERT INTO recap_streams VALUES (?, 'id',date('now','-1 day'))",
                               [(key,) for key in keys])
        await conn.commit()
        await conn.execute("ANALYZE")
        for query, args, index in [
            (hub.WINDOW_SQL[False], ("", 129), "analytics_listed"),
            (hub.WINDOW_SQL[True], ("1", "", 129), "analytics_saved_page"),
            (hub.RESULT_SQL, ("[]", "1", "1", False, 24), "(revision=?)"),
        ]:
            plan = await conn.fetchall("EXPLAIN QUERY PLAN " + query, args)
            assert any("SEARCH " in r["detail"] and index in r["detail"] for r in plan), [r["detail"] for r in plan]
            assert all(not r["detail"].startswith("SCAN ") or
                       r["detail"].startswith(("SCAN picked", "SCAN page")) for r in plan)

        class Roster(dict):
            def __iter__(self):
                raise AssertionError("iterated the full roster")

        channels = Roster({key: SimpleNamespace(id=key, login="name"+key) for key in keys})
        services = SimpleNamespace(broadcasters=SimpleNamespace(broadcasters=channels))
        calls = []

        class Recorded:
            async def fetchall(self, sql, args):
                calls.append((sql, args))
                return await conn.fetchall(sql, args)

        async def page(q="", after="", favorites=False):
            calls.clear()
            rows, url = await hub.listings(Recorded(), services, "1", favorites, q, after)
            assert len(calls) == 2
            assert len(json.loads(calls[1][1][0])) <= 128
            assert len(rows) <= 24
            return rows, parse_qs(urlsplit(url).query)["after"][0] if url else None

        first, cursor = await page("name")
        second, _ = await page("name", cursor)
        assert [r["login"] for r in first + second] == ["name"+key for key in keys[:48]]
        assert all("streams" not in r for r in first)
        empty, cursor = await page("name10128")
        assert not empty and cursor == f"{127:032x}"
        match, _ = await page("name10128", cursor)
        assert [r["login"] for r in match] == ["name10128"]
        assert await page(favorites=True) == ([], None)
        await conn.execute("INSERT INTO analytics_favorites VALUES ('1',?,?)", (keys[-1], f"{9999:032x}"))
        saved, _ = await page(favorites=True)
        assert [r["login"] for r in saved] == ["name19999"]
        await conn.execute("UPDATE analytics_visibility SET listed=0 WHERE owner=?", (keys[-1],))
        assert await page(favorites=True) == ([], None)


async def test_unlist_between_search_and_final_session_check(site, monkeypatch):
    client, visit, _, _, _ = site
    monkeypatch.setattr(hub, "ENABLED", True)
    publish = dict(fields(await visit("2")), action="publish", consent="yes")
    assert (await client.post(URL, data=publish)).status_code == 303
    assert "@stream2" in (await visit("1")).text
    original = hub.listings

    async def withdraw(conn, *args):
        results = await original(conn, *args)
        await conn.execute("UPDATE analytics_visibility SET listed=0 WHERE owner='2'")
        await conn.commit()
        return results

    monkeypatch.setattr(hub, "listings", withdraw)
    page = await client.get(URL)
    assert page.status_code == 200
    assert "@stream2" not in page.text
