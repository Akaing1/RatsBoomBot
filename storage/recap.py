"""Internal yearly rollup for Rat's Recap. No public routes or chat output."""

from collections import Counter
from datetime import date

SUMS = (
    "messages", "points_earned", "wins", "losses", "streams",
    "check_ins", "points_given", "points_received", "wager_wins", "wager_losses", "gambling_won", "gambling_lost",
    "boss_attacks", "boss_damage", "bosses_defeated", "final_hits", "pet_summons",
    "duplicate_summons", "pets_collected", "pet_levels", "wagered", "all_ins", "zero_balances",
    "critical_hits", "boss_rewards", "pet_xp",
)
PEAKS = ("biggest_win", "biggest_hit", "biggest_bet", "peak_balance")
# Automatic rewards, received gifts and boss resolutions can happen while offline.
ACTIVITY = ("messages", "watch_minutes", "streams", "check_ins", "points_given",
            "wins", "losses", "wager_wins", "wager_losses", "gambling_won", "gambling_lost", "boss_attacks")


async def attendance(connection, bounds, rows):
    # Reuse the payout ledger. Consecutive two-minute samples form one session.
    async with connection.execute("""
        SELECT p.broadcaster_id, p.interval_started_at, c.category
        FROM passive_point_payouts p LEFT JOIN recap_categories c
            USING (broadcaster_id, stream_id, interval_started_at)
        WHERE p.user_id = ? AND p.interval_started_at >= unixepoch(?)
            AND p.interval_started_at < unixepoch(?)
        ORDER BY p.interval_started_at
    """, bounds) as cursor:
        last, run, best, minutes, categories = {}, Counter(), Counter(), Counter(), Counter()
        while windows := await cursor.fetchmany(1024):
            for sample in windows:
                interval = sample["interval_started_at"]
                for scope in ("", sample["broadcaster_id"]):
                    if last.get(scope) == interval:
                        continue
                    run[scope] = run[scope] + 2 if last.get(scope) == interval - 120 else 2
                    best[scope] = max(best[scope], run[scope])
                    minutes[scope] += 2
                    last[scope] = interval
                if sample["category"]:
                    categories[sample["category"]] += 2
    claims = Counter()
    dates = set()
    for row in rows:
        if row["check_ins"]:
            claims[row["broadcaster_id"]] += row["check_ins"]
            dates.add(row["day"])
    return {
        "watch_minutes": minutes[""],
        "longest_session_minutes": best[""],
        "check_in_days": len(dates),
        "category_channel_minutes": dict(categories),
        "channel_attendance": {
            channel: {"watch_minutes": minutes[channel], "longest_session_minutes": best[channel],
                      "check_ins": claims[channel]}
            for channel in (set(minutes) | set(claims)) - {""}
        },
    }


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
        **await attendance(connection, bounds, rows),
        "gambling_net": totals["gambling_won"] - totals["gambling_lost"],
        "active_days": active_days,
        "longest_streak": longest,
        "community_days": dict(days),
        "home_channel": min(days, key=lambda c: (-days[c], -messages[c], c), default=None),
        "achievements": len({(r["broadcaster_id"], r["achievement_id"]) for r in unlocks}),
        "tiers_unlocked": len(unlocks),
        "tiers_by_level": dict(Counter(r["tier"] for r in unlocks)),
    }
