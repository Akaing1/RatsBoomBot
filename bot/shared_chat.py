"""Helpers for Twitch chat payloads."""


def is_shared_message(payload) -> bool:
    source = getattr(payload, 'source_broadcaster', None)
    return source is not None and str(source.id) != str(payload.broadcaster.id)


def twitch_command_text(payload) -> str:
    """Match TwitchIO's reply prefix removal without changing the displayed text."""
    parent = getattr(getattr(payload, "reply", None), "parent_user", None)
    mention = getattr(parent, "mention", None)
    text = str(payload.text)
    return text.removeprefix(f"{mention} ") if mention else text
