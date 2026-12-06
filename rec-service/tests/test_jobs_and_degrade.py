"""离线任务与 Redis 降级：热度、I2I、画像，以及 Redis 挂掉时只读 MySQL。"""

from __future__ import annotations

from datetime import datetime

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
    heat = jobs.heat_scores(aggs, half_life_days=3.0)
    assert heat[1] > heat[2]  # 同样开播次数，完成 / 解锁多的更热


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
