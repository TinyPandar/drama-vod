"""写入口：事件幂等、目录 upsert（含 tags / is_paid 投影字段缺失的情况）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.api import create_app

KEY = {"X-Rec-Service-Key": "test-service-key-0123456789"}


def test_event_batch_idempotent(store, cache, settings):
    app = create_app(settings=settings, store=store, cache=cache)
    events = {
        "events": [
            {
                "event_id": "evt-1",
                "event_type": "play_start",
                "user_id": 3,
                "drama_id": 9,
                "episode_id": 90,
                "props": {"scene": "home", "rec_request_id": "r1"},
            },
            {
                "event_id": "evt-2",
                "event_type": "complete",
                "user_id": 3,
                "drama_id": 9,
                "episode_id": 90,
                "props": {"watch_ms": 600000, "duration_ms": 600000},
            },
        ]
    }
    with TestClient(app) as c:
        first = c.post("/v1/events", json=events, headers=KEY)
        assert first.status_code == 200
        assert first.json() == {"received": 2, "inserted": 2, "duplicate": 0}
        second = c.post("/v1/events", json=events, headers=KEY)
        assert second.json() == {"received": 2, "inserted": 0, "duplicate": 2}
    assert len(store.all_events()) == 2


def test_duplicate_event_id_in_same_batch(store, cache, settings):
    app = create_app(settings=settings, store=store, cache=cache)
    body = {
        "events": [
            {"event_id": "dup", "event_type": "play_start", "user_id": 1, "drama_id": 1},
            {"event_id": "dup", "event_type": "play_start", "user_id": 1, "drama_id": 1},
        ]
    }
    with TestClient(app) as c:
        result = c.post("/v1/events", json=body, headers=KEY).json()
    assert result["inserted"] == 1
    assert result["duplicate"] == 1


def test_unknown_event_type_is_rejected(store, cache, settings):
    app = create_app(settings=settings, store=store, cache=cache)
    body = {"events": [{"event_id": "x", "event_type": "watched_forever", "user_id": 1, "drama_id": 1}]}
    with TestClient(app) as c:
        assert c.post("/v1/events", json=body, headers=KEY).status_code == 422


def test_anonymous_events_allowed(store, cache, settings):
    app = create_app(settings=settings, store=store, cache=cache)
    body = {
        "events": [
            {
                "event_id": "anon-1",
                "event_type": "impression",
                "user_id": None,
                "drama_id": 5,
                "props": {"scene": "home"},
            }
        ]
    }
    with TestClient(app) as c:
        assert c.post("/v1/events", json=body, headers=KEY).status_code == 200
    assert store.all_events()[0]["user_id"] is None


def test_catalog_upsert_is_idempotent(store, cache, settings):
    app = create_app(settings=settings, store=store, cache=cache)
    payload = {
        "drama_id": 42,
        "title": "测试剧",
        "cover_key": "covers/42.jpg",
        "status": "ONLINE",
        "total_episodes": 24,
        "tags": ["都市", "复仇"],
        "is_paid": True,
        "free_episode_count": 3,
        "updated_at": "2026-11-20T10:00:00",
    }
    with TestClient(app) as c:
        first = c.post("/v1/catalog/upsert", json=payload, headers=KEY).json()
        second = c.post("/v1/catalog/upsert", json=payload, headers=KEY).json()
    assert first == {"drama_id": 42, "created": True}
    assert second == {"drama_id": 42, "created": False}
    doc = store.get_doc(42)
    assert doc.tags == ["都市", "复仇"]
    assert doc.is_paid is True
    assert doc.free_episode_count == 3


def test_catalog_upsert_without_tags_or_paid_fields(store, cache, settings):
    """Tags / is_paid / free_episode_count 是 Demo 的投影字段，可以整块缺失。"""
    app = create_app(settings=settings, store=store, cache=cache)
    payload = {"drama_id": 43, "title": "无标签剧", "status": "ONLINE", "total_episodes": 8}
    with TestClient(app) as c:
        assert c.post("/v1/catalog/upsert", json=payload, headers=KEY).status_code == 200
        body = c.post("/v1/recommend", json={"scene": "home"}, headers=KEY).json()
    doc = store.get_doc(43)
    assert doc.tags == []
    assert doc.is_paid is False
    assert [item["drama_id"] for item in body["items"]] == [43]


def test_catalog_upsert_overwrites_status(store, cache, settings):
    app = create_app(settings=settings, store=store, cache=cache)
    with TestClient(app) as c:
        c.post("/v1/catalog/upsert", json={"drama_id": 44, "status": "ONLINE"}, headers=KEY)
        assert [d.drama_id for d in store.online_docs()] == [44]
        c.post("/v1/catalog/upsert", json={"drama_id": 44, "status": "OFFLINE"}, headers=KEY)
        assert store.online_docs() == []
        body = c.post("/v1/recommend", json={"scene": "home"}, headers=KEY).json()
    assert body["items"] == []


def test_catalog_upsert_rejects_bad_id(store, cache, settings):
    app = create_app(settings=settings, store=store, cache=cache)
    with TestClient(app) as c:
        assert c.post("/v1/catalog/upsert", json={"drama_id": 0}, headers=KEY).status_code == 422
        assert c.post("/v1/catalog/upsert", json={"title": "no id"}, headers=KEY).status_code == 422
