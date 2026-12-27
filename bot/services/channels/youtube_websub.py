"""Offline WebSub subscriber building blocks. No HTTP routes, subscriptions or sends."""
from dataclasses import dataclass, field
from datetime import datetime
import hmac
import re
from xml.etree import ElementTree as ET

from storage.transactions import immediate_transaction


ATOM = "{http://www.w3.org/2005/Atom}"
YT = "{http://www.youtube.com/xml/schemas/2015}"
MAX_BYTES = 256 * 1024
MAX_ENTRIES = 100


def topic(channel_id: str) -> str:
    if not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", channel_id):
        raise ValueError("Invalid channel ID")
    return f"https://www.youtube.com/xml/feeds/videos.xml?channel_id={channel_id}"


def challenge_response(channel_id: str, pending_mode: str, params: dict[str, str]) -> str:
    """Caller supplies a trusted, unexpired pending intent and rejects duplicate parameters."""
    if pending_mode not in ("subscribe", "unsubscribe") or params.get("hub.mode") != pending_mode:
        raise ValueError("Unexpected subscription action")
    if params.get("hub.topic") != topic(channel_id):
        raise ValueError("Unexpected topic")
    challenge = params.get("hub.challenge", "")
    if not challenge or len(challenge) > 1024 or not challenge.isprintable():
        raise ValueError("Invalid challenge")
    if pending_mode == "subscribe" and not re.fullmatch(r"[1-9][0-9]{0,9}", params.get("hub.lease_seconds", "")):
        raise ValueError("Invalid lease")
    return challenge


@dataclass(frozen=True)
class Subscription:
    broadcaster_id: str
    channel_id: str
    secret: bytes = field(repr=False)
    enabled_at: datetime
    expires_at: datetime
    # Capture the exact OAuth connection generation at enrollment, never at delivery.
    connected_at: str | None = None

    def validate(self, now: datetime) -> None:
        topic(self.channel_id)
        if not self.broadcaster_id or not 32 <= len(self.secret) <= 199:
            raise ValueError("Missing owner or invalid subscription secret")
        if now.utcoffset() is None or not self.enabled_at <= now < self.expires_at:
            raise ValueError("Inactive subscription")


class _BoundedTree(ET.TreeBuilder):
    depth = 0
    nodes = 0

    def start(self, tag, attrs):
        self.depth += 1
        self.nodes += 1
        if self.depth > 16 or self.nodes > 3000:
            raise ValueError("Feed exceeds XML limits")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)

    def doctype(self, name, pubid, system):
        raise ValueError("DTD is not permitted")


def _one(entry, tag):
    nodes = entry.findall(tag)
    if len(nodes) != 1 or len(nodes[0]) or not nodes[0].text:
        raise ValueError("Missing or ambiguous entry field")
    return nodes[0].text


def notification_ids(link: Subscription, now: datetime, body: bytes, signature: str) -> tuple[str, ...]:
    link.validate(now)
    if len(body) > MAX_BYTES:
        raise ValueError("Oversized notification")
    expected = "sha256=" + hmac.digest(link.secret, body, "sha256").hex()
    if not signature or not signature.isascii() or not hmac.compare_digest(expected, signature):
        raise ValueError("Invalid notification signature")
    try:
        root = ET.fromstring(body.decode("utf-8"), parser=ET.XMLParser(target=_BoundedTree()))
    except ET.ParseError as exc:
        raise ValueError("Invalid XML") from exc
    links = [node.get("href") for node in root.findall(ATOM + "link") if node.get("rel") == "self"]
    entries = root.findall(ATOM + "entry")
    if root.tag != ATOM + "feed" or links != [topic(link.channel_id)] or len(entries) > MAX_ENTRIES:
        raise ValueError("Unexpected feed")
    ids = {}
    for entry in entries:
        video = _one(entry, YT + "videoId")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video) or _one(entry, YT + "channelId") != link.channel_id:
            raise ValueError("Unexpected video or channel")
        if _one(entry, ATOM + "id") != f"yt:video:{video}":
            raise ValueError("Inconsistent video identity")
        ids[video] = None
    return tuple(ids)


# Staging contract only. No startup DDL. Keep completed keys across lease renewals.
INBOX_SCHEMA = """
CREATE TABLE youtube_upload_inbox (
    broadcaster_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    video_id TEXT NOT NULL,
    completed INTEGER NOT NULL DEFAULT 0 CHECK (completed IN (0,1)),
    PRIMARY KEY (broadcaster_id, channel_id, video_id)
)
"""


async def stage_notification(db, link: Subscription, now: datetime, body: bytes, signature: str) -> None:
    ids = notification_ids(link, now, body, signature)
    if not ids:
        return
    async with db.acquire() as connection, immediate_transaction(connection):
        await connection.executemany(
            """INSERT INTO youtube_upload_inbox (broadcaster_id, channel_id, video_id)
               VALUES (?, ?, ?) ON CONFLICT (broadcaster_id, channel_id, video_id) DO NOTHING""",
            [(link.broadcaster_id, link.channel_id, video) for video in ids],
        )


async def verification_batch(db, link: Subscription, now: datetime) -> tuple[str, ...]:
    """One bounded page for videos.list. Reading this page never acknowledges work."""
    link.validate(now)
    async with db.acquire() as connection:
        rows = await connection.fetchall(
            """SELECT video_id FROM youtube_upload_inbox
               WHERE broadcaster_id = ? AND channel_id = ? AND completed = 0 ORDER BY rowid LIMIT 50""",
            (link.broadcaster_id, link.channel_id),
        )
    return tuple(row[0] for row in rows)


def videos_query(batch: tuple[str, ...]) -> dict[str, str]:
    if not 1 <= len(batch) <= 50 or any(not re.fullmatch(r"[A-Za-z0-9_-]{11}", i) for i in batch):
        raise ValueError("Invalid verification batch")
    return {"id": ",".join(batch), "part": "snippet,status,liveStreamingDetails"}


def verified_candidates(link: Subscription, now: datetime, batch: tuple[str, ...], response: dict) -> tuple[str, ...]:
    """Only public, processed, non-broadcast videos published during this opt-in."""
    link.validate(now)
    videos_query(batch)
    items = response.get("items")
    if not isinstance(items, list) or len(items) > len(batch):
        raise ValueError("Unexpected videos.list response")
    seen = set()
    candidates = []
    for item in items:
        video = item.get("id") if isinstance(item, dict) else None
        if video not in batch or video in seen:
            raise ValueError("Unexpected video identity")
        seen.add(video)
        snippet, status = item.get("snippet"), item.get("status")
        if not isinstance(snippet, dict) or not isinstance(status, dict):
            continue
        if snippet.get("channelId") != link.channel_id or snippet.get("liveBroadcastContent") != "none":
            continue
        if "liveStreamingDetails" in item or status.get("privacyStatus") != "public" or status.get("uploadStatus") != "processed":
            continue
        published = datetime.fromisoformat(snippet.get("publishedAt") or "")
        if published.utcoffset() is not None and link.enabled_at <= published <= now:
            candidates.append(video)
    return tuple(candidates)
