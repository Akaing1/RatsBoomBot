# Discord live notification foundation

The existing Twitch EventSub connection supplies stream starts. The new handler
returns immediately with an empty route list. It adds no subscriptions, OAuth
scopes or Discord gateway connection. Environment variables cannot enable it.
This candidate has no streamer controls or active announcement destinations.

Mocked tests verify that a destination must match both the guild and channel,
redirects and mentions are disabled, and duplicate stream starts are suppressed.
UAT checks the empty default with a synthetic start and verifies the ledger
schema without reading viewer records.

Migration 102 keys each delivery by broadcaster, stream, guild and channel.
A missing message ID marks an unconfirmed attempt. A crash or ambiguous timeout
can lose a notification because replay could otherwise duplicate a successful
send. The transport retries transient lookups, connection failures before
sending and rate limits up to three total attempts. Waits over 30 seconds skip
the event. Other processes and clients do not share the limiter.

References: [webhook API](https://docs.discord.com/developers/resources/webhook)
and [rate limits](https://docs.discord.com/developers/topics/rate-limits).
