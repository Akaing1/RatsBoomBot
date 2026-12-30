"""Silent recap counters. No message text or command arguments."""

async def migrate(connection):
    await connection.execute("""
        CREATE TABLE recap_counts (
            user_id TEXT NOT NULL, year TEXT NOT NULL, broadcaster_id TEXT NOT NULL,
            kind TEXT NOT NULL, subject TEXT NOT NULL, amount INTEGER NOT NULL,
            PRIMARY KEY(user_id, year, broadcaster_id, kind, subject)
        ) WITHOUT ROWID
    """)
    await connection.execute("""
        CREATE TABLE recap_wagers (
            user_id TEXT NOT NULL, year TEXT NOT NULL, broadcaster_id TEXT NOT NULL,
            outcome INTEGER NOT NULL, streak INTEGER NOT NULL,
            win_record INTEGER NOT NULL, loss_record INTEGER NOT NULL,
            win_day TEXT, loss_day TEXT,
            PRIMARY KEY(user_id, year, broadcaster_id)
        ) WITHOUT ROWID
    """)
    await connection.execute("""
        CREATE TABLE recap_streams (
            broadcaster_id TEXT NOT NULL, stream_id TEXT NOT NULL, first_seen TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(broadcaster_id, stream_id)
        ) WITHOUT ROWID
    """)
    await connection.execute("""
        CREATE TABLE recap_categories (
            broadcaster_id TEXT NOT NULL, stream_id TEXT NOT NULL, interval_started_at INTEGER NOT NULL,
            category TEXT NOT NULL, PRIMARY KEY(broadcaster_id, stream_id, interval_started_at)
        ) WITHOUT ROWID
    """)
    await connection.execute("""
        CREATE INDEX recap_watch_windows ON passive_point_payouts(user_id, interval_started_at, broadcaster_id)
    """)
    for field in ("wagered", "biggest_bet", "all_ins", "peak_balance", "zero_balances",
                  "critical_hits", "boss_rewards", "pet_xp"):
        await connection.execute(f"ALTER TABLE recap_daily ADD COLUMN {field} INTEGER NOT NULL DEFAULT 0")

    for operation in ("INSERT", "UPDATE"):
        adding = operation == "INSERT"
        event = "INSERT" if adding else "UPDATE OF points"
        peak = "NEW.points" if adding else "MAX(OLD.points, NEW.points)"
        zero = "0" if adding else "OLD.points > 0 AND NEW.points = 0"
        condition = "NEW.points > 0" if adding else "NEW.points != OLD.points"
        await connection.execute(f"""
            CREATE TRIGGER recap_balance_{operation} AFTER {event} ON viewers WHEN {condition} BEGIN
                INSERT INTO recap_daily(user_id, day, broadcaster_id, peak_balance, zero_balances)
                VALUES(NEW.user_id, date('now'), NEW.broadcaster_id, {peak}, {zero})
                ON CONFLICT(user_id, day, broadcaster_id) DO UPDATE SET
                    peak_balance = MAX(peak_balance, excluded.peak_balance),
                    zero_balances = zero_balances + excluded.zero_balances;
            END
        """)
        delta = "NEW.contribution_points + NEW.final_hit_points + NEW.bonus_points"
        if not adding:
            delta += " - OLD.contribution_points - OLD.final_hit_points - OLD.bonus_points"
        await connection.execute(f"""
            CREATE TRIGGER recap_rewards_{operation} AFTER {operation} ON raid_boss_reward_summaries
            WHEN ({delta}) > 0 AND EXISTS (SELECT 1 FROM raid_boss_events
                WHERE id = NEW.event_id AND boss_tier IN ('mini','main')) BEGIN
                INSERT INTO recap_daily(user_id, day, broadcaster_id, boss_rewards)
                VALUES(NEW.user_id, date('now'), NEW.broadcaster_id, {delta})
                ON CONFLICT(user_id, day, broadcaster_id) DO UPDATE SET
                    boss_rewards = boss_rewards + excluded.boss_rewards;
            END
        """)
    await connection.execute("""
        CREATE TRIGGER recap_boss_type AFTER INSERT ON raid_boss_attacks
        WHEN NEW.damage > 0 AND EXISTS (SELECT 1 FROM raid_boss_events
            WHERE id = NEW.event_id AND boss_tier IN ('mini','main')) BEGIN
            INSERT INTO recap_counts
            SELECT NEW.user_id, strftime('%Y','now'), NEW.broadcaster_id, 'boss_type', boss_type, 1
            FROM raid_boss_events WHERE id = NEW.event_id
            ON CONFLICT DO UPDATE SET amount = amount + 1;
            INSERT INTO recap_daily(user_id, day, broadcaster_id, critical_hits)
            VALUES(NEW.user_id, date('now'), NEW.broadcaster_id, NEW.critical_hit)
            ON CONFLICT(user_id, day, broadcaster_id) DO UPDATE SET
                critical_hits = critical_hits + excluded.critical_hits;
        END
    """)
    await connection.execute("""
        CREATE TRIGGER recap_placement AFTER UPDATE OF status ON raid_boss_events
        WHEN OLD.status = 'active' AND NEW.status IN ('defeated','failed')
            AND NEW.boss_tier IN ('mini','main') BEGIN
            INSERT INTO recap_counts
            SELECT user_id, strftime('%Y','now'), NEW.broadcaster_id, 'boss_rank',
                RANK() OVER (ORDER BY SUM(damage) DESC), 1
            FROM raid_boss_contributions WHERE event_id = NEW.id
            GROUP BY user_id HAVING SUM(damage) > 0
            ON CONFLICT DO UPDATE SET amount = amount + 1;
        END
    """)
    await connection.execute("""
        CREATE TRIGGER recap_recovery AFTER UPDATE OF points ON viewers
        WHEN OLD.points > 0 AND NEW.points = 0 BEGIN
            INSERT INTO recap_counts VALUES(NEW.user_id, strftime('%Y','now'), NEW.broadcaster_id,
                'recovery', 'peak', 0) ON CONFLICT DO NOTHING;
        END
    """)
    await connection.execute("""
        CREATE TRIGGER recap_recovery_peak AFTER UPDATE OF points ON viewers
        WHEN NEW.points > OLD.points BEGIN
            UPDATE recap_counts SET amount = MAX(amount, NEW.points)
            WHERE user_id = NEW.user_id AND year = strftime('%Y','now')
                AND broadcaster_id = NEW.broadcaster_id AND kind = 'recovery' AND subject = 'peak';
        END
    """)
