"""Cached channel commands with one shared channel cooldown, no script execution."""
import asyncio
import json
import logging
import time
from collections import OrderedDict
from types import SimpleNamespace

from twitchio.exceptions import HTTPException, MessageRejectedError

from bot.shared.commands.helpers import are_channel_commands_enabled
from bot.shared_chat import twitch_command_text
from storage.custom_commands import list_commands, run_command


# Process-local protection against recent Twitch redelivery, shared by both routes.
REPLAY_SECONDS = 600
MAX_RECENT_MESSAGES = 10000


class CustomCommandService:
    def __init__(self, db):
        self.db = db
        self.commands = {}
        self.deadlines = {}
        self.delivering = set()
        self.next_send = {}
        self.backoff = {}
        self._reloads = {}
        self._recent = OrderedDict()

    def prune_expired(self, now=None):
        """Release idle-channel timestamps without shortening active limits."""
        now = time.monotonic() if now is None else now
        while self._recent and next(iter(self._recent.values())) <= now:
            self._recent.popitem(last=False)
        for name in ('deadlines', 'next_send', 'backoff'):
            values = getattr(self, name)
            setattr(self, name, {key: deadline for key, deadline in values.items() if deadline > now})

    async def setup(self):
        async with self.db.acquire() as connection:
            rows = await connection.fetchall('SELECT broadcaster_id, name, definition FROM custom_commands')
        self.commands = {}
        for row in rows:
            self.commands.setdefault(row['broadcaster_id'], {})[row['name']] = json.loads(row['definition'])

    async def reload(self, channel):
        # A newer save may finish its read first. Only its snapshot can publish,
        # even if it removed the last command in this channel.
        channel = str(channel)
        ticket = self._reloads[channel] = object()
        try:
            rows = await list_commands(self.db, channel)
            if self._reloads.get(channel) is not ticket:
                return
            if rows:
                self.commands[channel] = {row['command']['name']: row['command'] for row in rows}
            else:
                self.commands.pop(channel, None)
        finally:
            if self._reloads.get(channel) is ticket:
                del self._reloads[channel]

    async def handle(self, ctx):
        # Only called for an unknown command; registered commands and points aliases win.
        if not ctx.prefix or not ctx.invoked_with or ctx.message is None:
            return
        channel = str(ctx.broadcaster.id)
        command = self.commands.get(channel, {}).get(ctx.invoked_with.casefold())
        if not command or not command['enabled'] or 'trigger' in command:
            return
        parts = twitch_command_text(ctx.message)[len(ctx.prefix):].strip().split(maxsplit=1)
        await self._run(ctx, command, parts[1] if len(parts) > 1 else '')

    async def handle_chat(self, bot, payload):
        from config.settings import settings
        text = payload.text.strip().casefold()
        if not text or str(payload.chatter.id) == str(bot.bot_id):
            return
        if twitch_command_text(payload).lstrip().casefold().startswith(settings.PREFIX.casefold()):
            return
        if not are_channel_commands_enabled(bot, payload):
            return
        commands = self.commands.get(str(payload.broadcaster.id), {})
        for name in sorted(commands):
            command = commands[name]
            trigger = command.get('trigger')
            if not trigger or not command['enabled']:
                continue
            phrase = trigger['phrase'].strip().casefold()
            matches = text == phrase if trigger['mode'] == 'exact' else phrase in text
            if matches:
                async def send(message):
                    await bot.services.chat_identity.send_message(payload.broadcaster, message)
                ctx = SimpleNamespace(bot=bot, broadcaster=payload.broadcaster, chatter=payload.chatter,
                                      message=payload, send=send)
                await self._run(ctx, command, payload.text)
                return

    async def _run(self, ctx, command, args):
        channel = str(ctx.broadcaster.id)
        chatter = ctx.chatter
        if ctx.bot.services.chat_identity.is_custom_bot(str(chatter.id)):
            return
        role = 'broadcaster' if str(chatter.id) == channel else 'moderator' if chatter.moderator else 'everyone'
        if command['permission'] != 'everyone' and role not in {command['permission'], 'broadcaster'}:
            return
        if channel in self.delivering:
            return
        now = time.monotonic()
        if self.backoff.get(channel, 0) > now:
            return
        if self.deadlines.get(channel, 0) > now:
            return
        message_id = getattr(ctx.message, 'id', None)
        key = (channel, message_id)
        if message_id and self._recent.get(key, 0) > now:
            return
        proxy = SimpleNamespace(broadcaster=ctx.broadcaster, chatter=chatter,
                                command=SimpleNamespace(name=command['name'], qualified_name=command['name']))
        if not ctx.bot.services.command_slowmode.allow(proxy):
            return
        self.prune_expired(now)
        if message_id:
            self._recent[key] = now + REPLAY_SECONDS
            if len(self._recent) > MAX_RECENT_MESSAGES:
                self._recent.popitem(last=False)
        self.deadlines[channel] = now + command['cooldown']
        self.delivering.add(channel)
        try:
            try:
                result = await run_command(self.db, channel, command, user=chatter.name, channel_name=ctx.broadcaster.name, args=args, role=role)
            except ValueError as error:
                logging.getLogger(__name__).warning('Custom command %s in channel %s failed: %s', command['name'], channel, error)
                return
            await self._deliver(ctx, channel, result['messages'])
            stats = getattr(ctx.bot.services, "chatter_stats", None)
            if stats is not None and "trigger" not in command:
                await stats.record_command(ctx, command["name"])
        finally:
            self.delivering.discard(channel)

    async def _deliver(self, ctx, channel, messages):
        logger = logging.getLogger(__name__)
        retried = False
        for message in messages:
            if not message.strip():
                continue
            while True:
                delay = self.next_send.get(channel, 0) - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                self.next_send[channel] = time.monotonic() + 1.1
                try:
                    await ctx.send(message)
                    break
                except MessageRejectedError as error:
                    # Duplicate greetings must not prevent later, distinct replies.
                    logger.warning('Custom command reply rejected in channel %s (%s).', channel, error.code)
                    break
                except HTTPException as error:
                    if error.status != 429:
                        raise
                    self.backoff[channel] = time.monotonic() + 30
                    logger.warning('Custom command chat rate limited in channel %s; %s.', channel,
                                   'stopping delivery after one retry' if retried else 'retrying reply in 30 seconds')
                    if retried:
                        return
                    retried = True
                    await asyncio.sleep(30)
                    # Retry only this reply, never the interpreter or counter changes.
