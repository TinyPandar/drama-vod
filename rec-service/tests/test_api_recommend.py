"""HTTP 契约测试：鉴权、home / related / next、分页、空结果与降级。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings

KEY = {"X-Rec-Service-Key": "test-service-key-0123456789"}


def client(store, cache, settings: Settings, mq: bool = False) -> TestClient:
    app = create_app(settings=settings, store=store, cache=cache)
    return TestClient(app)


def test_missing_key_is_401(store, cache, settings):
    with client(store, cache, settings) as c:
        resp = c.post("/v1/recommend", json={"scene": "home"})
        assert resp.status_code == 401
    with client(store, cache, settings) as c:
        resp = c.post("/v1/recommend", json={"scene": "home"}, headers={"X-Rec-Service-Key": "wrong-key-0000000000"})
        assert resp.status_code == 401


def test_healthz(store, cache, settings):
    with client(store, cache, settings) as c:
        resp = c.get("/healthz")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True


def test_home_works_with_hot_and_new_only(store, cache, settings):
    store.upsert_catalog(_doc(11))
    store.upsert_catalog(_doc(12))
    store.upsert_catalog(_doc(13, status="OFFLINE"))
    cache.set_heat({11: 5.0, 12: 1.0})
    cache.set_heat({11: 5.0, 12: 1.0})
    store.save_heat({11: 5.0, 12: 1.0})

    with client(store, cache, settings) as c:
        resp = c.post("/v1/recommend", json={"scene": "home"}, headers=KEY)
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is False
    ids = [item["drama_id"] for item in body["items"]]
    assert set(ids) == {11, 12}
    # 热度更高的排前面
    assert ids[0] == 11
    assert all(item["recall_sources"] for item in body["items"])
    # OFFLINE 不上推荐
    assert 13 not in ids
    # tag 通道这一轮没有标签：不该出现在 reason 里
    assert all(item["reason"] != "tag" for item in body["items"])


def test_empty_catalog_is_200_empty(store, cache, settings):
    with client(store, cache, settings) as c:
        resp = c.post("/v1/recommend", json={"scene": "home"}, headers=KEY)
    assert resp.status_code == 200
    body = resp.json()
    assert body["items"] == []
    assert body["degraded"] is True
    assert body["fallback"] == "hot"


def test_related_requires_seed(store, cache, settings):
    with client(store, cache, settings) as c:
        resp = c.post("/v1/recommend", json={"scene": "related"}, headers=KEY)
    assert resp.status_code == 400


def test_related_returns_i2i_and_filters_seed(store, cache, settings):
    store.upsert_catalog(_doc(21))
    store.upsert_catalog(_doc(22))
    cache.set_i2i({21: [(22, 0.9, 4)]})
    store.save_i2i({21: [(22, 0.9, 4)]})

    with client(store, cache, settings) as c:
        resp = c.post("/v1/recommend", json={"scene": "related", "seed_drama_id": 21}, headers=KEY)
    assert resp.status_code == 200
    items = resp.json()["items"]
    ids = [item["drama_id"] for item in items]
    assert 21 not in ids
    assert 22 in ids
    first = items[0]
    assert first["drama_id"] == 22
    assert "i2i" in first["recall_sources"]
    assert first["reason"] == "i2i"


def test_next_requires_seed_and_returns_one(store, cache, settings):
    store.upsert_catalog(_doc(31))
    store.upsert_catalog(_doc(32))
    store.upsert_catalog(_doc(33))
    cache.set_i2i({31: [(32, 0.7, 2)]})
    store.save_i2i({31: [(32, 0.7, 2)]})

    with client(store, cache, settings) as c:
        bad = c.post("/v1/recommend", json={"scene": "next"}, headers=KEY)
        assert bad.status_code == 400
        resp = c.post("/v1/recommend", json={"scene": "next", "seed_drama_id": 31, "limit": 5}, headers=KEY)
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["drama_id"] == 32
    assert items[0]["start_episode_no"] == 1


def test_next_skips_completed_dramas(store, cache, settings):
    for drama_id in (41, 42, 43):
        store.upsert_catalog(_doc(drama_id))
    cache.set_i2i({41: [(42, 0.9, 4), (43, 0.5, 2)]})
    store.save_i2i({41: [(42, 0.9, 4), (43, 0.5, 2)]})
    store.add_events(
        [
            _event("e1", "complete", user_id=7, drama_id=42, ep_no=30),
            _event("e2", "play_start", user_id=7, drama_id=41, ep_no=1),
        ]
    )

    with client(store, cache, settings) as c:
        resp = c.post("/v1/recommend", json={"scene": "next", "seed_drama_id": 41, "user_id": 7}, headers=KEY)
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["drama_id"] == 43


def test_limit_and_cursor_pagination(store, cache, settings):
    heat = {drama_id: float(drama_id) for drama_id in range(101, 111)}
    for drama_id in heat:
        store.upsert_catalog(_doc(drama_id))
    cache.set_heat(heat)
    store.save_heat(heat)

    with client(store, cache, settings) as c:
        first = c.post("/v1/recommend", json={"scene": "home", "limit": 4}, headers=KEY).json()
        assert len(first["items"]) == 4
        assert first["cursor"]
        second = c.post(
            "/v1/recommend", json={"scene": "home", "limit": 4, "cursor": first["cursor"]}, headers=KEY
        ).json()
    first_ids = {item["drama_id"] for item in first["items"]}
    second_ids = {item["drama_id"] for item in second["items"]}
    assert not first_ids & second_ids


def _page_through(c, body: dict, max_pages: int = 20) -> list[list[int]]:
    pages, cursor = [], None
    for _ in range(max_pages):
        req = dict(body, cursor=cursor) if cursor else dict(body)
        resp = c.post("/v1/recommend", json=req, headers=KEY)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        pages.append([item["drama_id"] for item in data["items"]])
        cursor = data["cursor"]
        if not cursor:
            return pages
    raise AssertionError("pagination did not terminate")


def test_pagination_with_impression_fatigue_has_no_duplicates_or_gaps(store, cache, settings):
    """第 1 页的曝光会让这些剧在第 2 页请求时降权下沉；按 offset 切会重复返回它们、漏掉别的。"""
    heat = {drama_id: float(drama_id) for drama_id in range(201, 211)}
    for drama_id in heat:
        store.upsert_catalog(_doc(drama_id))
    cache.set_heat(heat)
    store.save_heat(heat)

    with client(store, cache, settings) as c:
        pages = _page_through(c, {"scene": "home", "limit": 4, "user_id": 7})
    served = [d for page in pages for d in page]
    assert len(served) == len(set(served)), pages  # 不重
    assert set(served) == set(heat), pages  # 不漏
    assert pages[0] == [210, 209, 208, 207]  # 第一页仍按分数排


def test_pagination_with_random_explore_has_no_duplicates(store, cache, settings):
    """探索通道每次请求随机抽样：翻页不能因此重复。"""
    from dataclasses import replace

    settings = replace(settings, explore_ratio=0.5, recall_size=6)
    heat = {}
    for drama_id in range(301, 331):
        store.upsert_catalog(_doc(drama_id))
        if drama_id < 307:
            heat[drama_id] = float(drama_id)
    cache.set_heat(heat)
    store.save_heat(heat)

    with client(store, cache, settings) as c:
        for _ in range(5):
            pages = _page_through(c, {"scene": "home", "limit": 3})
            served = [d for page in pages for d in page]
            assert len(served) == len(set(served)), pages


@pytest.mark.parametrize(
    "payload",
    [
        b"[]",  # 解出来是列表
        b"1",  # 数字
        b'"s"',  # 字符串
        b"null",
        b'{"s": "1,2"}',  # s 不是列表
        b'{"s": [1, "x"]}',  # 列表里有非整数
        b'{"s": [true]}',
        b'{"s": [-1]}',
        b'{"o": 4}',  # 旧格式（offset）不再接受
    ],
)
def test_malformed_cursor_is_400_not_500(store, cache, settings, payload):
    import base64

    store.upsert_catalog(_doc(51))
    cursor = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    with client(store, cache, settings) as c:
        resp = c.post("/v1/recommend", json={"scene": "home", "cursor": cursor}, headers=KEY)
    assert resp.status_code == 400, resp.text


def test_bad_cursor_is_400(store, cache, settings):
    store.upsert_catalog(_doc(51))
    with client(store, cache, settings) as c:
        resp = c.post("/v1/recommend", json={"scene": "home", "cursor": "!!!not-base64!!!"}, headers=KEY)
    assert resp.status_code == 400


def test_recommend_loads_catalog_once_and_caches_aggregates(store, cache, settings):
    from dataclasses import replace

    from app.models import RecommendRequest
    from app.service import RecommendService

    for drama_id in (1, 2, 3):
        store.upsert_catalog(_doc(drama_id))
    store.save_heat({1: 3.0, 2: 2.0, 3: 1.0})
    calls = {"online_docs": 0, "aggregates": 0}
    original_docs, original_aggs = store.online_docs, store.aggregates

    def online_docs():
        calls["online_docs"] += 1
        return original_docs()

    def aggregates(since):
        calls["aggregates"] += 1
        return original_aggs(since)

    store.online_docs, store.aggregates = online_docs, aggregates

    service = RecommendService(store, cache, replace(settings, stats_cache_seconds=60))
    service.recommend(RecommendRequest(scene="home", user_id=1))
    assert calls["online_docs"] == 1  # 召回复用同一份目录，不再读第二遍
    service.recommend(RecommendRequest(scene="home", user_id=2))
    assert calls["aggregates"] == 1  # 缓存期内不重复跑全站聚合

    uncached = RecommendService(store, cache, replace(settings, stats_cache_seconds=0))
    uncached.recommend(RecommendRequest(scene="home"))
    uncached.recommend(RecommendRequest(scene="home"))
    assert calls["aggregates"] == 3


def test_shutdown_stops_jobs_scheduler(store, cache, settings, monkeypatch):
    from app import api

    monkeypatch.setenv("REC_JOBS_ENABLED", "1")
    with client(store, cache, settings):
        scheduler = api._jobs
        assert scheduler is not None and scheduler._thread.is_alive()
    assert api._jobs is None
    assert not scheduler._thread.is_alive()


def test_exclude_drama_ids(store, cache, settings):
    for drama_id in (61, 62):
        store.upsert_catalog(_doc(drama_id))
    cache.set_heat({61: 1.0, 62: 1.0})
    store.save_heat({61: 1.0, 62: 1.0})
    with client(store, cache, settings) as c:
        body = c.post("/v1/recommend", json={"scene": "home", "exclude_drama_ids": [61]}, headers=KEY).json()
    assert [item["drama_id"] for item in body["items"]] == [62]


def test_unknown_scene_is_422(store, cache, settings):
    with client(store, cache, settings) as c:
        resp = c.post("/v1/recommend", json={"scene": "episode_next"}, headers=KEY)
    assert resp.status_code == 422


def test_redis_down_falls_back_to_mysql(store, cache, settings):
    store.upsert_catalog(_doc(71))
    store.upsert_catalog(_doc(72))
    store.save_heat({71: 9.0, 72: 1.0})
    cache.down = True

    with client(store, cache, settings) as c:
        body = c.post("/v1/recommend", json={"scene": "home"}, headers=KEY).json()
    ids = [item["drama_id"] for item in body["items"]]
    assert ids == [71, 72]
    assert body["degraded"] is False


def test_duplicate_events_do_not_double_count_heat(store, cache, settings):
    """重投同一条事件不能重复加热度 —— 幂等不只是「不重复入库」。"""
    from app.api import Runtime

    runtime = Runtime(settings, store, cache)
    event = {"event_id": "heat-1", "event_type": "play_start", "user_id": 1, "drama_id": 9}
    calls = []
    original = cache.bump_events
    cache.bump_events = lambda rows: calls.append(list(rows)) or original(rows)
    try:
        first = runtime.ingestor.add_events([_event_model(event)])
        second = runtime.ingestor.add_events([_event_model(event)])
    finally:
        cache.bump_events = original
    assert first["inserted"] == 1
    assert second["inserted"] == 0
    assert len(calls) == 1  # 第二次没有任何新事件，不该再 bump


def _event_model(payload: dict):
    from app.models import BehaviorEvent

    return BehaviorEvent(**payload)


def test_fallback_does_not_return_empty_when_seed_tops_the_hot_list(store, cache, settings):
    """seed 排在热榜第一时，兜底也不能因为「取 want 行再剔掉 seed」而返回空。"""
    from app.models import RecommendRequest
    from app.service import RecommendContext, RecommendService

    for drama_id in (1, 2, 3):
        store.upsert_catalog(_doc(drama_id))
    # 1 是 seed 且热度最高，2/3 排在后面
    store.save_heat({1: 100.0, 2: 50.0, 3: 10.0})
    cache.set_heat({1: 100.0, 2: 50.0, 3: 10.0})

    service = RecommendService(store, cache, settings)
    ctx = RecommendContext(request=RecommendRequest(scene="next", seed_drama_id=1))
    items = service._fallback_items(RecommendRequest(scene="next", seed_drama_id=1, limit=1), 1, ctx)
    assert [i.drama_id for i in items] == [2]


def _doc(drama_id: int, status: str = "ONLINE"):
    from datetime import datetime

    from app.store import DramaDoc

    return DramaDoc(
        drama_id=drama_id,
        title=f"剧{drama_id}",
        status=status,
        total_episodes=10,
        published_at=datetime(2026, 11, 1),
    )


def _event(event_id, event_type, user_id=None, drama_id=None, ep_no=None):
    props = {} if ep_no is None else {"episode_no": ep_no}
    return {
        "event_id": event_id,
        "event_type": event_type,
        "user_id": user_id,
        "drama_id": drama_id,
        "episode_id": None,
        "props": props,
    }
