# Discord live notification foundation

The existing Twitch EventSub connection supplies stream starts. The new handler
returns immediately with an empty route list. It adds no subscriptions, OAuth
scopes or Discord gateway connection. Environment variables cannot enable it.
The staged settings require explicit opt-in for each destination and event.
No Discord grants, subscriptions or destinations are provisioned by default.

Upload retries require a healthy shared YouTube budget, an injected subscription
lookup and a video lookup. With those prerequisites and the media gate enabled,
one worker checks up to 100 inbox entries per tick and waits a minute between ticks.
This branch leaves the callback unregistered and the worker off.

The operator-controlled media gate is off. When enabled with a webhook key,
independent YouTube discovery requests status in the existing quota-approved
broadcast lookup, even if no destination has opted in. There is no extra poll.
Delivery requires a destination opted into `youtube_live`, the same linked
account and an attached chat for a single public live broadcast. Streams
without an attached chat do not trigger announcements.

Mocked tests verify that a destination must match both the guild and channel,
redirects and mentions are disabled, and duplicate stream starts are suppressed.
The test suite checks the empty default with a synthetic start and verifies the ledger
schema without reading viewer records.

Migration 102 keys each delivery by broadcaster, stream, guild and channel.
A missing message ID marks an unconfirmed attempt. A crash or ambiguous timeout
can lose a notification because replay could otherwise duplicate a successful
send. The transport retries transient lookups, connection failures before
sending and rate limits up to three total attempts. Waits over 30 seconds skip
the event. Other processes and clients do not share the limiter.

Only a confirmed Twitch clip matching the command receipt and broadcaster
can trigger the command announcement path. The bot uses a neutral title and
suppresses Discord previews. Opening the public Twitch link can still reveal
the original title, including the requester’s name. Viewer clips have their
own opt-in. Both categories share duplicate protection.

References: [webhook API](https://docs.discord.com/developers/resources/webhook)
and [rate limits](https://docs.discord.com/developers/topics/rate-limits).

The viewer clip adapter remains unscheduled. When supplied with a test source,
it checks up to 50 clips per minute per owner. A second page uses the next
minute’s check and requires unchanged consent. Cursors expire after two minutes.
Clips older than five minutes, downtime clips and busy windows beyond two pages
can be missed. A remaining cursor on page two produces a warning without IDs.
