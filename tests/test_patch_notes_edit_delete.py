import importlib
from unittest.mock import AsyncMock

import asqlite
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from storage.migrations.core.v021_patch_notes import migrate
from storage.patch_notes_repository import create_note, get_note, update_note, delete_note, publish_note

routes = importlib.import_module('web.admin.routers.patch_notes')


@pytest.mark.asyncio
async def test_edit_preserves_publication_metadata_and_duplicate_create_does_not_overwrite():
    async with asqlite.create_pool(':memory:') as db:
        async with db.acquire() as connection:
            await migrate(connection)
            await connection.commit()
        assert await create_note(db, 'original', 'Original', 'Summary', 'Body')
        await publish_note(db, 'original', '17.0.0')
        before = dict(await get_note(db, 'original'))
        assert await update_note(db, 'original', 'Renamed', 'New summary', 'New body')
        after = dict(await get_note(db, 'original'))
        for field in ['slug', 'version', 'published_at', 'discord_announced_at', 'created_at']:
            assert after[field] == before[field]
        assert after['title'] == 'Renamed'
        assert not await create_note(db, 'original', 'Overwrite', 'bad', 'bad')
        assert (await get_note(db, 'original'))['title'] == 'Renamed'
        assert await delete_note(db, 'original')
        assert await get_note(db, 'original') is None
        assert not await delete_note(db, 'original')
        assert not await update_note(db, 'original', 'a', 'b', 'c')


def request():
    return Request({'type': 'http', 'headers': [], 'session': {'csrf_token': 'expected'}})


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['edit', 'delete'])
async def test_mutations_require_authentication_and_csrf(monkeypatch, action):
    handler = routes.edit_note if action == 'edit' else routes.remove_note
    values = dict(title='Title', synopsis='Summary', body='Body') if action == 'edit' else {}
    redirect = object()
    monkeypatch.setattr(routes, 'require_admin', AsyncMock(return_value=redirect))
    monkeypatch.setattr(routes, 'database', lambda: pytest.fail('unauthorized storage access'))
    assert await handler(request(), 'slug', csrf_token='bad', **values) is redirect
    monkeypatch.setattr(routes, 'require_admin', AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as error:
        await handler(request(), 'slug', csrf_token='bad', **values)
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_edit_does_not_publish_or_announce(monkeypatch):
    monkeypatch.setattr(routes, 'require_admin', AsyncMock(return_value=None))
    monkeypatch.setattr(routes, 'database', lambda: object())
    update = AsyncMock(return_value=True)
    monkeypatch.setattr(routes, 'update_note', update)
    monkeypatch.setattr(routes, 'publish_note', AsyncMock(side_effect=AssertionError('republished')))
    monkeypatch.setattr(routes.aiohttp, 'ClientSession', lambda: pytest.fail('announcement attempted'))
    result = await routes.edit_note(request(), 'stable-slug', 'expected', ' New title ', ' Summary ', ' Body ')
    assert result.status_code == 303
    assert update.call_args.args[1:] == ('stable-slug', 'New title', 'Summary', 'Body')


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [None, 400, 404, 429, 500, 204, "timeout"])
async def test_delivery_failure_then_confirmed_retry(monkeypatch, tmp_path, status, caplog):
    from unittest.mock import MagicMock
    from storage.migrations.core.v100_patch_note_delivery import migrate as add_delivery

    monkeypatch.setattr(routes, "require_admin", AsyncMock(return_value=None))
    url = "https://discord.example/api/webhooks/123/private-token?thread_id=12"
    monkeypatch.setattr(routes.settings, "DISCORD_PATCH_NOTES_WEBHOOK_URL", url if status else "")
    monkeypatch.setattr(routes.settings, "PUBLIC_BASE_URL", "https://example.org/")
    client = MagicMock()
    client.__aenter__.return_value = client
    monkeypatch.setattr(routes.aiohttp, "ClientSession", lambda **kwargs: client)
    post = client.post
    response = post.return_value.__aenter__.return_value
    if status == "timeout":
        post.side_effect = TimeoutError(url)
    else:
        response.status = status
        response.json = AsyncMock(return_value=None)
    async with asqlite.create_pool(str(tmp_path / "notes.db")) as db:
        monkeypatch.setattr(routes, "database", lambda: db)
        async with db.acquire() as c:
            await migrate(c)
            await add_delivery(c)
            await c.commit()
        await create_note(db, "holiday", "Thank you", "@everyone " + "😀" * 2500, "PRIVATE BODY")
        with pytest.raises(HTTPException) as error:
            await routes.retry_announcement(request(), "holiday", "wrong")
        assert error.value.status_code == 403
        await routes.retry_announcement(request(), "holiday", "expected")
        post.assert_not_called()
        assert (await routes.publish(request(), "holiday", "expected")).status_code == 303
        first = await get_note(db, "holiday")
        assert first["published_at"] and not first["discord_announced_at"]
        assert first["discord_status"] and "private-token" not in caplog.text + first["discord_status"]
        if not status:
            post.assert_not_called()
            assert "DISCORD_PATCH_NOTES_WEBHOOK_URL" in first["discord_status"]
        elif status in (400, 404, 429, 500):
            assert str(status) in first["discord_status"]
        else:
            assert "unconfirmed" in first["discord_status"]
        monkeypatch.setattr(routes.settings, "DISCORD_PATCH_NOTES_WEBHOOK_URL", url)
        post.reset_mock()
        post.side_effect = None
        response.status = 200
        response.json = AsyncMock(return_value={"id": "456"})
        monkeypatch.setattr(routes, "APP_VERSION", "new-version")
        await routes.retry_announcement(request(), "holiday", "expected")
        await routes.retry_announcement(request(), "holiday", "expected")
        await routes.publish(request(), "holiday", "expected")
        post.assert_called_once()
        assert dict(post.call_args.args[0].query) == {"wait": "true", "thread_id": "12"}
        payload = post.call_args.kwargs["json"]
        assert payload["allowed_mentions"] == {"parse": []}
        assert len(payload["content"].encode("utf-16-le")) <= 4000
        assert payload["content"].endswith("<https://example.org/patch-notes/holiday>")
        assert "PRIVATE BODY" not in payload["content"]
        after = await get_note(db, "holiday")
        assert after["discord_announced_at"] and not after["discord_status"]
        assert after["version"] == first["version"] and after["published_at"] == first["published_at"]
