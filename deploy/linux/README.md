# RatsBoomBot Linux Deployment

This directory contains deployment files for running RatsBoomBot as a Linux service.

## Files

- `ratsboombot.service` — systemd service definition
- `backup.sh` — SQLite backup script

## Planned install path


```text
/opt/ratsboombot
```
### Production rollback after a failed health check

The deploy script saves up to 2,000 journal entries from the failed startup in
`/opt/ratsboombot/.data/deploy-failure-<timestamp>.log`. The deployment account
needs read access to the service journal and the service-specific start and stop
permissions listed in the root README.

Before switching code, deployment compares the live SQLite migration history with
the previous checkout's registered migrations and its pre-deploy history. If it
cannot verify compatibility, it keeps the current code and database and exits
with an error. For a compatible rollback it stops the service and checks again
before switching commits. Database backup restoration is a separate operator
decision because it can discard activity recorded since the backup.
