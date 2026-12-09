# RatsBoomBot UAT Environment

UAT runs beside production on the Raspberry Pi without sharing code, processes, ports, credentials, databases, logs, cookies, or Twitch accounts.

| Setting | Production | UAT |
| --- | --- | --- |
| Git source | `master` | Validated `release/**` PR commit or `uat` |
| Checkout | `/opt/ratsboombot` | `/opt/ratsboombot-uat` |
| Service | `ratsboombot.service` | `ratsboombot-uat.service` |
| Dashboard port | `4345` | `4346` |
| Twitch adapter port | `4343` | `4344` |
| Public URL | `https://ratsboombot.com` | `https://uat.ratsboombot.com` |
| Bot account | RatsBoomBot | explosiveratv3 |
| Broadcaster | Production channels | Designated UAT channel |
| SQLite data | Production checkout | UAT checkout |

## 1. Create the UAT Twitch application

Create a separate Twitch Developer application for UAT. Register these exact OAuth callbacks:

```text
https://uat.ratsboombot.com/admin/oauth/bot
https://uat.ratsboombot.com/admin/oauth/channel
https://uat.ratsboombot.com/oauth/channel/connect
```

Use the application's client ID and secret only in `/opt/ratsboombot-uat/.env`. The bot account is `explosiveratv3`; authorize only the designated UAT broadcaster.

For YouTube chat testing, enable the YouTube Data API v3 in a Google Cloud project and create an OAuth 2.0 Web application with this authorized redirect URI:

```text
https://uat.ratsboombot.com/oauth/youtube/connect
```

Set `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, and `YOUTUBE_REDIRECT_URI` in the UAT `.env`. Add the UAT Google account as an OAuth consent-screen test user while the application remains in Testing.

## 2. Create the isolated Pi checkout

```bash
sudo install -d -o rats-bot -g rats-bot /opt/ratsboombot-uat
sudo -u rats-bot git clone --branch uat https://github.com/Akaing1/RatsBoomBot.git /opt/ratsboombot-uat
sudo -u rats-bot python3 -m venv /opt/ratsboombot-uat/.venv
sudo -u rats-bot /opt/ratsboombot-uat/.venv/bin/python -m pip install -r /opt/ratsboombot-uat/requirements.txt
sudo -u rats-bot cp /opt/ratsboombot-uat/.env.uat.example /opt/ratsboombot-uat/.env
sudo chmod 600 /opt/ratsboombot-uat/.env
```

Edit `/opt/ratsboombot-uat/.env` and supply the UAT Twitch credentials, numeric account IDs, and a new UAT-only session secret. Do not copy the production database or session secret. Keeping `SESSION_COOKIE_DOMAIN` empty makes UAT browser cookies host-only.

## 3. Add the Cloudflare hostname

Add this rule before the catch-all entry in `/etc/cloudflared/config.yml`:

```yaml
ingress:
  - hostname: uat.ratsboombot.com
    service: http://127.0.0.1:4346
```

Route the hostname to the existing tunnel and restart Cloudflare:

```bash
cloudflared tunnel route dns <tunnel-name-or-id> uat.ratsboombot.com
sudo systemctl restart cloudflared
```

Confirm that `https://uat.ratsboombot.com/health` reaches the UAT instance only after its service is started.

## 4. Install the UAT service

```bash
sudo cp /opt/ratsboombot-uat/deploy/linux/ratsboombot-uat.service /etc/systemd/system/ratsboombot-uat.service
sudo systemctl daemon-reload
sudo systemctl enable --now ratsboombot-uat
```

Allow the existing runner user to operate only the UAT service in addition to production:

```text
rats-bot ALL=(root) NOPASSWD: /usr/bin/systemctl restart ratsboombot-uat, /usr/bin/systemctl is-active --quiet ratsboombot-uat
```

Use `visudo` to add the rule.

## 5. Initialize UAT

Create the UAT owner account against its empty database:

```bash
cd /opt/ratsboombot-uat
sudo -u rats-bot .venv/bin/python -m scripts.create_owner
```

Then open `https://uat.ratsboombot.com/admin`:

1. Authorize `explosiveratv3` through the bot OAuth link.
2. Authorize the designated UAT broadcaster.
3. Confirm the health response reports `"environment": "uat"`.
4. Confirm production still reports `"environment": "production"`.

## 6. Enable automated UAT deployment

Create the GitHub repository variable:

```text
UAT_DEPLOY_ENABLED=true
```

The workflow is guarded by this variable. When enabled, pushes to `uat` and `release/**` deploy to UAT after validation. A ready, same-repository pull request targeting `release/**` also deploys its exact validated head commit.

## Development flow

1. Create `release/x.y.z` from the current `uat` branch.
2. Create feature branches from that release branch.
3. Open each feature PR back into `release/x.y.z`.
4. After validation passes, the exact PR commit deploys to `https://uat.ratsboombot.com`.
5. Test with `explosiveratv3` in the designated UAT channel, then merge the feature PR.
6. The resulting push deploys the integrated release branch to UAT again.
7. When the release is verified, open a PR from `release/x.y.z` into `master` with the final version bump.

UAT is shared, so deployments are serialized and the most recently completed release PR or release-branch push is the version available for testing. Draft PRs and PRs from forks never deploy to the self-hosted runner. UAT does not publish GitHub releases and cannot restart `ratsboombot.service`.


## Interrupted checkout recovery

Actions checks out deployment scripts from the validated SHA in its own workspace before invoking the UAT deployment. This lets a deployment-script fix run even when the live UAT checkout is stuck on an earlier commit.

The deploy script takes an exclusive `.git/uat-deployment.lock` for the whole deployment, including rollback. Before touching Git, it checks `HEAD.lock` and `index.lock`. It only removes regular lock files at least two minutes old when Linux process inspection finds no running Git processes. Recent locks, active Git processes, changing locks, or inspection errors prevent lock removal; deployment waits up to 180 seconds for recovery before stopping with a diagnostic; do not delete locks while another Git operation is running.

Tracked changes left by an interrupted checkout are preserved in a named `uat-pre-deploy-TIMESTAMP` Git stash before checkout. Inspect them with `git stash list` and `git stash show -p 'stash@{0}'` from `/opt/ratsboombot-uat`. They are not automatically reapplied to a validated deployment. Untracked files are left in place; a conflicting untracked file still causes Git to stop safely. Environment files, the virtual environment, and application data remain in the UAT checkout.

Checkout also gives Git up to ten seconds to acquire a ref lock and retries a lock-conflicted checkout up to three times. Each retry repeats the safe-lock wait and preserves any tracked changes produced by the previous attempt. Other checkout failures stop immediately. The same checkout path is used during rollback. This handles locks that appear after the initial deployment checks, rather than only pre-existing stale locks.
