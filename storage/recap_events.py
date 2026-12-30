"""Bounded recap dimensions. Subjects are IDs, catalog entries or registered names."""

from collections import Counter


async def count(connection, user, channel, kind, subject, amount=1):
    await connection.execute("""
        INSERT INTO recap_counts(user_id,year,broadcaster_id,kind,subject,amount)
        VALUES(?,strftime('%Y','now'),?,?,?,?)
        ON CONFLICT DO UPDATE SET amount = amount + excluded.amount
    """, (user, channel, kind, subject, amount))


async def chat(connection, channel, user, payload, live):
    await connection.execute("""
        INSERT INTO recap_counts VALUES (?,strftime('%Y','now'),?,'chat_hour',strftime('%H','now'),1)
        ON CONFLICT DO UPDATE SET amount = amount + 1
    """, (user, channel))
    mentions = Counter(str(fragment.mention.id) for fragment in getattr(payload, "fragments", ()) or ()
                       if getattr(fragment, "mention", None) is not None)
    for target, amount in mentions.items():
        if target != user:
            await count(connection, user, channel, "mention", target, amount)
    if live is not None:
        parts = live.twitch_message_segments(channel, payload, getattr(payload, "text", ""))
        emotes = Counter((part.provider, part.text) for part in parts if part.type == "emote")
        for (provider, name), amount in emotes.items():
            await count(connection, user, channel, f"{provider}_emote", name, amount)


async def wager(connection, user, channel, bet, starting, ending, color):
    await connection.execute("""
        INSERT INTO recap_daily(user_id,day,broadcaster_id,wagered,biggest_bet,all_ins)
        VALUES(?,date('now'),?,?,?,?)
        ON CONFLICT DO UPDATE SET wagered = wagered + excluded.wagered,
            biggest_bet = MAX(biggest_bet, excluded.biggest_bet), all_ins = all_ins + excluded.all_ins
    """, (user, channel, bet, bet, int(starting == bet)))
    if color in ("red", "black", "green"):
        await count(connection, user, channel, "roulette", color)
    result = (ending > starting) - (ending < starting)
    if not result:
        return
    # Keep one uncapped run per channel and one across all channels. Reset each UTC year.
    await connection.execute("""
        WITH scopes(channel) AS (VALUES (:channel), ('')),
        runs AS (
            SELECT scopes.channel, CASE WHEN prev.outcome = :result THEN prev.streak + 1 ELSE 1 END AS length
            FROM scopes LEFT JOIN recap_wagers prev ON prev.user_id = :user
                AND prev.year = strftime('%Y','now') AND prev.broadcaster_id = scopes.channel
        )
        INSERT INTO recap_wagers
        SELECT :user, strftime('%Y','now'), channel, :result, length,
            CASE WHEN :result = 1 THEN length ELSE 0 END,
            CASE WHEN :result = -1 THEN length ELSE 0 END,
            CASE WHEN :result = 1 THEN date('now') END,
            CASE WHEN :result = -1 THEN date('now') END
        FROM runs WHERE 1
        ON CONFLICT DO UPDATE SET outcome = excluded.outcome, streak = excluded.streak,
            win_day = CASE WHEN excluded.win_record > win_record THEN excluded.win_day ELSE win_day END,
            loss_day = CASE WHEN excluded.loss_record > loss_record THEN excluded.loss_day ELSE loss_day END,
            win_record = MAX(win_record, excluded.win_record),
            loss_record = MAX(loss_record, excluded.loss_record)
    """, {"channel": channel, "result": result, "user": user})


async def enabled(connection):
    # PointsService also supports standalone databases without application migrations.
    return await connection.fetchone("SELECT 1 FROM sqlite_master WHERE name='recap_counts' AND type='table'")
