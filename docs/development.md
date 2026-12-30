# Local Development

RatsBoomBot is a hosted web service, not a desktop application. These instructions are for maintainers running the bot and dashboard locally to develop and test changes. Streamers and chatters use the hosted website and do not install Python or this repository.

Use separate development Twitch accounts, an independent Twitch application, and a local database. Do not connect a local instance to production data or run a second bot instance against the same live accounts.

Use Python 3.13 to match CI and deployment. Install Node.js to run the frontend tests.

## 1. Clone and create a virtual environment

```bash
git clone https://github.com/Akaing1/RatsBoomBot.git
cd RatsBoomBot
python3 -m venv .venv
source .venv/bin/activate
```

Windows PowerShell activation:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

## 2. Install dependencies

```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```

## 3. Configure the environment

Copy `.env.example` to `.env` and configure the Twitch application, account IDs, callbacks, session secret, and scopes.

```env
CLIENT_ID=
CLIENT_SECRET=
BOT_ID=
OWNER_ID=

DATABASE_PATH=.data/tokens.db
LEAGUE_DATABASE_PATH=.data/league.db
STREAM_LOGS_PATH=.data/logs

ADMIN_HOST=127.0.0.1
ADMIN_PORT=4345
ADMIN_BASE_URL=http://127.0.0.1:4345
PUBLIC_BASE_URL=http://127.0.0.1:4345
DASHBOARD_BASE_URL=http://127.0.0.1:4345

SESSION_SECRET=
SESSION_COOKIE_DOMAIN=
ENVIRONMENT=local
SESSION_HTTPS_ONLY=false
TRUST_PROXY_HEADERS=false

BOT_REDIRECT_URI=http://127.0.0.1:4345/admin/oauth/bot
CHANNEL_REDIRECT_URI=http://127.0.0.1:4345/admin/oauth/channel
PUBLIC_CHANNEL_REDIRECT_URI=http://127.0.0.1:4345/oauth/channel/connect

YOUTUBE_CLIENT_ID=
YOUTUBE_CLIENT_SECRET=
YOUTUBE_REDIRECT_URI=http://127.0.0.1:4345/oauth/youtube/connect
YOUTUBE_CHAT_DISCOVERY_SECONDS=30
```

Keep `SESSION_SECRET` stable across deployments or existing browser sessions will become invalid. Administrator sessions default to eight hours; broadcaster sessions default to 30 days. In production, set `SESSION_COOKIE_DOMAIN=.ratsboombot.com` so an authenticated session is available to both the public site and dashboard subdomain.

Register each callback exactly in the Twitch developer application. Changing scopes requires the affected account to reconnect.

To enable combined Twitch and YouTube chat, enable the YouTube Data API v3 in a Google Cloud project and create an OAuth 2.0 Web application. Add `YOUTUBE_REDIRECT_URI` as an exact authorized redirect URI, then set its client ID and secret in `.env`. The integration requests `youtube.force-ssl` to read and send live-chat messages. It uses streaming with polling fallback, token renewal, and reconnect handling. Dashboard messages can target Twitch, YouTube, or both; YouTube must have an active live chat. If the OAuth consent screen is still in Testing, add each broadcaster as a test user.

Connected broadcasters receive three private OBS Browser Source URLs under **Customization → Socials → YouTube chat**: chat without commands, commands only, and both. Regenerating these URLs invalidates the previous set.

## 4. Run

```bash
python main.py
```

```text
Public landing page: http://127.0.0.1:4345/
Streamer dashboard:  http://127.0.0.1:4345/channel
Admin dashboard:    http://127.0.0.1:4345/admin
Health endpoint:    http://127.0.0.1:4345/health
```

Create the first owner account with the administration script before opening the admin dashboard. Administrator passwords must contain at least 12 characters.

## Tests and feature branches

Run from the repository root with the virtual environment active:

```bash
python -m pytest
CHAT_TEST_BROWSER_PATH=/usr/bin/chromium node --test --test-concurrency=2 tests/js/*.test.cjs
```

Install Playwright for Node and set `CHAT_TEST_BROWSER_PATH` to your Chromium executable. Use the local dummy environment above. Check the Node summary for zero skips, as browser tests skip when the executable or Playwright is missing.

Browser CI uses Node 24, Playwright 1.62.1, pngjs 7.0.0, and a separately installed Chromium executable. Browser checks run independently from the Python/UAT deployment checks.

## Release ownership

The release manager owns version allocation, README accuracy, release notes, and CI/UAT and promotion checks. Domain owners verify shipped examples and defaults before handoff. Routine release work uses `gpt-5.6-luna` with low reasoning. Developers and core QA default to `gpt-6.3-astra` with low reasoning (Light equivalent); escalate to medium or high only for confirmed difficult concurrency, security, or data-integrity work, or a concrete unresolved blocker. The coordinator and QA independently verify release gates, regression coverage, and UAT. For each small batch, record the starting and ending allowance, merges, tests, and blockers. No production merge or deployment occurs without explicit direction.

Open changes against the active release branch (currently `release/19.0.0`) and verify the feature in UAT before the release is merged into `master`. See the [README deployment sections](../README.md#production-deployment) and [UAT setup guide](../deploy/linux/UAT.md).

The release manager may merge a QA-approved PR targeting the active release branch only after every required check passes and the lower-environment/UAT deployment is independently verified: confirm the deployed revision matches the candidate SHA, inspect bounded startup/application logs for new errors, check health/readiness, and run the relevant end-to-end smoke checks. Failed or incomplete verification blocks the merge; report and route the issue to the assigned developer for fix, retest, redeploy, and re-verification. After merging, repeat these checks against the integrated release revision; halt subsequent merges if regressions or verification gaps appear and report them. Close only redundant or superseded PRs after confirming their work is preserved. Explicit owner approval is required to merge into `master`, publish a release, or deploy to production.

### Usage reserve policy

Reserve the final 10% of the weekly allowance exclusively for verified serious incidents: a production outage, critical security issue, or data-loss risk. Notify Rat before using that reserve and again when responding; production approval remains required. Routine development, CI, release, and documentation work should stop at approximately 13–15% remaining (or earlier when batch risk warrants it), with short checkpoints for quota reviews. Do not purchase credits or manually reset the allowance.

Release-first policy: when a merge is blocked, freeze new feature work and have the release manager coordinate a focused swarm to clear the blocker. Backend, frontend, and independent QA owners must have disjoint file ownership; do not create competing UAT deployments. Resolve and verify the queue in dependency order, serializing UAT deployment and post-merge checks so each candidate and integrated release revision has its own evidence. Resume feature work only after the release gate is clear.

Before any frontend task, inspect the active-release UI and relevant latest merged PRs by minamichimaa (including #329, #361, #482, and #493), and check that contributor's open PRs for overlap. Base decisions on actual diffs and screenshots, not guessed aesthetics; reuse existing tokens and components, responsive breakpoints, spacing, interactions, accessibility patterns, and code conventions. Do not overwrite or redesign active work or copy known bugs. Frontend QA verifies desktop/mobile consistency.

Owner QA also evaluates changed user-facing flows as a new chatter: commands and help must be discoverable, typo recovery understandable, invalid or insufficient-resource feedback actionable, and controls safe and clear on both mobile and desktop while following Minami's patterns. Start with simulated viewers; use an authorized dedicated UAT viewer only when available, never real accounts or wagers. Flag blockers and fix them within the existing release scope. QA remains independent and all release, UAT, and post-merge gates still apply.

Across the product, keep footnotes short and use plain language. Omit irrelevant dates. Show the date alone by default. Include the time only when precise timing helps the user. Store timestamps in UTC and label reporting periods and their time zone clearly. Format relevant timestamps in the viewer’s locale and time zone, including daylight saving changes. Use friendly labels such as “Today”, “Yesterday” or “Dec 28”. Avoid raw UTC offsets. Frontend reviewers and QA check these conventions on desktop and mobile, including local midnight, time zone changes and daylight saving transitions.
