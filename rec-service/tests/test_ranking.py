"""排序与重排：线性加权可配置、平滑、按完成率排序、多样性、曝光疲劳、已看完下沉。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.config import Settings
from app.memory_store import MemoryStore
from app.models import RecommendRequest
from app.ranking import FeatureBuilder, LinearScorer
from app.service import RecommendService
from app.store import DramaAggregate, DramaDoc

from .conftest import FakeCache


def _doc(drama_id, tags, day=1, total=10, status="ONLINE"):
    return DramaDoc(
        drama_id=drama_id,
        title=f"剧{drama_id}",
        status=status,
        total_episodes=total,
        tags=tags,
        published_at=datetime(2026, 11, day),
    )


def _seed(store, cache, docs, heat=None):
    for doc in docs:
        store.upsert_catalog(doc)
    heat = heat or {d.drama_id: 1.0 for d in docs}
    store.save_heat(heat)
    cache.set_heat(heat)
    cache.set_new(store.online_docs())


def _service(store, cache, **overrides):
    settings = Settings(env="test", explore_ratio=0.0, **overrides)
    return RecommendService(store, cache, settings)


def test_weights_change_order():
    """同一批候选，只改权重就应该改顺序 —— 权重真的是配置项。"""
    store, cache = MemoryStore(), FakeCache()
    _seed(store, cache, [_doc(1, [], day=1), _doc(2, [], day=20)])
    store.add_events(
        [{"event_id": f"i{n}", "event_type": "impression", "drama_id": 1, "props": {}} for n in range(50)]
        + [{"event_id": f"c{n}", "event_type": "cover_click", "drama_id": 1, "props": {}} for n in range(20)]
    )
    hot = _service(
        store,
        cache,
        weights={
            "home": {"click": 0.0, "finish": 0.0, "next": 0.0, "pay": 0.0, "heat": 0.0, "freshness": 5.0},
            "related": {},
            "next": {},
        },
    )
    clicked = _service(
        store,
        cache,
        weights={
            "home": {"click": 5.0, "finish": 0.0, "next": 0.0, "pay": 0.0, "heat": 0.0, "freshness": 0.0},
            "related": {},
            "next": {},
        },
    )
    fresh_first = hot.recommend(RecommendRequest(scene="home", limit=2))
    click_first = clicked.recommend(RecommendRequest(scene="home", limit=2))
    assert fresh_first.items[0].drama_id == 2  # 最新的先
    assert click_first.items[0].drama_id == 1  # 点击率高的先


def test_smoothing_does_not_let_one_click_win():
    builder = FeatureBuilder()
    glob = {"click": 0.08, "finish": 0.35, "next": 0.25, "pay": 0.05, "max_heat": 10.0}
    tiny = builder.build(_doc(1, []), DramaAggregate(impressions=1, clicks=1), 0.0, glob)
    large = builder.build(_doc(2, []), DramaAggregate(impressions=1000, clicks=120), 0.0, glob)
    assert tiny.p_click < 0.5
    assert large.p_click > tiny.p_click - 0.2
    assert large.p_click > 0.1


def test_finish_rate_orders_related():
    store, cache = MemoryStore(), FakeCache()
    docs = [_doc(1, ["都市"]), _doc(2, ["都市"]), _doc(3, ["都市"])]
    _seed(store, cache, docs)
    # 2 的完成率高，3 只有开播
    store.add_events(
        [
            {"event_id": "a", "event_type": "play_start", "drama_id": 2, "props": {}},
            {"event_id": "b", "event_type": "complete", "drama_id": 2, "props": {}},
            {"event_id": "c", "event_type": "play_start", "drama_id": 3, "props": {}},
        ]
    )
    cache.set_i2i({1: [(2, 0.5, 3), (3, 0.5, 3)]})
    store.save_i2i({1: [(2, 0.5, 3), (3, 0.5, 3)]})
    result = _service(store, cache).recommend(RecommendRequest(scene="related", seed_drama_id=1, limit=3))
    assert result.items[0].drama_id == 2


def test_completed_dramas_sink_to_the_bottom():
    store, cache = MemoryStore(), FakeCache()
    docs = [_doc(1, [], total=10), _doc(2, [], total=10)]
    _seed(store, cache, docs, heat={1: 100.0, 2: 1.0})
    store.add_events(
        [
            {"event_id": "p1", "event_type": "play_start", "user_id": 5, "drama_id": 1, "props": {}},
            {"event_id": "c1", "event_type": "complete", "user_id": 5, "drama_id": 1, "props": {"episode_no": 10}},
        ]
    )
    result = _service(store, cache).recommend(RecommendRequest(scene="home", user_id=5, limit=2))
    assert [item.drama_id for item in result.items] == [2, 1]


def test_partial_completion_is_not_treated_as_finished():
    """只看完中间某一集不算看完这部剧：降权只对「看完最后一集」生效。"""
    store, cache = MemoryStore(), FakeCache()
    docs = [_doc(1, [], total=10), _doc(2, [], total=10)]
    _seed(store, cache, docs, heat={1: 100.0, 2: 1.0})
    store.add_events(
        [
            {
                "event_id": "c1",
                "event_type": "complete",
                "user_id": 6,
                "drama_id": 1,
                "props": {"episode_no": 3},
            },
        ]
    )
    result = _service(store, cache).recommend(RecommendRequest(scene="home", user_id=6, limit=2))
    assert [item.drama_id for item in result.items] == [1, 2]


def test_adjacent_same_tag_capped():
    store, cache = MemoryStore(), FakeCache()
    docs = [_doc(i, ["都市"]) for i in (1, 2, 3, 4)] + [_doc(5, ["古装"])]
    _seed(store, cache, docs, heat={1: 40.0, 2: 30.0, 3: 20.0, 4: 10.0, 5: 1.0})
    result = _service(store, cache, max_adjacent_same_tag=2).recommend(RecommendRequest(scene="home", limit=5))
    tags = [store.get_doc(item.drama_id).tags[0] for item in result.items]
    longest = 1
    run = 1
    for prev, cur in zip(tags, tags[1:], strict=False):
        run = run + 1 if prev == cur else 1
        longest = max(longest, run)
    assert longest <= 2, tags


def test_impression_fatigue_downweights():
    """同一份热度下，最近展示过的剧被降权。用两个用户对比，避免上一次推荐自己写下的曝光。"""
    store, cache = MemoryStore(), FakeCache()
    docs = [_doc(1, []), _doc(2, [])]
    _seed(store, cache, docs, heat={1: 10.0, 2: 9.0})
    service = _service(store, cache, impression_decay=0.1)

    baseline = service.recommend(RecommendRequest(scene="home", user_id=8, limit=2))
    assert baseline.items[0].drama_id == 1

    cache.mark_impression(7, 1)
    tired = service.recommend(RecommendRequest(scene="home", user_id=7, limit=2))
    assert tired.items[0].drama_id == 2
    # 降权确实落在被展示过的那部剧上，而不是整体打折
    by_id = {item.drama_id: item.score for item in tired.items}
    assert by_id[1] < by_id[2]


def test_tag_channel_is_off_without_tags():
    store, cache = MemoryStore(), FakeCache()
    _seed(store, cache, [_doc(1, []), _doc(2, [])])
    result = _service(store, cache).recommend(RecommendRequest(scene="home", user_id=None, limit=2))
    assert all("tag" not in item.recall_sources for item in result.items)


def test_tag_channel_works_when_tags_present():
    store, cache = MemoryStore(), FakeCache()
    _seed(store, cache, [_doc(1, ["都市"]), _doc(2, ["都市"]), _doc(3, ["古装"])], heat={1: 1.0, 2: 1.0, 3: 1.0})
    store.add_events(
        [
            {"event_id": "s1", "event_type": "play_start", "user_id": 9, "drama_id": 1, "props": {}},
            {"event_id": "s2", "event_type": "complete", "user_id": 9, "drama_id": 1, "props": {}},
        ]
    )
    result = _service(store, cache).recommend(RecommendRequest(scene="home", user_id=9, limit=3))
    tagged = [item for item in result.items if "tag" in item.recall_sources]
    assert tagged and tagged[0].drama_id == 2


def test_rank_failure_degrades_to_recall_score():
    store, cache = MemoryStore(), FakeCache()
    _seed(store, cache, [_doc(1, []), _doc(2, [])])

    class Boom(LinearScorer):
        def score(self, vectors, scene):
            raise RuntimeError("model down")

    service = RecommendService(store, cache, Settings(env="test"), scorer=Boom(lambda s: {}))
    result = service.recommend(RecommendRequest(scene="home", limit=2))
    assert result.degraded is True
    assert len(result.items) == 2


def test_related_prefers_i2i_over_plain_hot():
    """related 场景里，I2I 命中的相似剧要排在「只是热度高」的剧前面。"""
    store, cache = MemoryStore(), FakeCache()
    _seed(store, cache, [_doc(1, []), _doc(2, []), _doc(3, [])], heat={1: 1.0, 2: 1.0, 3: 100.0})
    cache.set_i2i({1: [(2, 0.4, 3)]})
    store.save_i2i({1: [(2, 0.4, 3)]})
    result = _service(store, cache).recommend(RecommendRequest(scene="related", seed_drama_id=1, limit=3))
    assert result.items[0].drama_id == 2
    assert "i2i" in result.items[0].recall_sources


def test_explore_channel_only_on_home():
    """related / next 不该塞随机长尾：它们都有明确的语义。"""
    store, cache = MemoryStore(), FakeCache()
    docs = [_doc(i, []) for i in range(1, 11)]
    # 只有前 2 部有热度 / 最新：其余的剧只能靠 explore 通道进入首页
    _seed(store, cache, docs, heat={1: 9.0, 2: 8.0})
    cache.set_new([docs[0], docs[1]])
    cache.set_i2i({1: [(2, 0.3, 2)]})
    store.save_i2i({1: [(2, 0.3, 2)]})
    service = RecommendService(store, cache, Settings(env="test", explore_ratio=0.5))
    related = service.recommend(RecommendRequest(scene="related", seed_drama_id=1, limit=5))
    nxt = service.recommend(RecommendRequest(scene="next", seed_drama_id=1, limit=5))
    home = service.recommend(RecommendRequest(scene="home", limit=10))
    assert all("explore" not in i.recall_sources for i in related.items)
    assert all("explore" not in i.recall_sources for i in nxt.items)
    assert any("explore" in i.recall_sources for i in home.items)


def test_next_scene_returns_single_with_start_episode():
    store, cache = MemoryStore(), FakeCache()
    _seed(store, cache, [_doc(1, [], total=12), _doc(2, [], total=12), _doc(3, [], total=12)])
    cache.set_i2i({1: [(2, 0.9, 5), (3, 0.3, 2)]})
    store.save_i2i({1: [(2, 0.9, 5), (3, 0.3, 2)]})
    result = _service(store, cache).recommend(RecommendRequest(scene="next", seed_drama_id=1, limit=5))
    assert len(result.items) == 1
    assert result.items[0].drama_id == 2
    assert result.items[0].start_episode_no == 1


def test_continue_channel_gives_resume_episode():
    store, cache = MemoryStore(), FakeCache()
    _seed(store, cache, [_doc(1, [], total=12), _doc(2, [], total=12)])
    store.add_events(
        [
            {"event_id": "p1", "event_type": "play_start", "user_id": 3, "drama_id": 2, "props": {"episode_no": 4}},
        ]
    )
    result = _service(store, cache).recommend(RecommendRequest(scene="home", user_id=3, limit=5))
    item = next(i for i in result.items if i.drama_id == 2)
    assert item.reason == "continue"
    assert item.start_episode_no == 5


def test_continue_boost_puts_resume_first_on_home():
    """首页上「接着看」是有明确意图的，应该排在纯热度条目前面。"""
    store, cache = MemoryStore(), FakeCache()
    docs = [_doc(1, [], total=12), _doc(2, [], total=12)]
    _seed(store, cache, docs, heat={1: 5.0, 2: 6.0})
    store.add_events(
        [
            {"event_id": "p1", "event_type": "play_start", "user_id": 4, "drama_id": 1, "props": {"episode_no": 2}},
        ]
    )
    boosted = _service(store, cache, continue_boost=1.25).recommend(RecommendRequest(scene="home", user_id=4, limit=2))
    assert boosted.items[0].drama_id == 1
    assert boosted.items[0].reason == "continue"
    plain = _service(store, cache, continue_boost=1.0).recommend(RecommendRequest(scene="home", user_id=4, limit=2))
    assert plain.items[0].drama_id == 2


def test_offline_entries_are_never_recommended():
    store, cache = MemoryStore(), FakeCache()
    _seed(store, cache, [_doc(1, []), _doc(2, [], status="OFFLINE")], heat={1: 1.0, 2: 50.0})
    result = _service(store, cache).recommend(RecommendRequest(scene="home", limit=5))
    assert [item.drama_id for item in result.items] == [1]


def test_freshness_feature():
    builder = FeatureBuilder(half_life_days=7.0)
    now = datetime(2026, 12, 1)
    assert builder.freshness(now, now) == 1.0
    assert builder.freshness(now - timedelta(days=7), now) == 0.5
    assert 0.0 < builder.freshness(None, now) < 0.5


def test_fallback_keeps_completed_dramas_excluded_for_related_and_next():
    """召回只剩 seed 和已看完的剧 → 全部被过滤 → 走兜底；兜底不能把已看完的剧从热榜捞回来。"""
    store, cache = MemoryStore(), FakeCache()
    # 2 是热榜第一但用户已看完（1 集的剧看完了第 1 集）；3 没有热度，只能从「最新」里兜底出来
    docs = [_doc(1, [], day=1), _doc(2, [], day=2, total=1), _doc(3, [], day=3)]
    _seed(store, cache, docs, heat={2: 9.0, 1: 5.0})
    cache.set_i2i({1: [(2, 0.9, 3)]})
    store.save_i2i({1: [(2, 0.9, 3)]})
    store.add_events(
        [
            {"event_id": "c1", "event_type": "complete", "user_id": 7, "drama_id": 2, "props": {"episode_no": 1}},
        ]
    )
    service = _service(store, cache)

    related = service.recommend(RecommendRequest(scene="related", user_id=7, seed_drama_id=1))
    assert related.fallback == "hot"  # 确实走了兜底
    assert [i.drama_id for i in related.items] == [3]

    nxt = service.recommend(RecommendRequest(scene="next", user_id=7, seed_drama_id=1))
    assert [i.drama_id for i in nxt.items] == [3]

    # 没看完的用户照常能拿到 2：排除只针对这个用户
    other = service.recommend(RecommendRequest(scene="related", user_id=8, seed_drama_id=1))
    assert 2 in [i.drama_id for i in other.items]
