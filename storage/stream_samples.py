"""Private observations from existing Twitch refreshes. No timer or API calls."""
import logging
import sqlite3
from datetime import UTC, datetime, timedelta

# No environment override. Activation and individual owner consent are separate gates.
ENABLED = False
OPTED_IN = frozenset()
MAX_ROWS = 366


def enabled(owner):
    return ENABLED and owner in OPTED_IN


# A single statement checks capacity and the last accepted minute under the
# SQLite writer lock. Never count downtime after a restart as observed time.
RECORD = """
    INSERT INTO stream_samples
    SELECT :owner, :day, :stream, :now, 1, :viewers, :viewers, 0
    WHERE (SELECT COUNT(*) FROM stream_samples WHERE broadcaster_id=:owner) < :cap
    ON CONFLICT(broadcaster_id,day,stream_id) DO UPDATE SET
        samples=samples+1, viewer_sum=viewer_sum+:viewers, peak=max(peak,:viewers),
        covered_seconds=covered_seconds+CASE
            WHEN last_seen=:previous AND :now-last_seen BETWEEN 1 AND 120
            THEN :now-last_seen ELSE 0 END,
        last_seen=:now
    WHERE :now/60 > last_seen/60
    RETURNING last_seen
"""

REPORT = """
    SELECT SUM(samples), SUM(viewer_sum), MAX(peak), SUM(covered_seconds),
           COUNT(DISTINCT stream_id)
    FROM stream_samples WHERE broadcaster_id=? AND day BETWEEN ? AND ?
"""


class StreamSamples:
    def __init__(self):
        self.previous = {}

    def interrupt(self, owner):
        self.previous.pop(owner, None)

    async def observe(self, db, owner, stream, now):
        identity = getattr(stream, "id", None)
        count = getattr(stream, "viewer_count", None)
        if (not enabled(owner) or not isinstance(identity, str) or not identity
                or getattr(getattr(stream, "user", None), "id", None) != owner
                or type(count) is not int or not 0 <= count <= 2**31 - 1):
            self.interrupt(owner)
            return
        last = self.previous.get(owner)
        if last and last[0] == identity and last[1] // 60 >= now // 60:
            return
        previous = last[1] if last and last[0] == identity else None
        mark = (identity, now)
        self.previous[owner] = mark
        try:
            async with db.acquire() as conn:
                if self.previous.get(owner) is not mark or not enabled(owner):
                    return
                await conn.fetchone(RECORD, dict(owner=owner, day=datetime.fromtimestamp(now, UTC).date().isoformat(),
                                                 stream=identity, now=now, viewers=count, previous=previous, cap=MAX_ROWS))
        except sqlite3.Error:
            logging.getLogger("RatBoomBot").warning("[Analytics] Stream sample unavailable.")


async def report(db, owner, today, days):
    if not enabled(owner):
        return None
    start = today - timedelta(days=days - 1)
    try:
        async with db.acquire() as conn:
            count, total, peak, seconds, streams = await conn.fetchone(
                REPORT, (owner, start.isoformat(), today.isoformat()))
            rows = await conn.fetchone("SELECT COUNT(*) FROM stream_samples WHERE broadcaster_id=?", (owner,))
    except sqlite3.Error:
        return None
    if not enabled(owner):
        return None
    return dict(count=count or 0, streams=streams, peak=peak, mean=round(total / count, 1) if count else None,
                seconds=seconds, capped=rows[0] >= MAX_ROWS)
