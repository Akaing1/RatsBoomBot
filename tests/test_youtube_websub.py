import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import hmac

import asqlite
import pytest

from storage.migrations.core.v104_youtube_upload_inbox import migrate as migrate_inbox

from bot.services.channels import youtube_websub as feed


NOW = datetime(2026, 1, 2, tzinfo=UTC)
CHANNEL = "UC" + "a" * 22
OTHER = "UC" + "b" * 22
LINK = feed.Subscription("one", CHANNEL, b"a" * 32, NOW - timedelta(days=1), NOW + timedelta(days=2))
VIDEO = "00000000001"


def atom(*videos, channel=CHANNEL):
    entries = "".join(f"""<entry><id>yt:video:{video}</id><yt:videoId>{video}</yt:videoId>
        <yt:channelId>{channel}</yt:channelId><title>Title</title></entry>""" for video in videos)
    return f"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
        <link rel="self" href="{feed.topic(channel)}"/>{entries}</feed>""".encode()


def signed(body, link=LINK):
    return "sha256=" + hmac.digest(link.secret, body, "sha256").hex()


def test_pending_challenge():
    params = {"hub.mode": "subscribe", "hub.challenge": "a+B/=", "hub.lease_seconds": "3600",
              "hub.topic": feed.topic(CHANNEL)}
    assert feed.challenge_response(CHANNEL, "subscribe", params) == "a+B/="
    for key, value in (("hub.mode", "unsubscribe"), ("hub.topic", feed.topic(OTHER)), ("hub.challenge", ""),
                       ("hub.lease_seconds", "0"), ("hub.lease_seconds", "-1")):
        with pytest.raises(ValueError):
            feed.challenge_response(CHANNEL, "subscribe", {**params, key: value})
    params.pop("hub.lease_seconds")
    params["hub.mode"] = "unsubscribe"
    assert feed.challenge_response(CHANNEL, "unsubscribe", params) == "a+B/="


@pytest.mark.parametrize("body", [
    atom("bad"), atom(VIDEO, channel=OTHER), atom(VIDEO).replace(CHANNEL.encode(), OTHER.encode(), 1),
    atom(VIDEO).replace(b"</entry>", b"<yt:videoId>00000000001</yt:videoId></entry>"),
    atom(VIDEO).replace(b"yt:video:0", b"yt:video:1"),
    b'<!DOCTYPE feed [<!ENTITY e "a">]>' + atom(VIDEO).replace(b"Title", b"&e;"),
    atom(VIDEO).replace(b"Title", b"<x>" * 20 + b"</x>" * 20),
    atom(VIDEO).replace(b"Title", b"<x/>" * 3001),
    atom(*([VIDEO] * 101)), atom(VIDEO) + b" " * feed.MAX_BYTES, b"<", b"\xff",
])
def test_reject_unsafe_or_misrouted_feeds(body):
    with pytest.raises(ValueError):
        feed.notification_ids(LINK, NOW, body, signed(body))


def test_authenticates_raw_bytes_and_active_subscription():
    body = atom(VIDEO)
    for signature in ("", "sha1=abc", signed(body + b" "), signed(body, replace(LINK, secret=b"b" * 32))):
        with pytest.raises(ValueError, match="signature"):
            feed.notification_ids(LINK, NOW, body, signature)
    with pytest.raises(ValueError, match="Inactive"):
        feed.notification_ids(LINK, LINK.expires_at, body, signed(body))
    assert feed.notification_ids(LINK, NOW, atom(), signed(atom())) == ()


@pytest.mark.asyncio
async def test_replay_edits_restart_and_scoping(tmp_path):
    path = str(tmp_path / "events.sqlite")
    other = replace(LINK, broadcaster_id="two", secret=b"b" * 32)
    different = replace(LINK, channel_id=OTHER, secret=b"c" * 32)
    body = atom(VIDEO, VIDEO)
    edit = body.replace(b"Title", b"Edited")
    async with asqlite.create_pool(path) as db:
        async with db.acquire() as connection:
            await migrate_inbox(connection)
        await asyncio.gather(*(feed.stage_notification(db, LINK, NOW, body, signed(body)) for _ in range(8)))
        await feed.stage_notification(db, LINK, NOW, edit, signed(edit))
        assert await feed.verification_batch(db, LINK, NOW) == (VIDEO,)
        assert await feed.verification_batch(db, other, NOW) == ()
        assert await feed.verification_batch(db, different, NOW) == ()
        await feed.stage_notification(db, other, NOW, body, signed(body, other))
        async with db.acquire() as connection:
            await connection.execute("UPDATE youtube_upload_inbox SET completed=1 WHERE broadcaster_id='one'")
    async with asqlite.create_pool(path) as db:
        await feed.stage_notification(db, LINK, NOW, edit, signed(edit))
        assert await feed.verification_batch(db, LINK, NOW) == ()
        assert await feed.verification_batch(db, other, NOW) == (VIDEO,)


@pytest.mark.asyncio
async def test_atomic_rejection_and_batched_verification(tmp_path):
    ids = tuple(f"{n:011}" for n in range(51))
    async with asqlite.create_pool(str(tmp_path / "events.sqlite")) as db:
        async with db.acquire() as connection:
            await migrate_inbox(connection)
        bad = atom(VIDEO, "bad")
        with pytest.raises(ValueError):
            await feed.stage_notification(db, LINK, NOW, bad, signed(bad))
        assert await feed.verification_batch(db, LINK, NOW) == ()
        body = atom(*ids)
        await feed.stage_notification(db, LINK, NOW, body, signed(body))
        first = await feed.verification_batch(db, LINK, NOW)
        assert first == ids[:50]
        assert feed.videos_query(first)["id"] == ",".join(first)
        assert await feed.verification_batch(db, LINK, NOW) == first
        with pytest.raises(ValueError):
            feed.videos_query(ids)
        async with db.acquire() as connection:
            await connection.execute("UPDATE youtube_upload_inbox SET completed=1 WHERE rowid<=50")
        assert await feed.verification_batch(db, LINK, NOW) == ids[50:]


def test_candidates_require_verified_public_upload_not_edit_or_broadcast():
    snippet = {"channelId": CHANNEL, "liveBroadcastContent": "none", "publishedAt": NOW.isoformat()}
    status = {"privacyStatus": "public", "uploadStatus": "processed"}
    item = {"id": VIDEO, "snippet": snippet, "status": status}

    def verify(*items):
        return feed.verified_candidates(LINK, NOW, (VIDEO,), {"items": list(items)})

    assert verify(item) == (VIDEO,)
    assert verify() == ()
    for changes in ({"channelId": OTHER}, {"liveBroadcastContent": "live"}, {"liveBroadcastContent": "upcoming"},
                    {"publishedAt": "2025-12-31T23:59:59Z"}, {"publishedAt": "2026-01-03T00:00:00Z"}):
        assert verify({**item, "snippet": {**snippet, **changes}}) == ()
    for changes in ({"privacyStatus": "unlisted"}, {"privacyStatus": "private"}, {"uploadStatus": "uploaded"}):
        assert verify({**item, "status": {**status, **changes}}) == ()
    assert verify({**item, "liveStreamingDetails": {}}) == ()
    with pytest.raises(ValueError):
        verify({**item, "id": "00000000002"})


@pytest.mark.asyncio
async def test_write_failure_rolls_back_entire_feed(tmp_path):
    import sqlite3

    async with asqlite.create_pool(str(tmp_path / "fault.sqlite")) as db:
        async with db.acquire() as connection:
            await migrate_inbox(connection)
            await connection.execute("""
                CREATE TRIGGER fail_second BEFORE INSERT ON youtube_upload_inbox
                WHEN NEW.video_id='00000000002' BEGIN SELECT RAISE(ABORT, 'simulated failure'); END
            """)
        body = atom(VIDEO, "00000000002")
        with pytest.raises(sqlite3.IntegrityError, match="simulated failure"):
            await feed.stage_notification(db, LINK, NOW, body, signed(body))
        assert await feed.verification_batch(db, LINK, NOW) == ()
