from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from bot.services.channels.youtube_discovery import CHAT_RESERVE, DAILY, PACIFIC, DiscoveryBudget


NOW = int(datetime(2026, 3, 8, 0, 0, tzinfo=PACIFIC).timestamp())
CHECK = "liveBroadcasts.list"


@pytest.fixture
def budget(tmp_path):
    return DiscoveryBudget(tmp_path / "quota.sqlite", jitter=lambda lo, hi: lo)


def test_opt_in_late_start_manual_and_revocation(budget):
    assert not budget.reserve("owner", CHECK, NOW)
    budget.set_enabled("owner", True)
    budget.schedule("owner", NOW + 600)
    times = []
    now = NOW
    while now < NOW + 2400:
        permit = budget.reserve("owner", CHECK, now)
        assert dict(permit.params) == {"part": "id,snippet", "broadcastStatus": "active", "broadcastType": "all"}
        times.append(now - NOW)
        now = budget.finish(permit, now, live=False)
    assert times[:4] == [0, 300, 420, 540]
    assert 2400 <= now - NOW < 2520
    permit = budget.reserve("owner", CHECK, now)
    assert budget.finish(permit, now, live=False) == now + 3600
    late = budget.reserve("owner", CHECK, now + 1, manual=True)
    assert budget.finish(late, now + 1, live=True)
    assert not budget.reserve("owner", CHECK, now + 2, manual=True)
    stream = budget.reserve("owner", "streamList", now + 2)
    assert budget.current(stream)
    budget.set_enabled("owner", False)
    assert not budget.current(stream)
    assert not budget.reserve("owner", "messages.insert", now + 3)
    budget.set_enabled("owner", True)
    assert not budget.current(stream)


def test_restart_and_stale_results(budget):
    budget.set_enabled("a", True)
    first = budget.reserve("a", CHECK, NOW, manual=True)
    reopened = DiscoveryBudget(budget.path)
    assert not reopened.reserve("a", CHECK, NOW + 1)
    assert not reopened.reserve("a", CHECK, NOW + 61, manual=True)
    second = reopened.reserve("a", CHECK, NOW + 61)
    assert reopened.finish(first, NOW + 62, live=True) is None
    reopened.set_enabled("a", False)
    assert reopened.finish(second, NOW + 63, live=True) is None
    assert reopened.usage(NOW) == (2, 2)


def test_many_idle_and_active(budget):
    for owner in range(100):
        budget.set_enabled(str(owner), True)
    for owner in range(100):
        key = str(owner)
        check = budget.reserve(key, CHECK, NOW)
        due = budget.finish(check, NOW, live=owner < 10)
        if owner < 10:
            for hour in range(8):
                for op in ("streamList", "messages.list", "messages.insert"):
                    assert budget.reserve(key, op, NOW + hour * 3600)
        else:
            while due < NOW + 8 * 3600:
                check = budget.reserve(key, CHECK, due)
                due = budget.finish(check, due, live=False)
    total, discovery = budget.usage(NOW)
    assert total == discovery + 2400
    # Four 2,000-second gaps, then 3,600 seconds. Each idle owner checks
    # at 0, 2000, 4000, 6000, 8000, 11600, 15200, 18800, 22400 and 26000.
    assert discovery == 90 * 10 + 10


def test_batched_video_ids_and_concurrent_budget_boundary(budget):
    budget.set_enabled("a", True)
    ids = [f"v{i}" for i in range(50)]
    batch = budget.reserve("a", "videos.list", NOW, videos=ids + ids)
    assert dict(batch.params)["id"] == ",".join(ids)
    assert budget.usage(NOW) == (1, 1)
    with pytest.raises(ValueError):
        budget.reserve("a", "videos.list", NOW, videos=ids + ["extra"])
    with pytest.raises(KeyError):
        budget.reserve("a", "search.list", NOW)

    # Seed near the daily cap to exercise concurrent writers without thousands of commits.
    with budget._transaction() as db:
        db.execute("UPDATE usage SET units=?, discovery=?", (DAILY - 21, DAILY - CHAT_RESERVE - 1))
    with ThreadPoolExecutor(max_workers=8) as workers:
        checks = list(workers.map(lambda _: budget.reserve("a", "videos.list", NOW, videos=ids), range(16)))
        assert sum(map(bool, checks)) == 1
        assert not budget.reserve("a", "channels.list", NOW, legacy=True)
        sends = list(workers.map(lambda _: budget.reserve("a", "messages.insert", NOW), range(16)))
        assert sum(map(bool, sends)) == 1
    assert budget.usage(NOW) == (DAILY, DAILY - CHAT_RESERVE)
    assert not budget.reserve("a", CHECK, NOW)
    assert not budget.reserve("a", "messages.list", NOW + 23 * 3600 - 1)
    assert budget.reserve("a", CHECK, NOW + 23 * 3600)
    assert budget.usage(NOW + 23 * 3600) == (1, 1)


def test_simultaneous_manual_and_auto_only_one_request(budget):
    budget.set_enabled("a", True)
    with ThreadPoolExecutor(max_workers=8) as workers:
        permits = list(workers.map(lambda n: budget.reserve("a", CHECK, NOW, manual=bool(n % 2)), range(20)))
    assert sum(map(bool, permits)) == 1
    assert budget.usage(NOW) == (1, 1)


def test_legacy_charges_without_consent_and_obeys_project_pause(budget):
    key = "123:UCa"
    assert not budget.enabled(key)
    permit = budget.reserve(key, CHECK, NOW, legacy=True)
    assert budget.current(permit)
    assert budget.finish(permit, NOW, live=False) > NOW
    assert budget.reserve(key, CHECK, NOW + 30, legacy=True)
    assert budget.reserve(key, "channels.list", NOW + 30, legacy=True)
    assert budget.reserve(key, "broadcast.retry", NOW + 30, legacy=True)
    assert budget.usage(NOW) == (4, 4)
    assert not budget.enabled(key)
    budget.set_enabled(key, True)
    assert budget.enabled(key)
    assert budget.enabled_owners() == {key}
    assert not budget.enabled("123:UCb")
    assert budget.due(key, NOW + 31) == NOW + 31
    future = budget.reserve(key, "upcoming", NOW + 31)
    assert dict(future.params)["broadcastStatus"] == "upcoming"
    assert not budget.reserve(key, "upcoming", NOW + 32)
    budget.quota_exceeded(NOW + 32)
    assert budget.exhausted(NOW, "channels.list")
    assert not budget.reserve("123:UCb", "streamList", NOW + 33, legacy=True)
    assert budget.due(key, NOW) == NOW + 23 * 3600 + 60
    assert not budget.exhausted(NOW + 23 * 3600)
