from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asqlite
import httpx
import pytest

from bot.services.channels.live_chat import LiveChatService, YouTubeConnection
from web.channel.routers import youtube
from web.shared.youtube_oauth import YouTubeChannel, YouTubeTokenResponse
from storage.migration_runner import run_migrations


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr('bot.services.channels.live_chat.settings.YOUTUBE_CLIENT_ID', 'client')
    monkeypatch.setattr('bot.services.channels.live_chat.settings.YOUTUBE_CLIENT_SECRET', 'secret')
    monkeypatch.setattr('bot.services.channels.live_chat.settings.YOUTUBE_REDIRECT_URI', 'https://example.com/callback')
    live_chat = LiveChatService(None)
    live_chat.connections['owner'] = YouTubeConnection(
        'owner', 'youtube-id', 'YouTube Channel', 'access', 'refresh',
        (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    )
    return live_chat


def http_error(status, reason):
    response = httpx.Response(status, json={'error': {'errors': [{'reason': reason}]}},
                              request=httpx.Request('GET', 'https://www.googleapis.com/youtube/v3/channels'))
    return httpx.HTTPStatusError('Google error', request=response.request, response=response)


@pytest.mark.asyncio
async def test_offline_authorization_is_checked_and_unlinked_accounts_are_ignored(service, monkeypatch):
    check = AsyncMock(return_value=YouTubeChannel('youtube-id', 'YouTube Channel'))
    monkeypatch.setattr('bot.services.channels.live_chat.fetch_youtube_channel', check)
    assert await service.check_youtube_authorization('unlinked') is False
    check.assert_not_awaited()
    assert await service.check_youtube_authorization('owner') is False
    check.assert_awaited_once_with('access')
    assert not service.get_youtube_state('owner').reauth_required


@pytest.mark.asyncio
async def test_unconfigured_deployment_never_requests_reauth(service, monkeypatch):
    monkeypatch.setattr('bot.services.channels.live_chat.settings.YOUTUBE_CLIENT_ID', '')
    check = AsyncMock()
    monkeypatch.setattr('bot.services.channels.live_chat.fetch_youtube_channel', check)
    assert await service.check_youtube_authorization('owner') is False
    check.assert_not_awaited()


@pytest.mark.asyncio
async def test_revoked_refresh_grant_requires_reauth(service):
    service.connections['owner'].expires_at = datetime.now(UTC).isoformat()
    response = httpx.Response(400, json={'error': 'invalid_grant'},
                              request=httpx.Request('POST', 'https://oauth2.googleapis.com/token'))
    service.client = SimpleNamespace(post=AsyncMock(return_value=response))
    assert await service.check_youtube_authorization('owner') is True
    assert service.get_youtube_state('owner').reauth_required
    assert await service.check_youtube_authorization('owner') is True
    service.client.post.assert_awaited_once()


@pytest.mark.asyncio
async def test_expired_access_token_is_refreshed_before_requiring_reauth(service, monkeypatch):
    check = AsyncMock(side_effect=[http_error(401, 'authError'), YouTubeChannel('youtube-id', 'Channel')])
    monkeypatch.setattr('bot.services.channels.live_chat.fetch_youtube_channel', check)
    refresh = AsyncMock(return_value=service.connections['owner'])
    service._refresh_access_token_if_needed = refresh
    assert await service.check_youtube_authorization('owner') is False
    assert refresh.await_count == 2
    assert check.await_count == 2
    assert not service.get_youtube_state('owner').reauth_required


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [http_error(401, 'authError'), http_error(403, 'insufficientPermissions')])
async def test_invalid_authorization_and_missing_permissions_are_flagged(service, monkeypatch, error):
    monkeypatch.setattr('bot.services.channels.live_chat.fetch_youtube_channel', AsyncMock(side_effect=error))
    service._refresh_access_token_if_needed = AsyncMock(return_value=service.connections['owner'])
    assert await service.check_youtube_authorization('owner') is True
    assert service.get_youtube_state('owner').reauth_required


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [http_error(403, 'quotaExceeded'), http_error(500, 'backendError'), httpx.ReadTimeout('temporary')])
async def test_temporary_failures_do_not_require_reauth(service, monkeypatch, error):
    monkeypatch.setattr('bot.services.channels.live_chat.fetch_youtube_channel', AsyncMock(side_effect=error))
    with pytest.raises(httpx.HTTPError):
        await service.check_youtube_authorization('owner')
    assert not service.get_youtube_state('owner').reauth_required


@pytest.mark.asyncio
async def test_successful_reconnect_and_disconnect_clear_banner(service, tmp_path):
    async with asqlite.create_pool(str(tmp_path / 'youtube.db')) as db:
        await run_migrations(db)
        service.db = db
        service.require_youtube_reauthorization('owner', 'Reconnect YouTube.')
        result = await service.connect_youtube('owner', YouTubeChannel('youtube-id', 'Channel'),
            YouTubeTokenResponse('new-access', 'new-refresh', (datetime.now(UTC) + timedelta(hours=1)).isoformat()))
        assert not result.reauth_required
        service.require_youtube_reauthorization('owner', 'Reconnect YouTube.')
        await service.disconnect_youtube('owner')
        assert not service.get_youtube_state('owner').reauth_required


@pytest.mark.asyncio
async def test_status_endpoint_is_owner_scoped_and_does_not_expose_tokens(monkeypatch):
    check = AsyncMock(return_value=True)
    monkeypatch.setattr(youtube, 'get_bot', lambda: SimpleNamespace(services=SimpleNamespace(
        live_chat=SimpleNamespace(check_youtube_authorization=check))))
    req = SimpleNamespace(session={'channel_user_id': 'owner'}, state=SimpleNamespace(channel_access={'broadcaster_id': 'other'}))
    response = await youtube.youtube_authorization_status(req)
    check.assert_awaited_once_with('owner')
    assert response.body == b'{"required":true}'
    assert response.headers['cache-control'] == 'no-store'
    assert (await youtube.youtube_authorization_status(SimpleNamespace(session={}))).status_code == 401
    check.side_effect = httpx.ReadTimeout('temporary')
    assert (await youtube.youtube_authorization_status(req)).status_code == 503
    monkeypatch.setattr(youtube, 'get_bot', lambda: None)
    assert (await youtube.youtube_authorization_status(req)).status_code == 503


def test_youtube_banner_is_above_content_and_owner_only():
    from pathlib import Path
    source = Path('web/templates/channel/layout.html').read_text()
    owner_section = source.split('<main class="main-content streamer-main-content">', 1)[1]
    moderator, streamer = owner_section.split('{% else %}', 1)
    assert 'data-auth-platform="YouTube"' not in moderator
    assert 'data-auth-platform="YouTube"' in streamer.split('{% endif %}', 1)[0]
    assert owner_section.index('data-auth-platform="YouTube"') < owner_section.index('{% block content %}')
    assert 'href="/channel/youtube/connect"' in owner_section
    assert 'href="/channel/settings?section=general&amp;social_tab=youtube#youtube-integration"' in owner_section


@pytest.mark.asyncio
async def test_settings_guards_same_channel_relink_and_inflight_callback(service, tmp_path, monkeypatch):
    from web.admin.auth import CSRF_SESSION_KEY
    from web.channel.auth import CHANNEL_USER_ID_KEY, YOUTUBE_OAUTH_STATE_KEY

    monkeypatch.setattr(youtube.settings, "YOUTUBE_OPENID_ENABLED", True)
    monkeypatch.setattr(youtube, 'get_bot', lambda: SimpleNamespace(services=SimpleNamespace(live_chat=service)))
    req = SimpleNamespace(session={CHANNEL_USER_ID_KEY: 'owner', CSRF_SESSION_KEY: 'csrf'})
    channel = YouTubeChannel('youtube-id', 'Channel')
    token = YouTubeTokenResponse('replacement', 'new-refresh', (datetime.now(UTC) + timedelta(hours=1)).isoformat(), 'subject', 'client')
    async with asqlite.create_pool(str(tmp_path / 'guards.db')) as db:
        await run_migrations(db)
        service.db = db
        old = service.get_youtube_state('owner').generation
        await youtube.connect_youtube(req, old)
        state = req.session[YOUTUBE_OAUTH_STATE_KEY]

        async def exchange(code, state):
            await service.connect_youtube('owner', channel, token)
            return YouTubeTokenResponse('stale', 'old-refresh', token.expires_at)

        monkeypatch.setattr(youtube, 'exchange_youtube_code', exchange)
        monkeypatch.setattr(youtube, 'fetch_youtube_channel', AsyncMock(return_value=channel))
        result = await youtube.youtube_callback(req, code='mock', state=state)
        assert 'youtube_result=error' in result.headers['location']
        assert 'youtube_result=error' in (await youtube.connect_youtube(req, old)).headers['location']
        current = service.youtube_generation('owner')
        assert current != old
        for stale in (old, '', service.youtube_generation('other'), LiveChatService(None).youtube_generation('owner')):
            result = await youtube.disconnect_youtube(req, 'csrf', stale)
            assert 'youtube_result=error' in result.headers['location']
            assert service.connections['owner'].access_token == 'replacement'
        await youtube.connect_youtube(req, current)
        pending = SimpleNamespace(session=req.session.copy())
        result = await youtube.disconnect_youtube(req, 'csrf', current)
        assert 'Google+access+remains' in result.headers['location']
        assert 'owner' not in service.connections
        exchange_mock = AsyncMock()
        monkeypatch.setattr(youtube, 'exchange_youtube_code', exchange_mock)
        result = await youtube.youtube_callback(pending, code='mock', state=pending.session[YOUTUBE_OAUTH_STATE_KEY])
        assert 'youtube_result=error' in result.headers['location']
        exchange_mock.assert_not_awaited()
        assert 'youtube_result=error' in (await youtube.disconnect_youtube(req, 'csrf', current)).headers['location']


@pytest.mark.asyncio
@pytest.mark.parametrize('older_first', [True, False])
async def test_old_tab_cannot_cancel_current_flow(service, monkeypatch, older_first):
    from web.channel.auth import CHANNEL_USER_ID_KEY, YOUTUBE_OAUTH_STATE_KEY

    monkeypatch.setattr(youtube.settings, "YOUTUBE_OPENID_ENABLED", True)
    monkeypatch.setattr(youtube, 'get_bot', lambda: SimpleNamespace(services=SimpleNamespace(live_chat=service)))
    req = SimpleNamespace(session={CHANNEL_USER_ID_KEY: 'owner'})
    generation = service.youtube_generation('owner')
    assert 'youtube_result=error' in (await youtube.connect_youtube(req)).headers['location']
    await youtube.connect_youtube(req, generation)
    older = req.session[YOUTUBE_OAUTH_STATE_KEY]
    await youtube.connect_youtube(req, generation)
    newer = req.session[YOUTUBE_OAUTH_STATE_KEY]
    for state in ([older, newer] if older_first else [newer, older]):
        result = await youtube.youtube_callback(req, state=state, error='access_denied')
        assert ('cancelled' in result.headers['location']) == (state == newer)
    assert YOUTUBE_OAUTH_STATE_KEY not in req.session
    assert generation == service.youtube_generation('owner')


def test_settings_render_local_disconnect_and_google_warning(service, monkeypatch):
    monkeypatch.setattr(youtube.settings, "YOUTUBE_OPENID_ENABLED", True)
    from jinja2 import Environment, FileSystemLoader

    template = Environment(loader=FileSystemLoader('web/templates'), autoescape=True).get_template(
        'shared/youtube_settings.html')
    state = service.get_youtube_state('owner')
    html = template.render(youtube_chat=state, csrf_token='csrf', settings_notebook=True)
    assert f'/channel/youtube/connect?generation={state.generation}' in html
    assert f'name="generation" value="{state.generation}"' in html
    assert 'Google access remains' in html
    assert 'other channels using the same Google account' in html
    assert 'https://myaccount.google.com/connections' in html
