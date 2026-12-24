"""Resolve a single edit in command positions only, before TwitchIO invokes guards."""
import re

from twitchio.ext.commands.view import StringView

from bot.command_registry import BASE_COMMAND_GROUPS, command_is_enabled
from bot.profiles import FeatureName, get_active_profile
from bot.shared.commands.helpers import are_channel_commands_enabled
from bot.shared_chat import is_shared_message

WORD = re.compile(r"\S+")

# Opt in by canonical callback name. New admin or economy routes stay exact-only.
ROOTS = frozenset("raid socials help stats choice 8ball dailies lucky smart height stinky lurk queue".split())
SCOPES = {
    "raid": frozenset("attack buy help shop inventory loot leaderboard".split()),
    "socials": frozenset("discord twitch youtube tiktok x kofi vgen throne website".split()),
}
DEFINITIONS = {
    definition.name: definition for group in BASE_COMMAND_GROUPS
    for definition in group.commands if definition.is_root_command
}


def one_edit(left: str, right: str) -> bool:
    """Threshold-one Damerau–Levenshtein in linear time, excluding exact matches."""
    if len(left) > len(right):
        left, right = right, left
    if len(right) - len(left) > 1:
        return False
    i = 0
    while i < len(left) and left[i] == right[i]:
        i += 1
    if len(left) != len(right):
        return left[i:] == right[i + 1:]
    if i == len(left):
        return False
    return left[i + 1:] == right[i + 1:] or (
        left[i:i + 2] == right[i:i + 2][::-1] and left[i + 2:] == right[i + 2:]
    )


def unique_command(token, registry, enabled):
    """Aliases of one callback count once. A collision never depends on iteration order."""
    token = token.casefold()
    if not 2 <= len(token) <= 64 or not token.isalnum():
        return None
    match = None
    for name, candidate in registry.items():
        if name.casefold() == token:
            return None  # Leave exact matches, including case policy, to TwitchIO.
        if one_edit(token, name.casefold()) and enabled(candidate.name):
            if match is not None and match is not candidate:
                return None
            match = candidate
    return match


def resolve_chat(ctx):
    bot = ctx.bot
    root = ctx.command
    if root is not None and root.name not in SCOPES:
        return
    if ctx.message is None or is_shared_message(ctx.message) or not are_channel_commands_enabled(bot, ctx):
        return
    channel = str(ctx.broadcaster.id)
    features = bot.services.features

    def enabled(name):
        definition = DEFINITIONS.get(name)
        if definition and not command_is_enabled(features, channel, definition):
            return False
        return name != "raid" or features.is_enabled(channel, FeatureName.POINTS)

    correcting_root = root is None
    if correcting_root:
        custom = getattr(bot.services, "custom_commands", None)
        local = custom.commands.get(channel, {}) if custom else {}
        token = ctx.invoked_with.casefold()
        if token in local:
            return
        root = unique_command(ctx.invoked_with, bot._commands, enabled)
        if root is None or root.name not in ROOTS or root.name not in DEFINITIONS:
            return

        # Never redirect an ambiguous near miss of a channel-owned command.
        profile = get_active_profile(channel)
        if profile and one_edit(token, profile.points.command_alias):
            return
        if any(cmd.get("enabled") and "trigger" not in cmd and one_edit(token, name)
               for name, cmd in local.items()):
            return

    # Read a token only from groups whose fallback does not take a user argument.
    # Keep the original payload and every character after the token untouched.
    view = ctx._view
    if root.name in SCOPES and enabled(root.name):
        word = WORD.search(view.buffer, view.index)
        if word:
            token = word.group()
            sub = root._commands.get(token)
            if sub is None:
                sub = unique_command(token, root._commands, lambda _: True)
                if sub and sub.name in SCOPES[root.name]:
                    ctx._view = StringView(view.buffer[:word.start()] + sub.name + view.buffer[word.end():])
                    ctx._view.index = view.index
            if correcting_root and (not sub or sub.name not in SCOPES[root.name]):
                return
    if correcting_root:
        ctx._command = root
        ctx._invoked_with = root.name
