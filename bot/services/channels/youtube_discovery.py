"""Offline planning primitive. No runtime registration, credentials, or network I/O."""

import random
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


PACIFIC = ZoneInfo("America/Los_Angeles")
COST = {"liveBroadcasts.list": 1, "videos.list": 1, "channels.list": 1, "upcoming": 1, "broadcast.retry": 1,
        "streamList": 5, "messages.list": 5, "messages.insert": 20}
DISCOVERY = {"channels.list", "liveBroadcasts.list", "upcoming", "videos.list", "broadcast.retry"}
DAILY = 10_000
CHAT_RESERVE = 4_000
MANUAL_COOLDOWN = 300


@dataclass(frozen=True)
class Permit:
    owner: str
    generation: int
    operation: str
    attempt: int
    legacy: bool
    params: tuple[tuple[str, str], ...] = ()


class DiscoveryBudget:
    """One dedicated local ledger per API project. Use from a worker thread."""

    def __init__(self, path: Path, *, jitter=random.uniform):
        self.path = path
        self.jitter = jitter
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS usage (
                day TEXT PRIMARY KEY, units INTEGER NOT NULL, discovery INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS subscriptions (
                owner TEXT PRIMARY KEY, enabled INTEGER NOT NULL, generation INTEGER NOT NULL,
                due INTEGER DEFAULT 0, manual INTEGER DEFAULT 0, scheduled INTEGER, upcoming INTEGER DEFAULT 0,
                misses INTEGER DEFAULT 0, attempt INTEGER DEFAULT 0, pending INTEGER DEFAULT 0)""")

    @contextmanager
    def _transaction(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()  # An exception rolls back an uncommitted reservation.

    def set_enabled(self, owner: str, enabled: bool):
        """Use only for explicit opt-in or revocation. Repeated settings saves are idempotent."""
        with self._transaction() as db:
            db.execute("""INSERT INTO subscriptions(owner, enabled, generation) VALUES (?, ?, 1)
                ON CONFLICT(owner) DO UPDATE SET enabled=excluded.enabled, generation=generation+1,
                due=0, scheduled=NULL, misses=0, pending=0 WHERE enabled != excluded.enabled""",
                       (owner, int(enabled)))

    def enabled(self, owner: str) -> bool:
        with self._transaction() as db:
            return bool(db.execute("SELECT 1 FROM subscriptions WHERE owner=? AND enabled", (owner,)).fetchone())

    def enabled_owners(self) -> set[str]:
        with self._transaction() as db:
            return {row[0] for row in db.execute("SELECT owner FROM subscriptions WHERE enabled")}

    def quota_exceeded(self, now: int):
        """A provider daily quota error overrides local estimates until Pacific midnight."""
        with self._transaction() as db:
            db.execute("""INSERT INTO usage VALUES (?, ?, 0)
                ON CONFLICT(day) DO UPDATE SET units=excluded.units""", (self._day(now), DAILY))

    def exhausted(self, now: int, operation="liveBroadcasts.list") -> bool:
        total, discovery = self.usage(now)
        cost = COST[operation]
        return total + cost > DAILY or (operation in DISCOVERY and discovery + cost > DAILY - CHAT_RESERVE)

    def due(self, owner: str, now: int) -> int:
        if self.exhausted(now):
            tomorrow = datetime.fromtimestamp(now, PACIFIC) + timedelta(days=1)
            return int(tomorrow.replace(hour=0, minute=1, second=0, microsecond=0).timestamp())
        with self._transaction() as db:
            row = db.execute("SELECT due,pending FROM subscriptions WHERE owner=?", (owner,)).fetchone()
            return max(now, *row) if row else now

    def schedule(self, owner: str, start: int | None, *, partial_since: int | None = None):
        with self._transaction() as db:
            if partial_since is not None:
                previous = db.execute("SELECT scheduled FROM subscriptions WHERE owner=?", (owner,)).fetchone()
                if previous and previous[0] is not None and previous[0] > partial_since:
                    start = min(previous[0], start) if start is not None else previous[0]
            db.execute("""UPDATE subscriptions SET scheduled=?, due=min(due, coalesce(?, due))
                WHERE owner=? AND enabled AND pending=0 AND scheduled IS NOT ?""",
                       (start, start - 300 if start is not None else None, owner, start))

    @staticmethod
    def _day(now: int) -> str:
        return datetime.fromtimestamp(now, PACIFIC).date().isoformat()

    def usage(self, now: int) -> tuple[int, int]:
        with self._transaction() as db:
            row = db.execute("SELECT units, discovery FROM usage WHERE day=?", (self._day(now),)).fetchone()
            return tuple(row) if row else (0, 0)

    def reserve(self, owner: str, operation: str, now: int, *, manual=False, videos=(), legacy=False) -> Permit | None:
        """Charge before issuing a single request. Never reclaim an uncertain delivery."""
        cost = COST[operation]
        discover = operation == "liveBroadcasts.list"
        params = ()
        if discover or operation == "upcoming":
            status = "active" if discover else "upcoming"
            params = (("part", "id,snippet"), ("broadcastStatus", status), ("broadcastType", "all"))
        elif operation == "videos.list":
            ids = tuple(dict.fromkeys(videos))
            if not 1 <= len(ids) <= 50 or any(not v or "," in v for v in ids):
                raise ValueError("Supply 1–50 known video IDs.")
            params = (("part", "snippet,liveStreamingDetails"), ("id", ",".join(ids)))
        if manual and not discover:
            raise ValueError("Manual checks are for active broadcasts only.")

        with self._transaction() as db:
            if legacy:
                db.execute("INSERT OR IGNORE INTO subscriptions(owner,enabled,generation) VALUES (?,0,1)", (owner,))
            row = db.execute("SELECT * FROM subscriptions WHERE owner=?", (owner,)).fetchone()
            if not row or (not row["enabled"] and not legacy):
                return None
            if operation == "upcoming" and row["upcoming"] > now:
                return None
            if discover:
                eligible = row["manual"] if manual else (0 if legacy else row["due"])
                if row["pending"] > now or eligible > now:
                    return None
            day = self._day(now)
            db.execute("INSERT OR IGNORE INTO usage VALUES (?, 0, 0)", (day,))
            discovery_cost = cost if operation in DISCOVERY else 0
            charged = db.execute("""UPDATE usage SET units=units+?, discovery=discovery+?
                WHERE day=? AND units+?<=? AND discovery+?<=?""",
                                 (cost, discovery_cost, day, cost, DAILY, discovery_cost, DAILY - CHAT_RESERVE))
            if not charged.rowcount:
                return None

            if operation == "upcoming":
                db.execute("UPDATE subscriptions SET upcoming=? WHERE owner=?", (now + 3600, owner))
            attempt = row["attempt"]
            if discover:
                attempt += 1
                db.execute("""UPDATE subscriptions SET attempt=?, pending=?, manual=? WHERE owner=?""",
                           (attempt, now + 60, now + MANUAL_COOLDOWN if manual else row["manual"], owner))
            return Permit(owner, row["generation"], operation, attempt, legacy, params)

    def current(self, permit: Permit) -> bool:
        with self._transaction() as db:
            return bool(db.execute("""SELECT 1 FROM subscriptions WHERE owner=? AND (enabled OR ?) AND generation=?
                AND (? != 'liveBroadcasts.list' OR (attempt=? AND pending>0))""",
                                   (permit.owner, permit.legacy, permit.generation, permit.operation, permit.attempt)).fetchone())

    def finish(self, permit: Permit, now: int, *, live: bool, failed=False) -> int | None:
        """Return next eligible discovery timestamp, ignoring stale responses."""
        if permit.operation != "liveBroadcasts.list":
            raise ValueError("Only discovery requests update the schedule.")
        with self._transaction() as db:
            row = db.execute("""SELECT * FROM subscriptions WHERE owner=? AND (enabled OR ?) AND generation=?
                AND attempt=? AND pending>0""", (permit.owner, permit.legacy, permit.generation, permit.attempt)).fetchone()
            if not row:
                return None
            misses = 0 if live else min(5, row["misses"] + 1)
            start = row["scheduled"]
            population = db.execute("SELECT count(*) FROM subscriptions WHERE enabled").fetchone()[0]
            # Pace background checks for a 25-hour day, leaving room for manual checks and schedules.
            idle = max(min(3600, 300 * 2 ** max(0, misses - 1)), population * 20)
            if not failed and not live and start is not None and start - 300 <= now < start + 1800:
                delay = 120
            else:
                delay = idle
            due = now + int(delay * self.jitter(1.0, 1.2))
            if not failed and not live and start is not None and now < start - 300:
                due = min(due, start - 300)
            db.execute("UPDATE subscriptions SET pending=0, due=?, misses=? WHERE owner=?",
                       (due, misses, permit.owner))
            return due
