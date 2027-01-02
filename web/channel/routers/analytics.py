"""Private channel chat totals. Never return individual chatter records."""
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request

from web.channel.routers import community
from storage import stream_samples
from web.viewer.auth import viewer_user_id
from web.viewer.routers import streamer_dashboard_url
from web.shared.common import templates
from web.state import get_bot, get_db

router = APIRouter()
router.include_router(community.router)

CHAT_SQL = """
WITH chat AS (
    SELECT day, user_id, messages
    FROM recap_daily INDEXED BY recap_channel_chat
    WHERE broadcaster_id = ? AND day BETWEEN ? AND ? AND messages > 0
), people AS (
    SELECT user_id, COUNT(*) AS active_days FROM chat GROUP BY user_id
)
SELECT day, SUM(messages) AS messages, COUNT(*) AS chatters,
       (SELECT COUNT(*) FROM people) AS unique_count,
       (SELECT COUNT(*) FROM people WHERE active_days >= 2) AS returning_count
FROM chat GROUP BY day ORDER BY day
"""


async def chat_activity(db, channel_id, today, days):
    start = today - timedelta(days=days - 1)
    async with db.acquire() as connection:
        # Fail closed if the reporting index is unavailable. INDEXED BY also
        # prevents an accidental all-channel scan if the query changes later.
        if not await connection.fetchone(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='recap_channel_chat'"
        ):
            return None
        rows = await connection.fetchall(CHAT_SQL, (channel_id, start.isoformat(), today.isoformat()))
    by_day = {row["day"]: row for row in rows}
    dates = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    return {
        "messages": sum(row["messages"] for row in rows),
        "unique": rows[0]["unique_count"] if rows else 0,
        "returning": rows[0]["returning_count"] if rows else 0,
        "series": [by_day.get(day) or {"day": day} for day in dates],
    }


async def observations(db, owner, today, days):
    start = today - timedelta(days=days - 1)
    bounds = (owner, start.isoformat(), (today + timedelta(days=1)).isoformat())
    async with db.acquire() as conn:
        indexes = await conn.fetchall("""SELECT name FROM sqlite_master WHERE type='index'
            AND name IN ('owner_streams','owner_categories','owner_commands','idx_redeem_claims_dashboard_recent')""")
        if len(indexes) != 4:
            return None
        streams = await conn.fetchall("""
            SELECT date(first_seen) AS day, COUNT(*) AS total, MAX(first_seen) AS latest
            FROM recap_streams INDEXED BY owner_streams
            WHERE broadcaster_id=? AND first_seen>=? AND first_seen<? GROUP BY day ORDER BY day
        """, bounds)
        claims = await conn.fetchall("""
            SELECT date(created_at) AS day, COUNT(*) AS total FROM redeem_claims
            INDEXED BY idx_redeem_claims_dashboard_recent
            WHERE broadcaster_id=? AND created_at>=? AND created_at<? GROUP BY day
        """, bounds)
        categories = await conn.fetchall("""
            SELECT category, COUNT(*) AS samples FROM recap_categories INDEXED BY owner_categories
            WHERE broadcaster_id=? AND interval_started_at>=unixepoch(?) AND interval_started_at<unixepoch(?)
            GROUP BY category ORDER BY samples DESC, category LIMIT 5
        """, bounds)
        commands = await conn.fetchone("""
            SELECT SUM(amount) AS total FROM recap_counts INDEXED BY owner_commands
            WHERE broadcaster_id=? AND year=? AND kind='command'
        """, (owner, str(today.year)))
    return dict(streams={r["day"]: r["total"] for r in streams},
                claims={r["day"]: r["total"] for r in claims}, categories=categories,
                latest=streams[-1]["latest"].replace(" ", "T") + "Z" if streams else None,
                commands=commands["total"], year=today.year)


async def _require_owner(request, services, owner):
    if (viewer_user_id(request) != owner or getattr(request.state, "channel_access", None) is not None
            or not await streamer_dashboard_url(request, services, owner)):
        raise HTTPException(403, "Only the channel owner can view analytics.")


@router.get("/me/analytics")
@router.get("/channel/analytics")
async def analytics(request: Request, days: int = 7):
    owner = viewer_user_id(request)
    if not owner:
        raise HTTPException(401, "Sign in to My account.")
    bot, db = get_bot(), get_db()
    if not bot or not bot.services or db is None:
        raise HTTPException(503, "Analytics unavailable.")
    await _require_owner(request, bot.services, owner)
    if days not in (7, 30):
        raise HTTPException(422, "Select 7 or 30 days.")
    today = datetime.now(UTC).date()
    activity = await chat_activity(db, owner, today, days)
    observed = await observations(db, owner, today, days) if activity else None
    if observed:
        for i, row in enumerate(activity["series"]):
            activity["series"][i] = dict(row, streams=observed["streams"].get(row["day"], ""),
                                         claims=observed["claims"].get(row["day"], ""))
    samples = await stream_samples.report(db, owner, today, days) if observed else None
    # A session or broadcaster may have been revoked while the report was running.
    await _require_owner(request, bot.services, owner)
    return templates.TemplateResponse(
        request=request, name="channel/analytics.html",
        context={"directory_enabled": community.ENABLED, "activity": activity, "days": days, "observed": observed, "samples": samples},
        headers={"Cache-Control": "private, no-store"}, status_code=503 if activity is None else 200,
    )
