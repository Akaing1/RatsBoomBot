# RatsBoomBot

RatsBoomBot is a multi-channel Twitch chatbot and streamer dashboard built with Python, TwitchIO, FastAPI, and SQLite. It provides shared Twitch automation while allowing each connected broadcaster to have their own commands, messages, loyalty currency, redeems, game integrations, and feature defaults.

The project is privately operated for Ninjakaing and a growing group of stream communities. Core broadcaster onboarding is self-service on the hosted website; specialized integrations and premium features may require maintainer assistance.

The [working version](config/version.py) is **20.0.0** on `release/20.0.0` (staging only). The latest published release is **v19.0.3**.

### Discord integration preview

This branch preserves the [Discord delivery safeguards](docs/discord-streams.md), announcement settings, media inbox, viewer linking and private read-only points and profile commands. Each destination requires explicit opt-in. Delivery and account linking remain disabled. Version 20 has no shared UAT deployment.

Migrations 102–106 retain their original numbers and schema on both branches. Carry later v19 fixes forward selectively, preserving the Discord modules and their tests. Do not import the v19 removal commit or replay these migrations. Reconcile future migration numbers against the current registry before review. Activation, retention and public release require separate approval.

The 20.0.0 staging candidate adds migration 107 for inert Google identity binding
(`YOUTUBE_OPENID_ENABLED=false`) and private owner-scoped analytics indexes in
migrations 108–109 over existing data. Google permissions are unchanged and no grants are revoked.

The standalone Analytics Hub is available to verified channel owners by direct
URL at `/me/analytics`. The profile link remains hidden. The 7- and 30-day
views use existing reporting days, with boundaries displayed in local time.
They show messages, unique and returning chatters, streams first observed,
redeem claims and category samples. Command totals are annual. The hub adds
no tracking or sharing. Duration, audience history, Discover and Favorites
remain unavailable.
Migration 110 prepares empty, disabled directory tables. In isolated tests, verified
streamer owners can list only their Twitch name and link. Bookmarks stay private.
Withdrawing a listing invalidates saved links and removes incoming bookmarks.
Migration 111 prepares empty stream-day aggregates. Sampling is hard-disabled.
A separate explicit owner opt-in allowlist is empty. Neither directory consent
nor signing in authorizes sampling. Review consent and retention before enabling.
Existing Twitch refreshes can supply at most one reading per stream per reporting
minute. Peak and arithmetic mean describe samples only. Coverage joins adjacent
observations up to 120 seconds apart within one reporting day and process.
It excludes missed starts, ends, restarts and longer gaps. No history is inferred.
Capture stops at 366 stream-day rows per channel without automatic deletion.

Activation beyond this
candidate requires owner approval, OAuth and privacy/security review,
migration-order verification, and the normal CI/UAT gates.

[Website](https://ratsboombot.com) · [My account](https://ratsboombot.com/me) · [Patch notes](https://ratsboombot.com/patch-notes) · [Local development](docs/development.md)

## Highlights

- Multi-channel Twitch chat and EventSub handling
- Channel-specific profiles, commands, currencies, messages, and feature defaults
- Twitch OAuth for the bot account and connected broadcasters
- Optional premium per-channel Twitch bot identities with automatic fallback
- Public global and per-channel chatter profiles with searchable community statistics
- Persistent loyalty points, achievements, counters, redeem history, settings, and moderation data
- Global pet collections, summon tickets, equipment, and passive bonuses
- Boss Hunt encounters with weapons, crafting, consumables, loot, and adaptive mini-boss difficulty
- Combined Twitch/YouTube chat with platform-aware sending and emotes
- Twitch raid browser with recommendations, favorites, stream previews, and raid countdowns
- Daily, first, second, self-timeout, and targeted-timeout redeems
- Streamer.bot and Mix It Up redeem-history import tools
- Viewer queues managed through chat or either dashboard
- Native Twitch shoutout queue with cooldown and retry protection
- Automatic first-chat shoutouts for selected profile users
- Incoming and outgoing raid responses
- Viewer-created 60-second and 30-second Twitch clips
- Optional game integrations, including Overwatch session tracking and League champion statistics
- Channel-isolated stream logs with retention, downloads, and manual deletion
- Real-time server performance and application logs
- Shared moderator dashboards with revocable Moderator and Super moderator roles
- For You workspace with notes, quotes, and a filterable clip viewer with downloads
- Dashboard polls, predictions, follower statistics, and raid favorites
- Searchable settings with individual timer and redeem controls
- Connected community profiles, searchable Help, and Boss Hunt guides
- Public patch-note archive and release articles
- Administrator and Twitch-authenticated channel dashboards
- SQLite migrations, deployment backups, health checks, and automated tests

For a first visit, start with [local development](docs/development.md), [moderator access](docs/moderator-access.md), or the [Linux deployment guide](deploy/linux/README.md). Maintainers can also consult [timer rotation](docs/timer_rotation.md), [command slow mode](docs/command-slowmode.md), and [syncing channel user lists](docs/user-list-sync.md).

## Tech Stack

- Python 3.13 for CI and deployment
- TwitchIO 3.2
- FastAPI and Uvicorn
- SQLite and asqlite
- Jinja2 and Starlette signed sessions
- HTTPX
- Argon2 password hashing
- Rich logging
- pytest and pytest-asyncio; Node.js built-in test runner for frontend tests

## Project Structure

```text
RatsBoomBot
├── app/                    Shared bot and web runtime
├── bot/
│   ├── channels/           Broadcaster profiles, commands, and game modules
│   ├── services/
│   │   ├── channels/       Broadcaster state, settings, and feature overrides
│   │   ├── engagement/     Redeems, counters, clips, and game lookups
│   │   ├── stream/         Timers, ads, shoutouts, and stream logs
│   │   └── support/        Help and moderation services
│   └── shared/             Reusable commands and EventSub listeners
├── config/                 Environment settings and application version
├── deploy/                 Linux, systemd, backup, and Windows deployment tools
├── docs/                   Project documentation and style guide
├── loyalty/                Loyalty balances, gambling, duels, and passive payouts
├── viewer_queue/           Persistent viewer queues and queue moderation
├── pets/                   Pet ownership and passive bonuses
├── rpg_minigame/           Boss encounters, inventory, loot, and RPG settings
├── scripts/                Administration and data-import utilities
├── storage/                Database access and versioned migrations
├── tests/                  Automated tests
├── web/
│   ├── admin/              Administrator authentication and routes
│   ├── channel/            Broadcaster authentication and routes
│   ├── public/             Public profiles, guides, and patch notes
│   ├── viewer/             Chatter sign-in, account actions, and delegated moderator access
│   ├── shared/             Shared web helpers, raid discovery, and preview chat
│   ├── templates/          Dashboard pages
│   └── static/             Styles and assets
└── main.py                 Application entry point
```

Feature services live in `loyalty/`, `viewer_queue/`, `pets/`, and `rpg_minigame/`. Commands, stream events, and web routes connect these packages through the service container. See [feature package boundaries](docs/feature-packages.md) for ownership and dependencies.

Commands validate chat input, services own shared behavior and persistence, and profiles define broadcaster-specific configuration. The runtime starts and stops the Twitch bot and FastAPI application together.

## Channel Profiles

Profiles live under `bot/channels/<channel_name>/`. Each profile can configure:

- Enabled components and protected Twitch users
- Feature, command-group, and individual-command defaults
- Timer, community, raid, shoutout, clip, point, and redeem messages
- Loyalty currency, reward rate, gambling, and duels
- Daily, first, second, self-timeout, and targeted-timeout rewards
- Optional persistent counters attached to targeted redeems
- Selected first-chat shoutout users
- Profile-specific game integrations

The repository includes a disabled `template_profile`. Dashboard overrides are stored separately from profile defaults; resetting an override returns the channel to its configured default.

## Engagement Features

### Loyalty Points

Each channel can name its currency and choose its command. The shared system supports passive chat rewards, balance checks, leaderboards, moderator grants, broadcaster resets, gambling, and viewer duels.

Passive loyalty worker transitions are serialized across stream start, offline,
and shutdown transitions, so a stale worker cannot continue paying after a
newer lifecycle event. Existing payout and permission rules are unchanged.

Points can remain disabled without disabling unrelated redeem tracking. Meinya silently awards 500 petals for a new subscription and 200 petals for a cheer of at least 100 Bits. These rewards use existing subscription and chat-message events and do not require additional OAuth scopes.

### Chatter Profiles

`!stats [@username]` links to a chatter's profile for the current channel; `!me [@username]` links to their global profile. Both default to the invoking chatter when no username is supplied. Names work with or without `@`; unknown chatters receive a profile-not-found reply. Chatter sign-in provides account actions, including channel-specific shopping, crafting, selling, and gambling. Global profiles summarize exact tracked messages, channels visited, raid damage, boss participation, final hits, and bot-earned loyalty rewards. Each connected channel links to a detail page with the chatter's current balance, lifetime earnings, redeems, raid record, and inventory.

Historical message totals are seeded from the previous point-eligible message count. After migration 13, every non-bot message is counted independently of the loyalty cooldown. Historical lifetime earnings begin with the balance present at migration; future totals include chat, redeem, raid, gamble, and other bot rewards while excluding moderator grants and viewer transfers.

Chatter level combines XP from permanent achievement unlocks and contributed boss clears across communities. See [global chatter levels](docs/chatter-levels.md) for the curve and XP values.

### Rat’s Recap

Rat’s Recap covers the 2027 UTC calendar year. Apply migrations through 98 before 2027-01-01 00:00 UTC for full coverage. Collection is silent and forward-only. Migration 90 records messages, earned loyalty points and Gamble outcomes. Migration 97 adds daily counters without copying lifetime totals into the current year.

- Attendance uses two minutes per live presence payout, one visit per channel stream at first detection, and successful daily check-ins. Watch time is an estimate.
- Gifts count points sent and received on successful transfers. Wager totals include Gamble and roulette, with wins, losses, profit, points lost after refunds, and the largest single profit. Gamble-only outcome counts remain separate.
- Mini and main Boss Hunt stats include damaging attacks, credited damage including flag bonuses, biggest direct hit, bosses defeated with a contribution, and final hits. Defeats count on the day the boss reaches zero HP and resolves.
- Global pet totals include summons, duplicates, new pets acquired and levels gained. Achievement counts use dated unlocks, counting distinct achievements per scope and tiers separately.

The internal `storage.recap.yearly_recap` reader groups `recap_daily` rows by viewer and UTC year. Home community uses the most active days, then messages, then channel ID. Passive receipts, automatic rewards and global pet activity alone do not establish attendance. Multiple communities on the same date count once toward active days and streaks.

Migration 98 silently collects additional stats so the final cards can be chosen later.

| Source | What it captures |
| --- | --- |
| `recap_daily` | Wager volume, largest bet, all-ins, highest observed channel balance, transitions from positive to zero, critical hits, Boss Hunt reward points and pet XP actually applied |
| `recap_counts` | Annual counts by UTC chat hour, registered command, recognized Twitch or 7TV emote, mentioned Twitch ID, gift recipient (points), duel opponent (wins and losses), boss type and damage placement, equipped pet (minutes) and highest balance after hitting zero |
| `recap_wagers` | Uncapped winning and losing streaks across Gamble and roulette with record dates, both per channel and globally |
| `recap_streams` and `recap_categories` | Observed streams and cached category names at payout intervals when available |
| `passive_point_payouts` | Existing two-minute windows for watch hours and longest sessions. Retain these records for the recap year. |

Global watch time counts overlapping intervals once. Each channel retains its own minutes, so category minutes summed across channels can exceed global time. An absent sample breaks a session. Global daily claims and distinct UTC check-in dates are separate. Passive attendance depends on the bot having chatter access and passive points enabled. Stream categories and 7TV emotes depend on loaded catalogs and live status updates.

The recap stores interaction counts keyed by account IDs. It does not save message bodies, command arguments, or a separate per-message history. These records are internal. No public sharing is enabled.

Viewers will first see their recap at the end of 2027. The planned stat card features their home community by active days and four personal highlights drawn from communities, attendance, chat, points and generosity, gambling, Boss Hunt, pets, and achievements.

### Pets

The `pets/` package owns global pet collections, summon tickets, equipment, and passive bonuses. One pet is equipped across all channels. `!pets buy ticket` costs 50,000 loyalty points in the current channel; `!pets summon` consumes a ticket, and `!pets equip <full pet name>` changes the equipped pet. Duplicate refunds return to the channel where the pet was summoned.

The eight current Common pets each have a 12.5% summon chance. Their fixed passives cover Loyalty Gain, Gamble Luck, Boss Hunt Damage, and Boss Hunt Profit. The equipped pet earns 10 XP per two-minute live watch payout, once per viewer per interval across channels. Level 2 costs 100 XP and each later level costs 20 more than the last. Progress stays with the pet when switching equipment. Passives upgrade at levels 10, 20, 30, 40, and 50. Loyalty Gain rises from 10% to 15%, with fractional points carried forward in each channel. Gamble Luck adds 5 to 7.5 percentage points to win chance. Boss Hunt Damage and Profit rise from 10% to 20%. Use `!pets` or the profile’s Pets tab to check progress. See [`docs/pets.md`](docs/pets.md) for rates, passives, and the asset workflow.

Administrators can grant a pet to an existing chatter identity using the selected environment's database:

```bash
python -m scripts.grant_pet chatter_name --pet rat
```

Selectors are `bat`, `rat`, `fox`, `wolf`, `raven`, `cat`, `dog`, and `hen`. Grants equip the pet and preserve an existing copy's level and passive. `--passive` is a testing override. The grant script is an administrator utility; chatters acquire pets through tickets.

### Achievements

Achievements track chat, loyalty, gambling, community, channel-specific, and Boss Hunt milestones. Their service currently lives in `bot/services/channels/achievements.py`; achievements have not yet been extracted into a standalone package. Loyalty Points lives in `loyalty/`. See [`docs/achievements.md`](docs/achievements.md) and the related achievement guides.

### Redeems and Stream Activity

The redeem service supports one daily claim per user per stream, first and second winners, historical totals, milestones, self-timeouts, reusable fixed-target timeouts, and optional targeted-redeem counters. Successful rewards and other channel-point activity appear on the dashboards.

Redeems are matched by the exact configured Twitch reward title. Streamers can independently enable Daily, First, Second, and VIP redeems and edit supported titles in Settings → Stream Events.

### Viewer Queue

Viewers can join and leave a per-channel queue through chat. Moderators and broadcasters can open, close, advance, remove, or clear it. Both dashboards update the queue automatically and allow direct removal.

Viewer queue state and ordered members are stored in SQLite. Open and closed queues resume with the same members and positions after an application restart.

### Shoutouts and Raids

`!so` sends a profile-specific message and queues a native Twitch shoutout. The queue observes Twitch cooldowns, prevents duplicate targets, and retries temporary failures up to three times.

Profiles can automatically shout out selected users when they send their first message of a live stream. Twitch stream IDs are persisted so restarting the bot does not trigger the shoutout again during the same stream.

Incoming raids can trigger chat and shoutout behavior. Broadcasters can also start outgoing raids with subscriber and non-subscriber messages configured by profile.

The channel dashboard's raid browser includes Browse, Favorites, and Stream team views; category, language, tag, and relationship filters; compatibility ranking; and video/chat previews. Shared pending-raid state keeps browser actions, `/raid`, `/unraid`, and `!startraid` synchronized with the countdown banner. Browser-initiated raids follow the `!startraid` message and validation flow. Follow Raids By Default is a persisted switch in Settings → Stream Events. Favorites and excluded channels are stored locally in each browser.

Some directory sorting and suggested-streamer lookups use Twitch's unsupported public website GraphQL interface, isolated from the official Helix lookups. Existing accounts may need to reconnect Twitch for the newly requested chat-reading, following, and raid-management scopes.

### Boss Hunt

Boss Hunt is the separate RPG minigame with scheduled bosses, attacks, weapons, and loyalty point rewards. Streamers can monitor and manage encounters from the Boss Hunt sidebar page. Viewers use the existing `!raid` commands and `/raid/{channel}` guide; those names remain valid so saved commands and links continue to work. This feature is distinct from Twitch raids.

Automatic mini-boss difficulty adjusts with prior encounters. Contribution and final-hit rewards use the channel currency. The viewer guide covers attacks, equipment, consumables, crafting, repairs, and loot. See [adaptive mini-boss difficulty](docs/dynamic-mini-bosses.md) and [Boss Hunt payouts](docs/raid-progress-payouts.md).

**Mistletoe Mimic (2026)** runs December 7–31 Eastern (UTC−5). Release 18 includes the rules for a shared 500,000 HP boss, 100,000-damage milestones, finale rewards, and the global *Gift Inspector 2026* achievement for a viewer’s first recorded contribution. Live Boss Hunt channels share one health pool. The takeover pays the previous hunt, refreshes attacks, and awards milestone and finale points in each participating channel. Pet tickets and holiday weapons are global.
During the event, `!present` grants 0–500 loyalty points once per viewer per channel per day, resetting at midnight Eastern. Coal unlocks a hidden global badge. Where kamikaze is enabled, `!snowball @viewer` shares its ten-minute cooldown and protection rules. A hit freezes the target and a miss freezes the thrower. Throws start at 25% hit chance and a five-second timeout. Each `!snowball roll` adds five percentage points and one second to the next throw, up to 50% and ten seconds after five rolls. You can roll once every two minutes. The first throw earns a global participation badge.

### Clips

`!clip` or `!clips` creates a 60-second clip. Adding `short` requests a 30-second clip. Clip creation includes per-channel cooldowns, in-progress protection, live validation, and profile-specific responses.

The bot checks for the accepted clip for up to 60 seconds, backing off between lookups and retrying temporary failures. It announces success only when Twitch confirms the clip exists. An unconfirmed request produces a Clip Manager check message instead of a guessed link; the bot does not automatically create a duplicate clip.

The **Clips** tab in For You browses channel clips with last-24-hours, 7-day, 1-month, and all-time ranges (all time by default), search, sorting, playback, and downloads. Search and sort across the selected date range, then browse the results in pages of 50. Filters apply immediately.

### Moderation

Moderation support includes protected users, timeout actions, and configurable bot-detection modes:

- `learning` records observations without action.
- `shadow` records what would have happened.
- `active` applies moderation actions.

Administrators can review SeryBot observations at `/admin/bot-detection`. The bot records a ban even when it saw no chat from the account. It compares detector flags with the ban and allows ten seconds for delayed chat events. The review distinguishes missing observations, multiple candidate messages, and flags with no observed ban. A nearby message alone does not establish what triggered a ban.

### Game Integrations

Game components live inside each profile's `games/` package. The Overwatch integration provides profile and rank summaries plus manually tracked session wins and losses. Commands can be limited to streams where the broadcaster is live in an allowed category.

The League integration uses OP.GG's official MCP service to show a broadcaster's five most-played ranked champions for the current season. It collects recent ranked matches every four hours and calculates common three-item cores from a rolling 14-day window. Seasonal summaries refresh every 12 hours, and collected data persists in `.data/league.db` across restarts.

Third-party game APIs may require public player profiles and do not expose every type of live match data.

## Dashboards

### Streamer Dashboard

The root URL is the public landing page with chatter sign-in. Connected broadcasters use `/channel` for stream status, combined Twitch/YouTube chat, viewer queues, check-ins, redeems, raid discovery, and feature/customization controls. Twitch and YouTube authorization warnings appear above dashboard content with their own reauthorize actions. Linked YouTube accounts are checked on page load even while offline; temporary check failures offer Retry rather than claiming reauthorization is required. Successful YouTube reconnects clear its warning.

Channel sessions are isolated by Twitch user ID and persist for the configured session lifetime. The Overview also provides polls and predictions with live summaries and history, subject to Twitch eligibility and authorization. The Followers page adds sortable statistics and raid favorites.

Independent YouTube live discovery is opt-in and off by default. A linked broadcaster can enable it in YouTube connection settings and use **Check YouTube now**. Set `YOUTUBE_DISCOVERY_BUDGET_PATH` to one persistent SQLite file shared by workers using the same Google API project. Leave it empty for existing Twitch-bound behavior. Discovery uses quota-aware backoff and manual-check cooldowns. WebSub upload hints do not determine whether a broadcast is live. See [`docs/youtube-discovery.md`](docs/youtube-discovery.md) for the operating contract.

#### Combined chat and the OBS dock

Combined Chat and its OBS dock label messages relayed from other Twitch channels with their source channel. The Shared Chat filter section has an Enable shared chat toggle for all shared messages and individual toggles for each participating streamer’s chat, plus Clear and right-click-to-solo controls. Twitch’s session roster refreshes about every 30 seconds while the dashboard is open, including quiet channels; departed participants disappear from the list. Per-channel selections sync to an open OBS dock and existing per-streamer choices are preserved. Your own Twitch and YouTube messages are always included by the Shared Chat section; user and message-type filters still apply.

Relayed messages and notifications are display-only for the receiving channel: they do not earn loyalty points, increment chatter statistics, advance timers/Boss Hunt activity, trigger automatic shoutouts or run bot moderation there. TwitchIO skips commands on relayed messages; commands still run in their original channel. Message IDs remain scoped to the receiving channel for replies and moderation. Shared messages use source-channel badges and role highlights.

OBS chat docks include a top Twitch/YouTube/Both selector, fading connection status inside the compact message composer, and the dashboard’s searchable Twitch/7TV emote picker with inline emote previews. Sign in as the channel owner inside the OBS browser; you return automatically to the dock to send. Enter sends and Shift+Enter adds a newline. Dock URLs remain read-only without owner authentication; rotating the URL also revokes its send endpoint.

#### Guided setup

First-time streamers can launch an interactive tour from Overview. It highlights the actual dashboard controls, walks through moderator access and a command check, and saves progress per channel. Return to **Settings → Guided setup** to replay it.

#### Stream Together

Open **Stream Together** from the sidebar to host a call or view participants alongside chat. Starting a session opens Twitch’s call page, which must stay open. Guests accept their invitation on Twitch. Shared Chat enables automatic call discovery; guests can also find the host or paste a call link for multiview. Recent Stream Together partners inform raid recommendations.

### Moderator Dashboard

Broadcasters grant, change, or revoke roles from **Moderator access**. Delegates sign in to `/me`, select a channel in the right-side **Mod Bar**, and open its shared dashboard.

| Role | Access |
| --- | --- |
| Moderator | Overview, chat and viewer queue controls, personal Twitch chat replies, and notes for the streamer |
| Super moderator | Moderator access plus Ads Manager, Settings/customization, and For You notes, quotes, and clips |

Access is checked per channel and revoked users receive an Unauthorized page. Delegated dashboard access does not grant administrator access. Twitch replies use the moderator's own authorized identity. Connection prompts request reauthorization when a supported connection needs attention.

### My Account and Community Pages

`!8ball <question>` gives a random conversational answer using local JSON response categories and bounded per-channel SQLite history. See [8ball configuration](docs/eight-ball.md).

`!me` opens the chatter's global account, while `!stats` links to their profile in the current community. Updated Overview, Achievements, Pets, and Boss Hunt tabs are shared with public and per-channel profiles. Channel profiles combine Shop, Craft, and Gamble in **Activity**. The web Activity shop provides direct Craft upgrades and Sell weapons shortcuts, shows owned materials and sale proceeds, and disables unavailable recipes and sales of the final equipped copy. On narrow screens the shortcuts remain in reading order before Gamble.

The right sidebar contains the Mod Bar and Communities, with the five most recently interacted-with communities visible and the rest expandable. Shared headers connect community profiles, Command Help, Boss Hunt guides, and Patch notes.

### Settings

Settings combines feature controls and customization in General, Chat, Stream Events, Timers, Connections, Loyalty Points, Viewer Queue, and Pets and Boss Hunt. Games appears for enabled game integrations. Categories and the search finder sit on the right; expandable inputs keep related switches and messages together. Command groups include usage descriptions.

- General contains command controls, YouTube chat above Protected Users, game switches, and one OBS custom dock URL at the bottom. Add it in OBS under Docks → Custom Browser Docks. It uses the dashboard's chat appearance and saved user/platform/message-type filters; changes update an open dock automatically. Existing URLs, including their old view parameters, follow these same preferences. Regenerating the URL revokes previous URLs and open connections.
- Stream Events groups community and raid messages, Follow Raids By Default, ad announcements, and individual redeem controls. Ad announcements supports custom message text with `{time}` (minutes:seconds), a warning lead time of 5–1,800 seconds, normal message or announcement delivery, and announcement color. Existing defaults stay at 120 seconds and purple announcements; blank text resets to the channel's default. Countdown checks run every five seconds while Twitch schedules are fetched at most every 30 seconds per live channel.
- Timers provides a creation form and an expandable Configure menu per saved timer. Each entry has an enabled state; colors appear only for announcements.
- Connections stores supported social URLs, including TikTok, X, Ko-Fi, and VGen. These saved URLs do not add new social chat subcommands.
- Pets and Boss Hunt have separate control panels.

Tabs retain form drafts and mark unsaved changes. Each form saves independently, with a warning before discarding drafts in other forms. Supported blank message fields fall back to channel defaults. Old Features, Customization, and Loyalty Points URLs redirect to Settings; `/channel/settings?section=loyalty` opens a category directly.

### For You and Personal Tools

The For You sidebar workspace contains **Notes, Quotes, Clips, and Custom Commands**. Notes can be created, titled, edited, reordered, and deleted; untitled notes receive sequential names. The Overview note editor shares this storage, and delegated moderator notes are available to the streamer. Quote management uses the same channel collection as `!quote`.

The Overview's personal reminder timer uses Minutes : Seconds, survives refreshes, and supports reminders from one second to seven days. Keep the dashboard open for the completion popup; overdue timers appear when you return. These reminders do not post chat messages and are separate from automated chat timers in Settings.

#### Command typos

Chat accepts one missing, extra, substituted or transposed adjacent character per command word when only one registered command matches. For example, `!raidf buyt berserk` runs `!raid buy berserk` at the normal price. The bot never corrects items, quantities, targets or message text. Use `!raid help` if a raid command is unclear.

Correction covers raid, socials, help, stats, choice, 8ball, dailies, lucky, smart, height, stinky, lurk and queue, including their registered aliases. Within raid it covers attack, buy, help, shop, inventory, loot and leaderboard. Social link subcommands also support correction. Exact names always win. Custom commands, currency aliases, moderation, transfers, gambling and other unlisted routes require exact spelling. Only alphanumeric tokens of 2–64 characters are considered for correction.

#### Custom commands and counters

In **For You → Custom Commands**, choose **Add command**, name it, and build a response on the block canvas. Commands start disabled with a zero-second cooldown. Use **Run test** to preview a flow before enabling it. Blocks can send messages, branch on arguments or roles, pick a random reply, roll a named random number, and update a channel counter. For example, increment `deaths` and send `Deaths: {counter.deaths}`. Open **Counters** in the editor to see which commands use each saved value, edit it, or reset it between streams. See the [editor guide](docs/custom_commands.md).

Custom-command replay protection is process-local: a Twitch message ID is remembered for up to ten minutes (with a bounded 10,000-entry cache) and is shared by the chat and command routes in that process. It is not a distributed deduplication guarantee across workers or a restart; persistent command state and normal cooldown/permission checks remain authoritative.

### Patch Notes

`/patch-notes` shows the latest published release and a card archive. Articles provide version/date details and section navigation. Patch notes are linked from the homepage and shared account/community headers.

Administrators create and review drafts in **Admin → Patch notes**. Drafts are not public. Publishing makes an article public and can announce it through the configured Discord patch-note webhook. The combined pets-through-v16 draft is also available in [`docs/release_16_community_dashboard.md`](docs/release_16_community_dashboard.md).

Set `DISCORD_PATCH_NOTES_WEBHOOK_URL` in the running web app environment and restart the service. A GitHub Actions secret alone does not configure the app. Verify `PUBLIC_BASE_URL` points to the public site. Publishing saves the article first. Discord receives the title, a shortened synopsis if needed, and a link. If delivery is unconfirmed, check the channel first, then use **Send to Discord** on the existing published note. Older announcements may have no delivery record. Editing a note does not send it again.

### Administrator Dashboard

The administrator dashboard at `/admin` provides:

- Runtime, database, and OAuth status
- Broadcaster onboarding and removal
- Per-channel feature and command controls
- Owner-managed premium custom bot access entitlements
- Viewer queue and redeem activity inspection
- Real-time CPU, memory, disk, temperature, uptime, and process metrics
- Real-time application logs
- Stream-log browsing, downloads, and deletion
- Owner-managed administrator accounts

Forms use CSRF protection, and sessions are signed with `SESSION_SECRET`.

### Premium Custom Bot Identities

An owner can grant a connected channel access to a dedicated Twitch chat identity from its administrator page. Once enabled, the streamer enters the dedicated bot's Twitch username from Settings → Connections in Streamer Control. RatsBoomBot verifies the account and generates a single-use authorization link that expires after 15 minutes. The link can be opened in a private window, another browser, or another device without the broadcaster's dashboard session.

The custom account authorizes through the existing public channel OAuth callback. The account returned by Twitch must exactly match the username selected by the broadcaster before it can be connected. The bot is then used for command responses, timers, community events, redeems, raids, shoutouts, ad warnings, and announcements in that channel only. No additional environment variable or Twitch Developer Console redirect URI is required for this self-service flow.

Custom identities are database-backed and do not require per-customer environment variables or a separate bot process. If a custom account cannot send, RatsBoomBot retries with the standard bot identity and records the failure in the channel's persistent stream log. Billing is intentionally external to the entitlement toggle so subscriptions can be managed manually or connected to a payment provider later.

## Stream Logs

Per-stream logs are stored under:

```text
.data/logs/<channel>/<timestamp>_stream-<stream_id>/log.txt
```

Channel records are routed only to their matching broadcaster. The administrator runtime log is limited to application-health categories such as startup, database, services, EventSub, and shutdown. Channel activity such as viewer queue changes is written to the active channel's persistent stream log instead.

The service resumes the same Twitch stream after a bot restart. Each channel retains its ten newest sessions. Older inactive sessions are pruned automatically, while active sessions are protected from automatic and manual deletion.

## Database and Migrations

The default SQLite database is `.data/tokens.db`. It stores OAuth tokens, broadcaster connections, premium chat identity assignments, administrator accounts, settings, overrides, points, chatter profiles, counters, redeem history, dashboard activity, viewer queues, raid bosses and scheduler state, first-chat shoutouts, moderation data, and migration history.

League statistics are stored separately in `.data/league.db`. This database contains replaceable external cache data, including seasonal champion summaries, recent ranked matches, and item metadata.

Migrations run automatically during startup. The authoritative ordered registry is [`storage/migrations/__init__.py`](storage/migrations/__init__.py). It includes the original engagement schema, Boss Hunt progression, achievements, YouTube chat, viewer sessions, quotes, global pets, and raid-browser settings.

Migrations 81–85 add custom commands and counters, moderation observations, guided setup, and recent Stream Together partners. Migrations 86–90 add pet XP tracking, Loyalty Gain progression, the Gamble Luck cap, Mimic participation, and daily recap counters. Migrations 97–98 extend daily and yearly recap tracking. Migration 101 adds a per-channel custom command revision counter so deleting and recreating a command cannot reuse the previous revision. Applied migration versions and names are recorded in `schema_migrations`.

Migrations are grouped into core, loyalty, achievements, Boss Hunts, and pets while retaining one global version sequence. See the [migration contributor guide](docs/migrations.md) for numbering, registration, upgrade tests, and recovery. Use a new migration for schema changes instead of rebuilding the production database.

## Historical Redeem Imports

Two preview-first tools are included:

- `scripts/import_streamerbot_redeems.py` imports Streamer.bot user-variable JSON.
- `scripts/import_mixitup_redeems.py` imports Mix It Up tab-separated First, Second, and daily totals.

Both require a broadcaster ID and only write when `--apply` is supplied. Imports replace the corresponding totals for that broadcaster, so create a backup first.

## Local Development

Streamers and chatters use the hosted website; no desktop installation is required. Maintainers can run the Python service and dashboard locally for development and testing. See [the local-development guide](docs/development.md) for environment setup, OAuth callbacks, and test commands.

## Commands

The default prefix is `!`. Availability depends on the profile and dashboard overrides.

| Group | Commands |
| --- | --- |
| Utility | `!kamikaze [username]`, `!hi`, `!choice`, `!8ball <question>`, `!kaboom`, `!dailies [username]`, `!stinky`, `!lucky`, `!smart`, `!height`, `!pp`, `!lurk`, `!help`, `!stats [@username]`, `!me [@username]` |
| Viewer queue | `!open`, `!close`, `!join`, `!leave`, `!queue`, `!next`, `!remove`, `!clear` |
| Socials | `!socials`, `!socials discord`, `!socials youtube` |
| Settings | `!set discord <url>`, `!set youtube <url>`, `!set game <game name>`, `!set title <stream title>`, `!timers`, `!timers on`, `!timers off` |
| Shoutouts | `!so <username>` |
| Clips | `!clip`, `!clip short` |
| Raids | `!startraid <channel>` |
| Points | `!points` or the profile currency command with `leaderboard`, `give`, `gamble`, `roulette` / `spin`, `duel`, `add`, and `reset` subcommands |
| Boss Hunt | `!raid attack`, `!raid leaderboard`, `!raid shop`, `!raid buy`, `!raid inventory`, `!raid craft`, `!raid equip`, `!raid unequip`, `!raid repair`, `!raid sell`, `!raid loot`, `!raid help` |
| Pets | `!pets`, `!pets buy ticket`, `!pets summon`, `!pets equip <full pet name>` |
| Quotes | `!quote`, `!quote <number>`, `!quote add <message>`, `!quote remove <number>` |
| Overwatch | `!ow`, `!owrank`, `!owrecord`, `!owreset` |
| League of Legends | `!champs`, `!champs <champion>`, `!register <Riot ID> [region]`, `!unregister`, `!rank [chatter]`, `!ladder` |

`!dailies [username]` (alias `!rollall`) rolls all enabled achievement measurements (`stinky`, `lucky`, `smart`, and `height`) in one reply. It shares each measurement's existing limit: only the first attempt per measured user per live stream counts for achievements, whether invoked individually or together. Offline rolls still respond without achievement credit.

The Boss Hunt shop accepts mixed personal-consumable carts in one atomic purchase: `!raid buy fool berserk second wind dice 3` or `!raid buy fool, dice 2`. Each item defaults to one. Repeated items count toward the limit of 99 per item. Full per-item prices apply. Unaffordable or invalid carts make no changes. Unused personal consumables can be resold for half their current shop price (for example, `!raid sell berserk`). Potions require a full bundle of charges. Stream-wide buffs cannot be sold.

While a channel is live, connected logged-in chatters earn 15 passive points every two minutes. Twitch's connected-chatter list is used as an approximation of watch activity; configured bot identities and ignored users are excluded. The bot identity used by the channel must authorize `moderator:read:chatters` and be a moderator in that channel. Payout intervals are persisted so a bot restart cannot award the same interval twice.

Bits spent through native Cheers earn the configured channel reward directly. Sound Alerts Bits purchases use the same reward ratio when the official `soundalerts` chatbot posts its purchase confirmation; anonymous or unresolvable purchasers are skipped, and processed chat-message IDs are persisted to prevent duplicate payouts.

Roulette uses a standard single-zero wheel: 18 red, 18 black, and one green. Red and black return 2× the wager, green returns 5×, and the default cap is 1,000 units of the channel's loyalty currency. Green is intentionally a high-risk novelty bet rather than an equal-odds choice. Wagers and payouts settle atomically to prevent concurrent commands from overspending a balance.

The gamble subcommand accepts a percentage of the current balance, for example `!points gamble 20%` in a channel using the default currency command.

In the web Activity tab, **Bet all** shows the exact current stake and the risk of wagering the entire balance before placing anything. Cancel leaves the balance unchanged, and the action is guarded against duplicate submissions or silently increasing the stake when the balance changes.

Point commands use the profile's currency command and provide `leaderboard`, `reset`, `add`, `give`, `gamble`, `roulette` / `spin`, and `duel` subcommands. Permission-sensitive actions are restricted to moderators or the broadcaster where appropriate.

## Production Deployment

The production instance runs on a Raspberry Pi under systemd and HTTPS. Assets under `deploy/` include the service unit, Linux deployment with pre-deployment backup, scheduled SQLite backups with integrity checks and retention, a Windows PowerShell deployment wrapper, and Cloudflare tunnel support.

Merges and direct pushes to `master` publish the configured application version and then deploy production through a self-hosted GitHub Actions runner on the Raspberry Pi. Register the runner with the custom label `ratsboombot` and run its service as the `rats-bot` user. The runner invokes `/opt/ratsboombot/deploy/linux/deploy.sh`, which retains the existing backup, compile check, systemd restart, health check, and rollback after failed health polling. Earlier script failures can exit before rollback; consult the deployment logs if a job fails.

The runner host must allow the `rats-bot` user to run the two systemd commands used by the deployment script without an interactive password:

```text
rats-bot ALL=(root) NOPASSWD: /usr/bin/systemctl restart ratsboombot, /usr/bin/systemctl is-active --quiet ratsboombot, /usr/bin/systemctl stop ratsboombot, /usr/bin/systemctl start ratsboombot
```

Keep the production runner restricted to the `ratsboombot` label. The deployment job runs only after the GitHub release job succeeds on `master`; production pull requests do not deploy production. Eligible release-branch pull requests can deploy the separate UAT instance.

Production should configure:

```env
ENVIRONMENT=production
SESSION_HTTPS_ONLY=true
TRUST_PROXY_HEADERS=true
```

Use public HTTPS callback URLs, restrict `.env` and database permissions, retain backups, and monitor `/health` after deployment.

## UAT Deployment

The UAT instance runs independently beside production and can deploy validated commits from `uat` and `release/**` branches:

- Production: `/opt/ratsboombot`, port `4345`, `ratsboombot.service`, production Twitch accounts and databases
- UAT: `/opt/ratsboombot-uat`, port `4346`, `ratsboombot-uat.service`, test Twitch accounts and separate databases

UAT uses `https://uat.ratsboombot.com`, an independent Twitch application, and the test bot/broadcaster accounts configured in its own `.env`. Never copy the production `.env` or SQLite databases into UAT.

For UAT-only rollback testing of draft migrations 107–109, use the compatibility path so an older application can open a database carrying newer additive IDs; this must never be enabled for production or used to weaken production migration validation.

Pull requests targeting `uat` or `release/**`, and pushes to those branches, run Python compilation and pytest. When `UAT_DEPLOY_ENABLED` is `true`, eligible pushes and same-repository, non-draft PRs targeting `release/**` deploy UAT after validation. The workflow also supports manual dispatch. UAT deployments do not publish GitHub releases or restart the production service.

Complete the one-time Raspberry Pi, Twitch, Cloudflare, and GitHub setup in [`deploy/linux/UAT.md`](deploy/linux/UAT.md). Open feature and fix PRs against the active release branch (`release/19.0.0`), verify them in UAT, and merge the release branch into `master` when ready to ship.

## Testing

Run from the repository root with the [local development environment](docs/development.md) and Node 24.

```bash
python -m pytest
npm install --no-save --ignore-scripts playwright@1.62.1 pngjs@7.0.0
npx --no-install playwright install --with-deps chromium
export CHAT_TEST_BROWSER_PATH="$(node -p 'require("playwright").chromium.executablePath()')"
node --test --test-concurrency=2 tests/js/*.test.cjs
```

Check for zero skipped tests. Release PRs run the browser suite separately from Python validation and isolated UAT deployment. Verify both workflows before handoff.

New behavior should include tests for the affected service and, when relevant, authentication, authorization, CSRF, persistence, and channel isolation.

## Versioning

The application version is defined in [`config/version.py`](config/version.py). Published release history and unreleased changes live in [`CHANGELOG.md`](CHANGELOG.md), with links to GitHub releases and pull requests.

RatsBoomBot uses a practical three-part version number:

- Patch (`X.Y.Z`) — bug fixes, copy updates, and very small changes.
- Minor (`X.Y.0`) — additive, non-breaking work such as a profile or contained enhancement.
- Major (`X.0.0`) — a new system, major capability, architectural checkpoint, or release milestone.

The active release branch is `release/19.0.0`. Branch names denote planned milestones; only published GitHub releases belong in the dated changelog. The homepage’s **What’s New** panel highlights major updates; the public Patch notes archive holds curated published articles. Keep it distinct from the GitHub release/changelog history and unpublished admin drafts.

## Current Limitations

- Broadcaster onboarding is intended for invited channels and is not invitation-gated in the application.
- Connected channels without a registered profile receive a generic profile; custom behavior still uses explicit profiles and overrides.
- Some game data depends on third-party services and public player profiles.
- Production deployment requires a registered self-hosted Raspberry Pi runner.
- Not every profile-specific message and redeem has a dashboard editor.

## Development Guidelines

Follow `docs/styling_guide.md`. Keep commands thin, put shared behavior in services, keep broadcaster customization in profiles, and use migrations for persistent schema changes.

Release work is prioritized over new features. If a merge is blocked, the release manager freezes feature expansion and coordinates a focused backend/frontend/independent-QA swarm with disjoint ownership to clear the blocker. Required checks and UAT evidence remain unchanged: deploy candidates serially, verify each candidate and integrated release revision independently, and do not run competing UAT deployments. Resume feature work only after the release gate is clear. See [`docs/development.md`](docs/development.md#release-ownership) for the full release workflow.

## Licensing Status

RatsBoomBot is a privately operated project and is not currently offered under an open-source license. No general source-code license is granted by this repository. All rights in copyrightable original contributions are reserved by their respective copyright holders, except where permission has already been granted or applicable law provides otherwise.

This notice does not revoke existing permissions, override GitHub's terms (including viewing and forking rights for public repositories), or replace the licenses of third-party dependencies and assets. Permission to use the hosted service is separate from permission to reuse its source code. Contact the maintainers about source-code licensing; any future project-wide license must account for contributor and third-party rights.

This is a statement of the current licensing status, not a new open-source license or a transfer of contributors' copyright. See [GitHub's licensing guidance](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository) and [the no-license explanation](https://choosealicense.com/no-permission/).

## Unattended performance history

Each bot process records one JSON sample every 60 seconds in `performance.jsonl` beside its configured database. The dashboard does not need to be open. The file and three rotated backups (`.1` through `.3`) use approximately 8 MiB maximum per deployment and survive restarts. Production and UAT databases should live in separate directories.

Samples contain a Unix timestamp, PID, application version, process resident memory, host memory, swap usage, CPU usage/temperature, load, active stream-log session count, async task count, and Raspberry Pi throttling flags. Unsupported measurements are `null`; the initial CPU sample is also `null`. Stream-session count reflects the bot's tracked sessions, not an independent Twitch poll. Throttling flags include historical flags since boot. No chat content or tokens are recorded.

To inspect history, run `tail -n 10 /path/to/database-directory/performance.jsonl`. Copy the current file and rotated backups when investigating an incident. Samples flush after each write; a stalled process may leave a gap, and this logger cannot diagnose an outage before it was deployed. File/firmware reads run off the chat event loop, with a two-second firmware command timeout.

Connection recovery and monitoring: [operations guide](docs/connection-recovery.md).
