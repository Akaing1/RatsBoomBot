async def migrate(connection):
    await connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_redeem_claims_dashboard_recent
        ON redeem_claims (broadcaster_id, created_at DESC, id DESC)
    """)
    await connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_redemption_events_dashboard_recent
        ON redemption_events (broadcaster_id, redeemed_at DESC)
    """)
