import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from bot.services.channels import custom_commands as runtime
from bot.shared.events.chat import ChatEvents
from storage.custom_commands import change_command, list_counters
from tests.test_streamer_workspace import workspace_client

pytestmark = pytest.mark.asyncio


def definition():
    return dict(name='hello', permission='everyone', enabled=True, cooldown=0,
                trigger=dict(mode='exact', phrase='hi'),
                blocks=[dict(type='counter', name='hits', operation='add', value=1),
                        dict(type='reply', message='Hi {counter.hits}')])


def listener(service):
    services = NS(custom_commands=service, chatters=NS(observe=AsyncMock()),
                  chatter_stats=NS(track_message=AsyncMock(), record_command=AsyncMock()),
                  moderation=NS(evaluate_message=AsyncMock(return_value=None)), timers=Mock(),
                  live_chat=Mock(), raid_bosses=NS(track_message=AsyncMock()),
                  first_chat_shoutouts=NS(handle_message=AsyncMock(return_value=True)),
                  points=NS(track_message=AsyncMock()), features=Mock(),
                  chat_identity=NS(is_custom_bot=lambda _: False, send_message=AsyncMock()),
                  command_slowmode=Mock())
    msg = NS(broadcaster=NS(id='1', name='garden'), chatter=NS(id='2', name='alice', moderator=False),
             id='one', text='hi', source_broadcaster=None)
    return ChatEvents(NS(bot_id='999', services=services)), services, msg


async def test_phrase_switches_and_permissions_before_limits(workspace_client):
    _, _, db = workspace_client
    service = runtime.CustomCommandService(db)
    events, services, msg = listener(service)
    command = definition()
    service.commands['1'] = {'hello': command}
    for profile, globals_enabled in [(False, True), (True, False), (False, False)]:
        services.features.get_profile_enabled.return_value = profile
        services.features.get_globals_enabled.return_value = globals_enabled
        await events.event_message(msg)
    services.features.get_profile_enabled.return_value = True
    services.features.get_globals_enabled.return_value = True
    command['permission'] = 'moderator'
    await events.event_message(msg)
    services.command_slowmode.allow.assert_not_called()
    assert not service.deadlines and not service._recent
    assert await list_counters(db, '1') == {}
    msg.chatter.moderator = True
    await events.event_message(msg)
    assert await list_counters(db, '1') == {'hits': 1}
    services.chat_identity.send_message.assert_awaited_once()


@pytest.mark.parametrize('change', ['disable', 'permission', 'rename', 'delete'])
async def test_stale_snapshot_cannot_restore_prior_access(workspace_client, monkeypatch, change):
    _, _, db = workspace_client
    service = runtime.CustomCommandService(db)
    cmd = definition()
    rev = await change_command(db, '1', cmd, 0)
    read = runtime.list_commands
    paused, resume = asyncio.Event(), asyncio.Event()

    async def delayed(*args):
        rows = await read(*args)
        if not paused.is_set():
            paused.set()
            await resume.wait()
        return rows

    monkeypatch.setattr(runtime, 'list_commands', delayed)
    older = asyncio.create_task(service.reload(1))
    await asyncio.wait_for(paused.wait(), 5)
    if change == 'disable':
        cmd['enabled'] = False
    elif change == 'permission':
        cmd['permission'] = 'moderator'
    elif change == 'rename':
        cmd['name'] = 'newname'
    await change_command(db, '1', cmd, rev, original_name='hello', delete=change == 'delete')
    await service.reload('1')
    resume.set()
    await older
    restarted = runtime.CustomCommandService(db)
    await restarted.setup()
    expected = {} if change == 'delete' else {'1': {cmd['name']: cmd}}
    assert service.commands == restarted.commands == expected
    assert not service._reloads


async def test_replay_shared_by_routes_and_scoped_to_channel(workspace_client, monkeypatch):
    _, _, db = workspace_client
    service = runtime.CustomCommandService(db)
    events, services, msg = listener(service)
    monkeypatch.setattr(runtime, 'MAX_RECENT_MESSAGES', 2)
    cmd = definition()
    service.commands['1'] = service.commands['3'] = {'hello': cmd}
    await events.event_message(msg)
    await events.event_message(msg)
    cmd.pop('trigger')
    msg.text = '!hello'
    ctx = NS(bot=events.bot, message=msg, chatter=msg.chatter, broadcaster=msg.broadcaster,
             prefix='!', invoked_with='hello', send=AsyncMock())
    await service.handle(ctx)
    ctx.send.assert_not_awaited()
    services.command_slowmode.allow.assert_called_once()
    msg.broadcaster.id = '3'
    await service.handle(ctx)
    await service.handle(ctx)
    msg.broadcaster.id = '1'
    msg.id = 'two'
    service.next_send.clear()
    await service.handle(ctx)
    assert await list_counters(db, '1') == {'hits': 2}
    assert await list_counters(db, '3') == {'hits': 1}
    assert list(service._recent) == [('3', 'one'), ('1', 'two')]
    service.prune_expired(max(service._recent.values()))
    assert not service._recent


async def test_blank_replies_do_not_wait_or_reserve_spacing(monkeypatch):
    service = runtime.CustomCommandService(None)
    ctx = NS(send=AsyncMock())
    sleep = AsyncMock()
    monkeypatch.setattr(runtime, 'asyncio', NS(sleep=sleep))
    await service._deliver(ctx, '1', ['', '  '])
    assert not service.next_send
    await service._deliver(ctx, '1', ['ok', '  '])
    sleep.assert_not_awaited()
    ctx.send.assert_awaited_once_with('ok')
