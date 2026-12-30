"""Owner-only tracked Twitch message deltas, grouped by existing UTC report day."""

import sqlite3
from datetime import UTC, datetime, timedelta


# Keep user_id and both day bounds on the recap_daily primary key. Filtering
# positive totals after grouping avoids scanning the channel-wide partial index.
DAILY_MESSAGES = """
    SELECT day, SUM(messages) FROM recap_daily
    WHERE user_id = ? AND day BETWEEN ? AND ? AND broadcaster_id != ''
      AND (? IS NULL OR broadcaster_id = ?)
    GROUP BY day HAVING SUM(messages) > 0
"""


async def viewer_activity(db, profile, verified_user_id, *, today=None):
    if not verified_user_id or str(profile["identity"]["user_id"]) != verified_user_id or db is None:
        return None
    channel = str(profile["channel"]["id"]) if "channel" in profile else None
    today = today or datetime.now(UTC).date()
    start = today - timedelta(weeks=15, days=today.weekday())
    params = (verified_user_id, start.isoformat(), today.isoformat(), channel, channel)
    try:
        async with db.acquire() as connection:
            rows = await connection.fetchall(DAILY_MESSAGES, params)
    except sqlite3.Error:
        return None
    return {"today": today.isoformat(), "start": start.isoformat(),
            "counts": {day: int(count) for day, count in rows}}
