# Discord live notifications

Disabled by default. With broadcaster and server approval, an operator can set
`DISCORD_STREAM_ROUTES` in the deployment secret store to a JSON array and restart the bot.
Each entry maps one Twitch broadcaster to one Discord server and text channel.
Use a dedicated incoming webhook created for that channel. No Discord bot token,
gateway connection or extra Twitch scopes are required. Example with dummy values only:

```json
[{"broadcaster_id":"31","guild_id":"21","channel_id":"11","webhook":"https://discord.com/api/webhooks/71/placeholder"}]
```

Remove a route and restart to opt out. Delete or rotate the webhook in Discord
to revoke it immediately. Keep environments separate. Never use the patch notes
webhook or commit real URLs. Invalid configuration or duplicate destinations for
the same broadcaster disable this sender. Discord 401/403/404 responses stop
further requests to that webhook until restart.

Only Twitch EventSub live starts trigger messages. The sender verifies the
incoming webhook's guild and channel before posting, disables mentions and
redirects, and requests confirmation. The check and send are separate API calls.
Revoke a webhook before moving it to a different channel. No catch-up polling.

Migration 102 adds a ledger keyed by broadcaster, stream, guild and channel.
A null message ID means the send was claimed but unconfirmed. Avoid replaying
such rows automatically. A crash or ambiguous POST timeout/server error can
lose a notification, but won't cause a second POST on event redelivery.
The sender tries at most three times for transient lookups, connection failures
before sending, and 429s. Rate limits apply conservatively across this sender
in one bot process. Waits over 30 seconds skip the event without retrying early.
Other webhook clients and processes do not share this limiter.

References: [webhook API](https://docs.discord.com/developers/resources/webhook)
and [rate limits](https://docs.discord.com/developers/topics/rate-limits).
