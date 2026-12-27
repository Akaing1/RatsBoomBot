"""Shared validation for Discord previews and actual deliveries."""
import json
import re

from cryptography.fernet import Fernet

from config.settings import settings

DEFAULTS = {
    "stream": "{streamer} is live! {stream_url}",
    "upload": "{streamer} uploaded {title} — {video_url}",
    "clip": "New clip from {streamer}: {title} — {clip_url}",
}
LINKS = {
    "stream": ("stream_url", r"https://www\.twitch\.tv/[a-zA-Z0-9_]{1,25}"),
    "upload": ("video_url", r"https://www\.youtube\.com/watch\?v=[a-zA-Z0-9_-]{11}"),
    "clip": ("clip_url", r"https://clips\.twitch\.tv/[a-zA-Z0-9_-]+"),
}
EXAMPLES = {
    "stream": "https://www.twitch.tv/example",
    "upload": "https://www.youtube.com/watch?v=example1234",
    "clip": "https://clips.twitch.tv/ExampleClip",
}
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def escape(text):
    return re.sub(r"([\\*_~|`>\[\]()#])", r"\\\1", text.replace("\n", " ").replace("\r", " "))


def render(event, template, *, streamer="Example", title=None, category=None, url=None):
    if not isinstance(event, str) or event not in LINKS:
        raise ValueError("Choose a valid event.")
    if not isinstance(template, str) or not template.strip() or len(template) > 2000:
        raise ValueError("Enter a message between 1 and 2000 characters.")
    link, pattern = LINKS[event]
    if url is None:
        url = EXAMPLES[event]
    if not re.fullmatch(pattern, url):
        raise ValueError("Invalid provider link.")
    values = {"streamer": escape(streamer), "title": escape(title or "Untitled"), link: url}
    if event != "upload":
        values["category"] = escape(category or "Uncategorized")
    if re.search(r"[{}]", PLACEHOLDER.sub("", template)) or set(PLACEHOLDER.findall(template)) - values.keys():
        raise ValueError("Use only the listed placeholders for this event.")
    content = PLACEHOLDER.sub(lambda match: values[match[1]], template).strip()
    if not content or len(content.encode("utf-16-le")) > 4000:
        raise ValueError("Rendered message must fit within 2000 characters.")
    return content


def validate_events(events):
    if not isinstance(events, dict) or events.keys() != DEFAULTS.keys():
        raise ValueError("Provide settings for each event.")
    for event, item in events.items():
        if not isinstance(item, dict) or item.keys() != {"enabled", "template"} or type(item["enabled"]) is not bool:
            raise ValueError("Invalid event settings.")
        render(event, item["template"])


def encrypt(owner, webhook, token):
    return Fernet(settings.DISCORD_WEBHOOK_KEY).encrypt(json.dumps([owner, webhook, token]).encode())


def hook_url(row):
    data = Fernet(settings.DISCORD_WEBHOOK_KEY).decrypt(row["credential"])
    owner, webhook, token = json.loads(data)
    if (owner, webhook) != (row["broadcaster_id"], row["webhook_id"]):
        raise ValueError("Webhook binding mismatch.")
    return f"https://discord.com/api/v10/webhooks/{webhook}/{token}"
