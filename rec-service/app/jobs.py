"""离线任务：热度、I2I（简化 Swing）、用户画像。进程内定时跑，也可以当一次性脚本跑。

    python -m app.jobs --once            # 跑一轮就退出（cron / 手工）
    REC_JOBS_ENABLED=1 python -m app.main  # 进程内定时（默认关，compose 里可开）

全是 SQL 聚合 + 简单数学，没有 Flink / 向量库。结果写 Redis（主读）和 MySQL（兜底）。
"""

from __future__ import annotations

import math
import threading
from datetime import datetime, timedelta, timezone

from .logging import log

EVENT_WEIGHTS = {
    "impression": 0.05,
    "cover_click": 0.5,
    "rec_click": 0.5,
    "play_start": 1.0,
    "progress": 0.3,
    "complete": 2.0,
    "next_ep": 1.0,
    "unlock": 3.0,
}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def heat_scores(aggregates: dict, half_life_days: float) -> dict[int, float]:
    """热度 = 行为加权计数 × 时间衰减。

    Phase 1 的聚合窗口是固定的（``heat_window_days``），衰减按窗口中点估计，够用；
    换成按天统计的滚动加权时，只改这个函数。
    """
    decay = 0.5 ** (1.0 / max(0.1, half_life_days))
    out = {}
    for drama_id, agg in aggregates.items():
        raw = (
            0.05 * agg.impressions
            + 0.6 * agg.clicks
            + 1.0 * agg.play_starts
            + 2.0 * agg.completes
            + 1.0 * agg.next_eps
            + 3.0 * agg.unlocks
        )
        # 完成率高的剧在小样本下也获得一点加权，对应「新剧靠早期完成率进热榜」
        finish = (agg.completes + 2.0) / (agg.play_starts + 6.0)
        out[int(drama_id)] = round(raw * (0.5 + finish) * decay, 6)
    return out


def i2i_pairs(store, window_days: int, fanout: int, min_users: int) -> dict[int, list[tuple[int, float, int]]]:
    """简化 Swing：同一用户最近看过的剧两两共现，按「共同用户数 / sqrt(两部剧各自用户数)」打分。

    只用 started（开播 / 进度 / 完成）行为，避免曝光把全站连成一张网。
    """
    since = _now() - timedelta(days=window_days)
    by_user: dict[int, set[int]] = {}
    for row in store.started_pairs(since):
        user_id, drama_id = row
        by_user.setdefault(int(user_id), set()).add(int(drama_id))
    if not by_user:
        return {}

    drama_users: dict[int, int] = {}
    co: dict[tuple[int, int], int] = {}
    for dramas in by_user.values():
        ordered = sorted(dramas)
        for drama_id in ordered:
            drama_users[drama_id] = drama_users.get(drama_id, 0) + 1
        for i, left in enumerate(ordered):
            for right in ordered[i + 1 :]:
                co[(left, right)] = co.get((left, right), 0) + 1

    pairs: dict[int, list[tuple[int, float, int]]] = {}
    for (left, right), users in co.items():
        if users < min_users:
            continue
        score = users / math.sqrt(max(1, drama_users[left]) * max(1, drama_users[right]))
        pairs.setdefault(left, []).append((right, round(score, 6), users))
        pairs.setdefault(right, []).append((left, round(score, 6), users))
    for drama_id, related in pairs.items():
        related.sort(key=lambda item: item[1], reverse=True)
        pairs[drama_id] = related[:fanout]
    return pairs


def user_profiles(store, window_days: int) -> dict[int, dict]:
    """用户画像快照：活跃度 + 看过 / 看完的剧数。标签偏好要等 Demo 有 tags 后才有内容。"""
    since = _now() - timedelta(days=window_days)
    profiles = {}
    for user_id, started, completed, last_seen in store.user_activity(since):
        profiles[int(user_id)] = {
            "started_dramas": int(started),
            "completed_dramas": int(completed),
            "last_active_at": last_seen,
        }
    return profiles


def run_once(store, cache, settings) -> dict:
    started = _now()
    window = started - timedelta(days=settings.heat_window_days)
    aggregates = store.aggregates(window)
    heat = heat_scores(aggregates, settings.heat_half_life_days)

    # 只保留 ONLINE 剧目的热度：下架的剧不该继续占热榜
    online = {doc.drama_id for doc in store.online_docs()}
    heat = {k: v for k, v in heat.items() if k in online}

    store.save_heat(heat)
    cache.set_heat(heat)
    cache.set_new(store.online_docs())

    pairs = i2i_pairs(store, settings.i2i_window_days, settings.i2i_fanout, settings.i2i_min_users)
    store.save_i2i(pairs)
    cache.set_i2i(pairs)

    profiles = user_profiles(store, settings.i2i_window_days)
    store.save_profiles(profiles)

    result = {"heat": len(heat), "i2i": len(pairs), "profiles": len(profiles)}
    log("rec_jobs_done", **result, ms=int((_now() - started).total_seconds() * 1000))
    return result


class Scheduler:
    """进程内定时器：每 ``jobs_interval_seconds`` 跑一轮 ``run_once``。跑挂了下轮照常开始。"""

    def __init__(self, store, cache, settings):
        self.store = store
        self.cache = cache
        self.settings = settings
        self._thread = None
        self._stop = threading.Event()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="rec-jobs", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        interval = max(30.0, float(self.settings.jobs_interval_seconds))
        while not self._stop.is_set():
            try:
                run_once(self.store, self.cache, self.settings)
            except Exception as exc:
                log("rec_jobs_failed", err=str(exc)[:300])
            self._stop.wait(interval)


def main(argv=None) -> int:
    """``python -m app.jobs --once``：跑一轮就退出，适合 cron 或 ``docker compose run``。"""
    import argparse
    import os

    from .cache import RecCache
    from .config import Settings

    parser = argparse.ArgumentParser(description="rec-service offline jobs")
    parser.add_argument("--once", action="store_true", help="run one pass and exit (default)")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    if args.once:
        from .mysql_store import MySqlStore

        store = MySqlStore(settings)
        store.migrate()
    else:  # pragma: no cover - 兜底：不带 --once 时按常驻定时器跑
        from .mysql_store import MySqlStore

        store = MySqlStore(settings)
        store.migrate()
        scheduler = Scheduler(store, _cache(settings), settings)
        scheduler.start()
        return 0

    import redis

    cache = RecCache(redis.Redis.from_url(settings.redis_url, decode_responses=True), settings.redis_prefix)
    run_once(store, cache, settings)
    if not os.environ.get("REC_KEEP_OPEN"):  # 便于在容器里用一次性任务
        store.close()
    return 0


def _cache(settings):  # pragma: no cover
    import redis

    from .cache import RecCache

    return RecCache(redis.Redis.from_url(settings.redis_url, decode_responses=True), settings.redis_prefix)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
