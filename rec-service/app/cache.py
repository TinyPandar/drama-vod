"""Redis 读写层。所有 key 都带 ``rec:`` 前缀（可配），和 Demo 的 ``rank:hot:`` / ``play:cnt:`` 分开。

Redis 只当缓存：写失败只记日志，不报错（事实来源是 MySQL）；读失败返回空，由调用方退回 MySQL 快照。
"""

from __future__ import annotations

import time

from .logging import log

# rec:heat            ZSET  drama_id -> 热度分（离线任务写，在线只读）
# rec:new             ZSET  drama_id -> published_ts（离线任务写，在线只读）
# rec:i2i:{drama}     ZSET  related_drama_id -> 共现分
# rec:imp:{user}:{drama}  最近一次曝光/推荐的 unix ts，用于疲劳衰减
# rec:pop:tags        ZSET  tag -> 全局出现次数（判断 tag 通道是否有数据）
HEAT = "heat"
NEW = "new"
I2I = "i2i"
IMP = "imp"


class RecCache:
    def __init__(self, client, prefix: str = "rec:"):
        self.client = client
        self.prefix = prefix

    # ---- key 拼装 ----
    def key(self, *parts: str) -> str:
        return self.prefix + ":".join(parts)

    def i2i_key(self, drama_id: int) -> str:
        return self.key(I2I, str(drama_id))

    def imp_key(self, user_id, drama_id: int) -> str:
        return self.key(IMP, str(user_id), str(drama_id))

    # ---- 写：失败只记日志 ----
    def safe(self, what: str, fn, default=None):
        try:
            return fn()
        except Exception as exc:  # Redis 掉线不能影响主流程
            log("rec_redis_error", op=what, err=str(exc)[:200])
            return default

    def set_heat(self, heat: dict[int, float]) -> bool:
        def run():
            pipe = self.client.pipeline()
            pipe.delete(self.key(HEAT))
            if heat:
                pipe.zadd(self.key(HEAT), {str(k): float(v) for k, v in heat.items()})
            pipe.execute()
            return True

        return bool(self.safe("set_heat", run, False))

    def set_new(self, docs) -> bool:
        def run():
            pipe = self.client.pipeline()
            pipe.delete(self.key(NEW))
            mapping = {}
            for doc in docs:
                if not doc.is_online:
                    continue
                mapping[str(doc.drama_id)] = doc.published_at.timestamp() if doc.published_at else float(doc.drama_id)
            if mapping:
                pipe.zadd(self.key(NEW), mapping)
            pipe.execute()
            return True

        return bool(self.safe("set_new", run, False))

    def upsert_new(self, doc) -> None:
        """目录单条变更时只动这一个成员：全量重建留给离线任务，别让每次 upsert 都扫一遍目录。"""
        key = self.key(NEW)
        if doc.is_online:
            score = doc.published_at.timestamp() if doc.published_at else float(doc.drama_id)
            self.safe("upsert_new", lambda: self.client.zadd(key, {str(doc.drama_id): score}))
        else:
            # 下架 / 草稿：从「最新」里摘掉，避免 R2 继续推它
            self.safe("upsert_new", lambda: self.client.zrem(key, str(doc.drama_id)))

    def set_i2i(self, pairs: dict[int, list[tuple[int, float, int]]]) -> bool:
        def run():
            pipe = self.client.pipeline()
            # 全量重建：只清 rec:i2i:* 前缀，不碰别的 key
            for key in self.client.scan_iter(match=self.key(I2I, "*"), count=500):
                pipe.delete(key)
            for drama_id, related in pairs.items():
                if related:
                    pipe.zadd(self.key(I2I, str(drama_id)), {str(o): float(s) for o, s, _ in related})
            pipe.execute()
            return True

        return bool(self.safe("set_i2i", run, False))

    def mark_impressions(self, user_id, drama_ids: list[int]) -> None:
        """一次请求里展示过的剧统一写，用 pipeline 省往返。"""
        if user_id is None or not drama_ids:
            return
        ts = int(time.time())

        def run():
            pipe = self.client.pipeline()
            for drama_id in drama_ids:
                pipe.set(self.imp_key(user_id, drama_id), ts, ex=7 * 86400)
            pipe.execute()
            return True

        self.safe("mark_impressions", run, False)

    def mark_impression(self, user_id, drama_id: int) -> None:
        self.mark_impressions(user_id, [drama_id])

    # 在线热度增量：开播算 1，看完 / 解锁权重更高，曝光只记很轻的一点。
    # 离线任务会按时间衰减重算并覆盖 rec:heat，这里的增量只是两次任务之间的实时补充。
    def bump_events(self, rows: list[dict]) -> None:
        weights = {"play_start": 1.0, "complete": 2.0, "unlock": 3.0, "next_ep": 1.0, "cover_click": 0.5}
        gains: dict[str, float] = {}
        for row in rows:
            gain = weights.get(row.get("event_type"))
            drama_id = row.get("drama_id")
            if not gain or not drama_id:
                continue
            key = str(int(drama_id))
            gains[key] = gains.get(key, 0.0) + gain
        if not gains:
            return

        def run():
            pipe = self.client.pipeline()
            for member, gain in gains.items():
                pipe.zincrby(self.key(HEAT), gain, member)
            pipe.execute()
            return True

        self.safe("bump_events", run, False)

    # ---- 读：失败返回空，由调用方退回 MySQL ----
    def heat(self, limit: int) -> list[tuple[int, float]]:
        rows = (
            self.safe(
                "heat",
                lambda: self.client.zrevrange(self.key(HEAT), 0, limit - 1, withscores=True),
                [],
            )
            or []
        )
        return [(_int(member), float(score)) for member, score in rows if _int(member) is not None]

    def new(self, limit: int) -> list[tuple[int, float]]:
        rows = (
            self.safe(
                "new",
                lambda: self.client.zrevrange(self.key(NEW), 0, limit - 1, withscores=True),
                [],
            )
            or []
        )
        return [(_int(member), float(score)) for member, score in rows if _int(member) is not None]

    def i2i(self, drama_id: int, limit: int) -> list[tuple[int, float]]:
        rows = (
            self.safe(
                "i2i",
                lambda: self.client.zrevrange(self.i2i_key(drama_id), 0, limit - 1, withscores=True),
                [],
            )
            or []
        )
        return [(_int(member), float(score)) for member, score in rows if _int(member) is not None]

    def impressions(self, user_id, drama_ids: list[int]) -> dict[int, float]:
        if user_id is None or not drama_ids:
            return {}
        keys = [self.imp_key(user_id, d) for d in drama_ids]
        values = self.safe("impressions", lambda: self.client.mget(keys), None)
        if not values:
            return {}
        out = {}
        for drama_id, raw in zip(drama_ids, values, strict=False):
            if raw:
                out[drama_id] = float(raw)
        return out


def _int(member) -> int | None:
    try:
        return int(member)
    except (TypeError, ValueError):
        return None
