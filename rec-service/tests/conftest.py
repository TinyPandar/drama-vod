"""测试夹具：内存 store + 内存 cache，不连 MySQL / Redis / RabbitMQ。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cache import RecCache  # noqa: E402
from app.config import Settings  # noqa: E402
from app.memory_store import MemoryStore  # noqa: E402
from app.store import DramaDoc  # noqa: E402


class FakeCache(RecCache):
    """和 RecCache 同样接口的内存版；``down=True`` 模拟 Redis 完全不可用。"""

    def __init__(self, prefix: str = "rec:"):
        self.prefix = prefix
        self.down = False
        self._z: dict[str, dict[str, float]] = {}
        self._imp: dict[str, float] = {}

    def safe(self, what, fn, default=None):
        if self.down:
            return default
        try:
            return fn()
        except Exception:
            return default

    def set_heat(self, heat):
        if self.down:
            return False
        self._z[self.key("heat")] = {str(k): float(v) for k, v in heat.items()}
        return True

    def set_new(self, docs):
        if self.down:
            return False
        self._z[self.key("new")] = {
            str(d.drama_id): (d.published_at.timestamp() if d.published_at else float(d.drama_id))
            for d in docs
            if d.is_online
        }
        return True

    def set_i2i(self, pairs):
        if self.down:
            return False
        for key in [k for k in self._z if k.startswith(self.key("i2i"))]:
            del self._z[key]
        for drama_id, related in pairs.items():
            self._z[self.key("i2i", str(drama_id))] = {str(o): float(s) for o, s, _ in related}
        return True

    def heat(self, limit):
        if self.down:
            return []
        rows = sorted(self._z.get(self.key("heat"), {}).items(), key=lambda kv: kv[1], reverse=True)
        return [(int(k), v) for k, v in rows[:limit]]

    def new(self, limit):
        if self.down:
            return []
        rows = sorted(self._z.get(self.key("new"), {}).items(), key=lambda kv: kv[1], reverse=True)
        return [(int(k), v) for k, v in rows[:limit]]

    def i2i(self, drama_id, limit):
        if self.down:
            return []
        rows = sorted(self._z.get(self.i2i_key(drama_id), {}).items(), key=lambda kv: kv[1], reverse=True)
        return [(int(k), v) for k, v in rows[:limit]]

    def mark_impressions(self, user_id, drama_ids):
        if self.down or user_id is None:
            return

        import time

        ts = time.time()
        for drama_id in drama_ids:
            self._imp[self.imp_key(user_id, drama_id)] = ts

    def mark_impression(self, user_id, drama_id):
        self.mark_impressions(user_id, [drama_id])

    def upsert_new(self, doc):
        if self.down:
            return
        key = self.key("new")
        bucket = self._z.setdefault(key, {})
        if doc.is_online:
            bucket[str(doc.drama_id)] = doc.published_at.timestamp() if doc.published_at else float(doc.drama_id)
        else:
            bucket.pop(str(doc.drama_id), None)

    def impressions(self, user_id, drama_ids):
        if self.down or user_id is None:
            return {}
        out = {}
        for drama_id in drama_ids:
            if self.imp_key(user_id, drama_id) in self._imp:
                out[drama_id] = self._imp[self.imp_key(user_id, drama_id)]
        return out

    def bump_events(self, rows):
        return True


@pytest.fixture()
def settings() -> Settings:
    return Settings(
        env="test",
        service_key="test-service-key-0123456789",
        min_key_length=16,
        redis_prefix="rec:",
        tag_channel="auto",
        explore_ratio=0.0,
        # 测试不连 RabbitMQ：HTTP 契约测试只走内存 store / cache
        mq_enabled=False,
    )


@pytest.fixture()
def store() -> MemoryStore:
    s = MemoryStore()
    s.migrate()
    return s


@pytest.fixture()
def cache() -> FakeCache:
    return FakeCache()


@pytest.fixture()
def seeded(store, cache, settings):
    """一批 ONLINE 剧目 + 热度，够 home / related / next 三类场景跑起来。"""
    docs = [
        DramaDoc(
            drama_id=1, title="甲", status="ONLINE", total_episodes=20, tags=["都市"], published_at=_dt("2026-11-01")
        ),
        DramaDoc(
            drama_id=2, title="乙", status="ONLINE", total_episodes=30, tags=["都市"], published_at=_dt("2026-11-05")
        ),
        DramaDoc(
            drama_id=3, title="丙", status="ONLINE", total_episodes=10, tags=["古装"], published_at=_dt("2026-11-10")
        ),
        DramaDoc(
            drama_id=4, title="丁", status="OFFLINE", total_episodes=15, tags=["古装"], published_at=_dt("2026-11-12")
        ),
        DramaDoc(
            drama_id=5, title="戊", status="ONLINE", total_episodes=25, tags=["悬疑"], published_at=_dt("2026-11-15")
        ),
    ]
    for doc in docs:
        store.upsert_catalog(doc)
    cache.set_heat({1: 90.0, 2: 70.0, 3: 50.0, 5: 30.0})
    cache.set_new(store.online_docs())
    cache.set_i2i({1: [(2, 0.8, 3), (3, 0.4, 2)], 3: [(1, 0.4, 2)]})
    store.save_heat({1: 90.0, 2: 70.0, 3: 50.0, 5: 30.0})
    store.save_i2i({1: [(2, 0.8, 3), (3, 0.4, 2)], 3: [(1, 0.4, 2)]})
    return store


def _dt(value: str):
    from datetime import datetime

    return datetime.fromisoformat(value)
