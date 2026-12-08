"""离线任务与 Redis 降级：热度、I2I、画像，以及 Redis 挂掉时只读 MySQL。"""

from __future__ import annotations

from datetime import datetime

import pytest

from app import jobs
from app.config import Settings
from app.memory_store import MemoryStore
from app.models import RecommendRequest
from app.service import RecommendService
from app.store import DramaDoc

from .conftest import FakeCache


def _doc(drama_id, **kw):
    base = {"title": f"剧{drama_id}", "status": "ONLINE", "total_episodes": 10}
    base.update(kw)
    return DramaDoc(drama_id=drama_id, published_at=datetime(2026, 11, 1), **base)


def _started(event_id, user, drama):
    return {"event_id": event_id, "event_type": "play_start", "user_id": user, "drama_id": drama, "props": {}}


def test_heat_scores_weight_complete_and_unlock():
    from app.store import DramaAggregate

    aggs = {
        1: DramaAggregate(impressions=100, clicks=5, play_starts=20, completes=10, unlocks=2),
        2: DramaAggregate(impressions=100, clicks=5, play_starts=20, completes=0, unlocks=0),
    }
    heat = jobs.heat_scores(aggs)
    assert heat[1] > heat[2]  # 同样开播次数，完成 / 解锁多的更热


def _play_at(event_id, drama, when):
    return {**_started(event_id, None, drama), "ts": when.isoformat()}


def test_heat_decays_per_event_age():
    """100 次 6 天前的开播 vs 90 次今天的开播：衰减按每条事件的年龄算，新的应该更热。"""
    from datetime import timedelta

    store, cache = MemoryStore(), FakeCache()
    store.upsert_catalog(_doc(1))
    store.upsert_catalog(_doc(2))
    now = jobs._now()
    store.add_events([_play_at(f"old-{i}", 1, now - timedelta(days=6)) for i in range(100)])
    store.add_events([_play_at(f"new-{i}", 2, now - timedelta(minutes=5)) for i in range(90)])

    jobs.run_once(store, cache, Settings(env="test", heat_half_life_days=3.0))
    assert store.heat[2] > store.heat[1]

    # 半衰期调得很长时，衰减几乎不起作用，次数多的重新排到前面：说明这个配置真的影响排名
    jobs.run_once(store, cache, Settings(env="test", heat_half_life_days=365.0))
    assert store.heat[1] > store.heat[2]


def test_online_bump_uses_same_weights_as_offline_heat():
    from app.cache import RecCache
    from app.heat import HEAT_EVENT_WEIGHTS

    class Pipe:
        def __init__(self):
            self.calls = []

        def zincrby(self, key, gain, member):
            self.calls.append((member, gain))

        def execute(self):
            return True

    pipe = Pipe()

    class Client:
        def pipeline(self):
            return pipe

    rows = [{"event_type": etype, "drama_id": 7} for etype in HEAT_EVENT_WEIGHTS]
    RecCache(Client()).bump_events(rows)
    assert pipe.calls == [("7", pytest.approx(sum(HEAT_EVENT_WEIGHTS.values())))]


def test_run_once_clears_stale_i2i_and_heat():
    store, cache = MemoryStore(), FakeCache()
    store.upsert_catalog(_doc(1))
    store.save_heat({1: 5.0, 99: 7.0})
    store.save_i2i({1: [(2, 0.9, 4)]})
    cache.set_i2i({1: [(2, 0.9, 4)]})

    jobs.run_once(store, cache, Settings(env="test"))  # 没有任何事件：结果应为空
    assert store.heat == {}
    assert store.i2i(1, 10) == []
    assert cache.i2i(1, 10) == []


def test_jobs_main_without_once_blocks_in_scheduler(monkeypatch):
    """不带 --once 时必须在前台常驻跑定时器，而不是起个 daemon 线程就返回。"""
    store, cache = MemoryStore(), FakeCache()
    monkeypatch.setattr(jobs, "_store", lambda settings: store)
    monkeypatch.setattr(jobs, "_cache", lambda settings: cache)
    ran = []

    def fake_run_forever(self):
        ran.append(self)

    monkeypatch.setattr(jobs.Scheduler, "run_forever", fake_run_forever)
    assert jobs.main([]) == 0
    assert len(ran) == 1


def test_jobs_main_once_runs_one_pass(monkeypatch):
    store, cache = MemoryStore(), FakeCache()
    store.upsert_catalog(_doc(1))
    store.add_events([_started("a", 1, 1)])
    monkeypatch.setattr(jobs, "_store", lambda settings: store)
    monkeypatch.setattr(jobs, "_cache", lambda settings: cache)
    monkeypatch.setattr(jobs.Scheduler, "run_forever", lambda self: pytest.fail("--once must not loop"))
    assert jobs.main(["--once"]) == 0
    assert store.heat[1] > 0


def test_scheduler_stop_waits_for_thread():
    store, cache = MemoryStore(), FakeCache()
    scheduler = jobs.Scheduler(store, cache, Settings(env="test", jobs_interval_seconds=3600))
    scheduler.start()
    scheduler.stop()
    assert not scheduler._thread.is_alive()


def test_i2i_pairs_co_occurrence():
    store = MemoryStore()
    for user, dramas in {1: [10, 11], 2: [10, 11], 3: [10, 12]}.items():
        for j, drama in enumerate(dramas):
            store.add_events([_started(f"{user}-{j}", user, drama)])
    pairs = jobs.i2i_pairs(store, window_days=30, fanout=10, min_users=2)
    assert pairs[10][0][0] == 11  # 两人同时看过 10 和 11
    assert 12 not in [p[0] for p in pairs[10]]  # 只有一个人，不够 min_users


def test_run_once_writes_heat_i2i_profiles():
    store, cache = MemoryStore(), FakeCache()
    for drama_id in (1, 2, 3):
        store.upsert_catalog(_doc(drama_id))
    # 用户 1、2 都看过剧 1 和 2（I2I 有共现），用户 3 只看剧 3（只贡献热度）
    store.add_events(
        [
            _started("a1", 1, 1),
            _started("a2", 1, 2),
            _started("b1", 2, 1),
            _started("b2", 2, 2),
            _started("c1", 3, 3),
        ]
    )
    settings = Settings(env="test", i2i_min_users=2)
    result = jobs.run_once(store, cache, settings)
    assert result["heat"] == 3
    assert result["i2i"] == 2  # 1 -> 2 与 2 -> 1
    assert result["profiles"] == 3
    assert store.heat[1] > 0
    assert cache.heat(10)
    assert cache.new(10)


def test_offline_heat_excludes_offline_dramas():
    store, cache = MemoryStore(), FakeCache()
    store.upsert_catalog(_doc(1))
    store.upsert_catalog(_doc(2, status="OFFLINE"))
    store.add_events([_started("x1", 1, 1), _started("x2", 1, 2)])
    jobs.run_once(store, cache, Settings(env="test"))
    assert 2 not in store.heat


def test_redis_down_reads_mysql_heat_and_i2i():
    store, cache = MemoryStore(), FakeCache()
    for drama_id in (1, 2, 3):
        store.upsert_catalog(_doc(drama_id))
    store.save_heat({1: 5.0, 2: 3.0, 3: 1.0})
    store.save_i2i({1: [(2, 0.9, 4)]})
    cache.down = True

    service = RecommendService(store, cache, Settings(env="test", explore_ratio=0.0))
    home = service.recommend(RecommendRequest(scene="home", limit=3))
    assert [i.drama_id for i in home.items][:2] == [1, 2]
    related = service.recommend(RecommendRequest(scene="related", seed_drama_id=1, limit=3))
    assert related.items[0].drama_id == 2


def test_catalog_lookup_tolerates_missing_published_at():
    store, cache = MemoryStore(), FakeCache()
    store.upsert_catalog(DramaDoc(drama_id=1, status="ONLINE", total_episodes=5))
    store.save_heat({1: 1.0})
    service = RecommendService(store, cache, Settings(env="test", explore_ratio=0.0))
    result = service.recommend(RecommendRequest(scene="home", limit=1))
    assert [i.drama_id for i in result.items] == [1]
