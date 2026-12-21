"""Collect forward-only recap statistics using the same UTC days as migration 90."""


async def migrate(connection):
    for field in (
        "watch_minutes", "streams", "check_ins", "points_given", "points_received",
        "wager_wins", "wager_losses", "gambling_won", "gambling_lost", "biggest_win", "boss_attacks", "boss_damage",
        "biggest_hit", "bosses_defeated", "final_hits", "pet_summons", "duplicate_summons",
        "pets_collected", "pet_levels",
    ):
        await connection.execute(f"ALTER TABLE recap_daily ADD COLUMN {field} INTEGER NOT NULL DEFAULT 0")

    async def counter(name, event, condition="1", channel="NEW.broadcaster_id", **metrics):
        updates = []
        for field in metrics:
            value = f"MAX({field}, excluded.{field})" if field.startswith("biggest_") else f"{field} + excluded.{field}"
            updates.append(f"{field} = {value}")
        await connection.execute(f"""
            CREATE TRIGGER recap_{name} AFTER {event} WHEN {condition} BEGIN
                INSERT INTO recap_daily (user_id, day, broadcaster_id, {', '.join(metrics)})
                VALUES (NEW.user_id, date('now'), {channel}, {', '.join(metrics.values())})
                ON CONFLICT(user_id, day, broadcaster_id) DO UPDATE SET {', '.join(updates)};
            END
        """)

    await counter("presence", "INSERT ON passive_point_payouts", watch_minutes="2")
    await counter("visit", "INSERT ON community_stream_visits", streams="1")
    await counter("daily", "INSERT ON redeem_claims", "NEW.redeem_type = 'daily'", check_ins="1")
    for operation in ("INSERT", "UPDATE"):
        won = "NEW.winnings" if operation == "INSERT" else "MAX(0, NEW.winnings - OLD.winnings)"
        lost = "NEW.losses" if operation == "INSERT" else "MAX(0, NEW.losses - OLD.losses)"
        await counter(f"wager_{operation}", f"{operation} ON viewer_gambling_totals",
                      f"{won} + {lost} > 0", gambling_won=won, gambling_lost=lost, biggest_win=won,
                      wager_wins=f"({won} > 0)", wager_losses=f"({lost} > 0)")

    # A flag activation is stored as a zero-damage attack. Ignore it and seasonal encounters.
    regular_damage = """
        NEW.damage > 0 AND EXISTS (SELECT 1 FROM raid_boss_events
            WHERE id = NEW.event_id AND boss_tier IN ('mini', 'main'))
    """
    await counter("bonus", "INSERT ON raid_boss_bonus_contributions", regular_damage, boss_damage="NEW.damage")
    await counter("attack", "INSERT ON raid_boss_attacks", regular_damage, boss_attacks="1", boss_damage="NEW.damage", biggest_hit="NEW.damage")
    await connection.execute("""
        CREATE TRIGGER recap_victory AFTER UPDATE OF status ON raid_boss_events
        WHEN OLD.status = 'active' AND NEW.status = 'defeated' AND NEW.current_hp = 0
             AND NEW.boss_tier IN ('mini','main')
        BEGIN
            INSERT INTO recap_daily (user_id, day, broadcaster_id, bosses_defeated, final_hits)
            SELECT user_id, date('now'), NEW.broadcaster_id, 1,
                   CASE WHEN user_id = NEW.final_hitter_id THEN 1 ELSE 0 END
            FROM (
                SELECT user_id FROM raid_boss_attacks WHERE event_id = NEW.id AND damage > 0
                UNION
                SELECT user_id FROM raid_boss_bonus_contributions WHERE event_id = NEW.id AND damage > 0
            ) WHERE 1
            ON CONFLICT(user_id, day, broadcaster_id) DO UPDATE SET
                bosses_defeated = bosses_defeated + 1, final_hits = final_hits + excluded.final_hits;
        END
    """)
    # Pet ownership and XP are global, even when earned while visiting a channel.
    await counter("pet", "INSERT ON user_pets", channel="''", pets_collected="1")
    await counter("levels", "UPDATE OF level ON user_pets", "NEW.level > OLD.level",
                  channel="''", pet_levels="NEW.level - OLD.level")
