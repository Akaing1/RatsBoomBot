"""Internal yearly rollup for Rat's Recap. No public routes or chat output."""

from collections import Counter
from datetime import date

SUMS = (
    "messages", "points_earned", "wins", "losses", "watch_minutes", "streams",
    "check_ins", "points_given", "points_received", "wager_wins", "wager_losses", "gambling_won", "gambling_lost",
    "boss_attacks", "boss_damage", "bosses_defeated", "final_hits", "pet_summons",
    "duplicate_summons", "pets_collected", "pet_levels",
)
PEAKS = ("biggest_win", "biggest_hit")
# Automatic rewards, received gifts and boss resolutions can happen while offline.
ACTIVITY = ("messages", "watch_minutes", "streams", "check_ins", "points_given",
            "wins", "losses", "wager_wins", "wager_losses", "gambling_won", "gambling_lost", "boss_attacks")


async def yearly_recap(connection, user_id: str, year: int) -> dict:
    bounds = (user_id, date(year, 1, 1).isoformat(), date(year + 1, 1, 1).isoformat())
    rows = await connection.fetchall("""
        SELECT * FROM recap_daily WHERE user_id = ? AND day >= ? AND day < ?
        ORDER BY day, broadcaster_id
    """, bounds)
    totals = {key: sum(row[key] for row in rows) for key in SUMS}
    totals.update({key: max((row[key] for row in rows), default=0) for key in PEAKS})
    days = Counter()
    messages = Counter()
    previous = None
    active_days = longest = streak = 0
    for row in rows:
        channel = row["broadcaster_id"]
        if not channel or not any(row[key] for key in ACTIVITY):
            continue
        days[channel] += 1
        messages[channel] += row["messages"]
        day = date.fromisoformat(row["day"])
        if day != previous:
            active_days += 1
            streak = streak + 1 if previous and (day - previous).days == 1 else 1
            longest = max(longest, streak)
            previous = day

    unlocks = await connection.fetchall("""
        SELECT broadcaster_id, achievement_id, tier FROM achievement_unlocks
        WHERE user_id = ? AND unlocked_at >= ? AND unlocked_at < ?
    """, bounds)
    return {
        **totals,
        "gambling_net": totals["gambling_won"] - totals["gambling_lost"],
        "active_days": active_days,
        "longest_streak": longest,
        "community_days": dict(days),
        "home_channel": min(days, key=lambda c: (-days[c], -messages[c], c), default=None),
        "achievements": len({(r["broadcaster_id"], r["achievement_id"]) for r in unlocks}),
        "tiers_unlocked": len(unlocks),
        "tiers_by_level": dict(Counter(r["tier"] for r in unlocks)),
    }
