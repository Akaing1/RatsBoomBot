from collections import defaultdict
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import asqlite
import pytest
from twitchio import ChatMessage
from twitchio.ext.commands.core import _CaseInsensitiveDict

from bot.bot import TwitchBot
from bot.command_resolution import one_edit, unique_command
from bot.profiles import ChannelProfile, FeatureName, PointsConfig, activate_profile, clear_profiles
from bot.services.channels.command_slowmode import CommandSlowmodeService
from bot.services.channels.custom_commands import CustomCommandService
from bot.component_loader import load_global_components
from rpg_minigame.service import RaidBossService
from storage.migration_runner import run_migrations


@pytest.mark.parametrize("token", ["atack", "attacck", "attock", "attcak"])
def test_one_edit(token):
    assert one_edit(token, "attack") and one_edit("attack", token)
    assert not one_edit("attack", "attack") and not one_edit("attckk", "attack")


def test_unique_by_callback_and_availability():
    a, b = NS(name="help"), NS(name="helm")
    registry = {"help": a, "held": a, "helm": b}
    assert unique_command("hel", registry, lambda _: True) is None
    assert unique_command("hel", registry, lambda name: name != "helm") is a
    assert unique_command("held", registry, lambda _: True) is None


@pytest.fixture
async def chat(tmp_path):
    activate_profile("1", ChannelProfile(channel_name="garden", points=PointsConfig(display_name="Petals")))
    bot = object.__new__(TwitchBot)
    bot._bot_id = "999"
    bot._commands = _CaseInsensitiveDict()
    bot._components = {}
    bot._get_prefix = "!"
    bot.dispatch = Mock()
    send = AsyncMock(return_value=None)
    features = Mock()
    async with asqlite.create_pool(str(tmp_path / "test.db")) as db:
        await run_migrations(db)
        async with db.acquire() as conn:
            await conn.execute("INSERT INTO viewers(broadcaster_id,user_id,username,points) VALUES ('1','2','alice',20000)")
            await conn.commit()
        raid = RaidBossService(bot, db)
        bot.services = NS(raid_bosses=raid, features=features, custom_commands=CustomCommandService(None),
                          stream_logs=NS(active_sessions={"1": NS(stream_id="live")}),
                          chat_identity=NS(send_message=send), command_slowmode=CommandSlowmodeService(None))
        bot._listeners = defaultdict(set)
        bot.services.broadcasters = NS(get_broadcasters=lambda: {})
        bot.services.chatter_stats = NS(resolve_identity=AsyncMock(return_value=None))
        await load_global_components(bot)

        async def dispatch(text, mod=False, reply=None, source=None):
            send.reset_mock()
            bot.dispatch.reset_mock()
            msg = Mock(spec=ChatMessage, text=text, reply=reply, source_broadcaster=source, id="m",
                       broadcaster=NS(id="1", name="garden"), chatter=NS(id="2", name="alice", moderator=mod))
            await bot.event_message(msg)
            assert msg.text == text
            assert send.await_count <= 1
            return send.call_args.args[1] if send.await_count else None

        try:
            yield bot, dispatch
        finally:
            clear_profiles()


async def test_cart_and_arguments(chat):
    bot, dispatch = chat
    raid = bot.services.raid_bosses
    assert "acquired" in await dispatch("!raid but berserk")
    assert "acquired" in await dispatch("!raidf buyt berserk")
    assert "2,500 Petals" in await dispatch("!riad byu fool lucky dice 2")
    assert "quantity" in await dispatch("!raid but berserkk")
    assert "quantity" in await dispatch("!raid but dice -2")
    assert "cannot afford" in await dispatch("!raid but dice 99")
    inventory = (await raid.get_inventory("1", "2"))[-1]
    assert (inventory["berserk"], inventory["fools_card"], inventory["lucky_dice"]) == (2, 1, 2)
    async with raid.db.acquire() as conn:
        assert (await conn.fetchone("SELECT points FROM viewers WHERE user_id='2'"))["points"] == 11500


async def test_scope_and_exclusions(chat):
    bot, dispatch = chat
    assert "no active boss" in await dispatch("!raid atack")
    assert "Boss Hunt guide" in await dispatch("!raid hepl")
    assert "Invalid raid" in await dispatch("!raid attcckk")
    assert "Invalid raid" in await dispatch("!raid edn", mod=True)
    assert await dispatch("!raidf end", mod=True) is None
    assert await dispatch("!raid end") is None
    assert "no active boss" in await dispatch("!raid end", mod=True)
    assert await dispatch("raid but berserk") is None
    assert await dispatch("!raidf buyt berserk") is not None
    bot.services.features.is_enabled.side_effect = lambda _, flag: flag != FeatureName.RAID_BOSSES
    assert await dispatch("!raidf buyt berserk") is None
    assert await dispatch("!raid but berserk") is None


async def test_precedence_and_slowmode(chat):
    bot, dispatch = chat
    bot.services.custom_commands.commands["1"] = {"raidf": {"enabled": True}}
    assert await dispatch("!raidf buyt berserk") is None
    error = bot.dispatch.call_args.kwargs["payload"]
    assert error.context.invoked_with == "raidf" and error.context.command is None
    custom = bot.services.custom_commands
    custom._run = AsyncMock()
    await bot.event_command_error(error)
    custom._run.assert_awaited_once_with(error.context, {"enabled": True}, "buyt berserk")
    assert await dispatch("!raidz buy berserk") is None  # close to both raid and raidf
    custom.commands.clear()
    await dispatch("!petals leaderboard")
    assert bot.dispatch.call_args_list[0].args[1].command.qualified_name == "points leaderboard"
    bot._commands["raidz"] = bot.get_command("socials")
    assert await dispatch("!raidx buy berserk") is None
    bot.services.command_slowmode.enabled_channels.add("1")
    assert "acquired" in await dispatch("!raid but berserk")
    assert await dispatch("!raid buy berserk") is None
    assert (await bot.services.raid_bosses.get_inventory("1", "2"))[-1]["berserk"] == 1


async def test_scoped_alias_and_non_command_text(chat, monkeypatch):
    bot, dispatch = chat
    link = AsyncMock()
    monkeypatch.setattr("bot.shared.commands.socials.send_extra_social_response", link)
    for text in ("!socials twitter", "!socails twiter", "!SOCIALS TWITTER"):
        await dispatch(text)
        assert link.await_args.args[-1] == "x"
    assert link.await_count == 3
    assert await dispatch("ordinary !raid but berserk") is None
    assert await dispatch("!raidf sell sword") is None
    assert await dispatch("!raidf spawn main magic", mod=True) is None
    bot.services.features.get_globals_enabled.return_value = False
    assert await dispatch("!raid but berserk") is None
    assert await dispatch("!raidf buyt berserk") is None
    async with bot.services.raid_bosses.db.acquire() as conn:
        assert (await conn.fetchone("SELECT points FROM viewers WHERE user_id='2'"))["points"] == 20000


async def test_overlay_recognizes_commands_without_dispatching(chat):
    from bot.services.channels.live_chat import LiveChatService

    bot, _ = chat
    service = LiveChatService(None, bot=bot)
    bot.services.command_slowmode.enabled_channels.add("1")
    bot.services.custom_commands.commands["1"] = {"local": {"enabled": True}, "off": {"enabled": False}}

    def publish(text):
        service.publish_twitch(NS(text=text, id=text, broadcaster=NS(id="1"), chatter=NS(id="2", name="alice")))

    commands = ["!raid shop", "!raidf buyt berserk", "!local", "!petals"]
    for text in commands:
        publish(text)
    bot._commands["raidz"] = bot.get_command("socials")
    ordinary = ["!raidx buy berserk", "!off", "hello"]
    for text in ordinary:
        publish(text)
    assert [row["message"] for row in service.history("1", "commands")] == commands
    assert [row["message"] for row in service.history("1", "chat")] == ordinary
    assert service._classify("1", "!raidf buyt berserk") == "chat"  # YouTube
    bot.dispatch.assert_not_called()
    assert not bot.services.command_slowmode.deadlines
    async with bot.services.raid_bosses.db.acquire() as conn:
        assert (await conn.fetchone("SELECT points FROM viewers WHERE user_id='2'"))["points"] == 20000


async def test_reply_arguments_and_overlay_preserve_original_message(chat):
    from bot.services.channels.live_chat import LiveChatService

    bot, dispatch = chat
    live = LiveChatService(None, bot=bot)
    custom = bot.services.custom_commands
    command = {"enabled": True}
    custom.commands["1"] = {
        "hello": command,
        "phrase": {"enabled": True, "trigger": {"mode": "contains", "phrase": "target"}},
    }
    custom._run = AsyncMock()
    reply = NS(parent_user=NS(mention="@one"))

    for text, parent, args in [
        ("!hello target text", None, "target text"),
        ("@one !hello target  text", reply, "target  text"),
        ("@one !hello", reply, ""),
        ("!hello @one target", reply, "@one target"),
    ]:
        custom._run.reset_mock()
        assert await dispatch(text, reply=parent) is None
        error = bot.dispatch.call_args.kwargs["payload"]
        await bot.event_command_error(error)
        await custom.handle_chat(bot, error.context.message)
        custom._run.assert_awaited_once_with(error.context, command, args)

    commands = ["@one !hello target", "@one !raidf buyt berserk", "@one !petals"]
    ordinary = ["@other !hello target", "@one just talking", "@one !raid shop"]
    for text in commands + ordinary:
        live.publish_twitch(NS(text=text, id=text, broadcaster=NS(id="1"), chatter=NS(id="2", name="alice"),
                               reply=reply if text != ordinary[-1] else None))
    assert [row["message"] for row in live.history("1", "commands")] == commands
    assert [row["message"] for row in live.history("1", "chat")] == ordinary
    assert "acquired" in await dispatch(commands[1], reply=reply)
    assert (await bot.services.raid_bosses.get_inventory("1", "2"))[-1]["berserk"] == 1


async def test_registered_commands_case_and_single_debit(chat):
    bot, dispatch = chat
    stats = await dispatch("!stats")
    assert "/chatters/alice/channels/garden" in stats
    assert await dispatch("!sttas") == stats
    assert await dispatch("!STTAS") == stats
    guide = await dispatch("!raid help")
    assert "Boss Hunt guide" in guide
    for text in ("!riad hepl", "!RAID HELP", "!RIAD HELP", "!RIAD HEPL"):
        assert await dispatch(text) == guide

    raid = bot.services.raid_bosses
    for count, text in enumerate(("!raid buy berserk", "!raidf buyt berserk", "!RAIDF BUY berserk"), 1):
        assert "acquired" in await dispatch(text)
        assert (await raid.get_inventory("1", "2"))[-1]["berserk"] == count
        async with raid.db.acquire() as conn:
            assert (await conn.fetchone("SELECT points FROM viewers WHERE user_id='2'"))["points"] == 20000 - count * 3000


async def test_registered_exact_only_and_disabled_routes(chat):
    bot, dispatch = chat
    for text in ("!mee", "!petss", "!gambel", "!pionts", "!seet", "!ra", "!rai", "!rad", "!luck", "!unknown",
                 "!riad craft sword", "!riad sell sword", "!riad equip sword", "!riad repair sword"):
        assert await dispatch(text, mod=True) is None
        assert bot.dispatch.call_args.kwargs["payload"].context.command is None
    for token in ("CRAFT", "SELL", "EQUIP", "REPAIR", "END", "crfat", "slell", "eqiup", "reapir"):
        assert "Invalid raid" in await dispatch(f"!raid {token}", mod=True)
    bot.services.features.is_global_command_enabled.return_value = False
    assert await dispatch("!sttas") is None
    assert bot.dispatch.call_args.kwargs["payload"].context.command is None


async def test_overlay_and_dispatch_prefix_and_shared_sources(chat, monkeypatch):
    from bot.services.channels.live_chat import LiveChatService

    bot, dispatch = chat
    live = LiveChatService(None, bot=bot)
    bot._get_prefix = "!!"
    monkeypatch.setattr("bot.services.channels.live_chat.settings.PREFIX", "!!")
    for text, source in (("!!sttas", NS(id="1")), ("!!stats", NS(id="8")),
                         (" !!sttas", None), ("!! sttas", None), ("!sttas", None), ("!!unknown", None)):
        assert await dispatch(text, source=source) is None
        row = live.publish_twitch(NS(text=text, broadcaster=NS(id="1"), source_broadcaster=source,
                                     chatter=NS(id="2", name="alice")))
        assert row.kind == "chat"
    assert "Your stats" in await dispatch("!!sttas")
    assert live._classify("1", "!!sttas", twitch=True) == "command"
