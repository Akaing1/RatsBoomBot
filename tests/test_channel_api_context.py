import json
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from starlette.requests import Request

from bot.services.channels.broadcaster import BroadcasterService
from web.channel.auth import CHANNEL_USER_ID_KEY, CHANNEL_USER_LOGIN_KEY, YOUTUBE_OAUTH_STATE_KEY
from web.channel.routers import dashboard
from web.channel.api_context import resolve_channel_api_context

ENDPOINTS = [dashboard.channel_raid_contributors, dashboard.channel_dashboard_stats,
             dashboard.channel_redemption_activity, dashboard.channel_viewer_queue_state,
             dashboard.channel_chat_emotes, dashboard.channel_chat_users, dashboard.channel_ad_status,
             dashboard.channel_stream_together_guests, dashboard.channel_stream_together_participants]


def request(session):
    return Request({'type':'http', 'session':session})


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint', ENDPOINTS)
@pytest.mark.parametrize('case,status,detail', [
    ('anonymous', 401, 'Channel authentication required.'),
    ('offline', 503, 'Bot runtime unavailable.'),
    ('no_services', 503, 'Bot runtime unavailable.'),
    ('disconnected', 404, 'Connected channel not found.'),
])
async def test_read_endpoints_preserve_guard_responses(endpoint, case, status, detail, monkeypatch):
    session = {} if case == 'anonymous' else {CHANNEL_USER_ID_KEY:'1', CHANNEL_USER_LOGIN_KEY:'streamer', YOUTUBE_OAUTH_STATE_KEY:'pending'}
    runtime = None if case in {'anonymous','offline'} else NS(services=None) if case == 'no_services' else NS(services=NS(broadcasters=BroadcasterService(None, [])))
    provider = Mock(return_value=runtime)
    monkeypatch.setattr(dashboard, 'get_bot', provider)
    response = await endpoint(request(session))
    assert response.status_code == status
    assert json.loads(response.body) == {'detail':detail}
    if case == 'anonymous':provider.assert_not_called()
    if case == 'disconnected':
        assert CHANNEL_USER_ID_KEY not in session
        assert YOUTUBE_OAUTH_STATE_KEY not in session
    elif case != 'anonymous':assert session[CHANNEL_USER_ID_KEY] == '1'


def test_context_returns_existing_runtime_and_broadcaster():
    service = BroadcasterService(None, ['1', '2'])
    snapshot = service.get_broadcasters()
    broadcaster = snapshot.pop('1')
    assert service.get_broadcaster('1') is broadcaster
    service.get_broadcasters = Mock(side_effect=AssertionError('unexpected roster copy'))
    runtime = NS(services=NS(broadcasters=service))
    context = resolve_channel_api_context(request({CHANNEL_USER_ID_KEY:'1'}), lambda: runtime)
    assert context.broadcaster is broadcaster
    assert context.runtime_bot is runtime
    assert context.services is runtime.services


@pytest.mark.asyncio
async def test_dashboard_activity_revalidation_sends_a_body_only_when_changed(monkeypatch):
    broadcaster = NS(id='1')
    runtime = NS(services=NS(broadcasters=NS(get_broadcaster={'1': broadcaster}.get)))
    monkeypatch.setattr(dashboard, 'get_bot', lambda: runtime)
    activity = {'all_events': [], 'mod_actions': [], 'automod': []}

    async def get_activity(services, broadcaster_id, *, combined_only):
        assert combined_only
        return activity

    monkeypatch.setattr(dashboard, 'get_redemption_dashboard_data', get_activity)

    def poll(etag=None):
        return dashboard.channel_redemption_activity(Request({
            'type': 'http', 'query_string': b'view=activity', 'session': {CHANNEL_USER_ID_KEY: '1'},
            'headers': [(b'if-none-match', etag.encode())] if etag else [],
        }))

    first = await poll()
    assert first.status_code == 200
    assert first.headers['cache-control'] == 'private, no-store'
    unchanged = await poll(first.headers['etag'])
    assert unchanged.status_code == 304
    assert unchanged.body == b''
    activity['all_events'].append({'kind': 'follow'})
    updated = await poll(first.headers['etag'])
    assert updated.status_code == 200
    assert updated.headers['etag'] != first.headers['etag']
    assert json.loads(updated.body)['all_events'] == [{'kind': 'follow'}]
