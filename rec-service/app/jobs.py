"""离线任务：热度、I2I（简化 Swing）、用户画像。进程内定时跑，也可以当一次性脚本跑。

    python -m app.jobs --once            # 跑一轮就退出（cron / 手工）
    python -m app.jobs                   # 前台常驻，每 REC_JOBS_INTERVAL_SECONDS 跑一轮
    REC_JOBS_ENABLED=1 python -m app.main  # 进程内定时（默认关，compose 里可开）

全是 SQL 聚合 + 简单数学，没有 Flink / 向量库。结果写 Redis（主读）和 MySQL（兜底）。
"""

from __future__ import annotations

import math
import threading
from datetime import datetime, timedelta, timezone

from .heat import HEAT_EVENT_WEIGHTS
from .logging import log


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def heat_scores(aggregates: dict) -> dict[int, float]:
    """热度 = 行为加权计数 ×（0.5 + 平滑完成率）。

    时间衰减不在这里做：传进来的应该是 ``store.decayed_aggregates`` 的结果，每条事件已经按
    自己的年龄（半衰期 ``REC_HEAT_HALF_LIFE_DAYS``）衰减过。对所有剧乘同一个系数不会改变排名。
    """
    w = HEAT_EVENT_WEIGHTS
    out = {}
    for drama_id, agg in aggregates.items():
        # clicks 里 cover_click / rec_click 已经合并计数，两者权重相同
        raw = (
            w["impression"] * agg.impressions
            + w["cover_click"] * agg.clicks
            + w["play_start"] * agg.play_starts
            + w["complete"] * agg.completes
            + w["next_ep"] * agg.next_eps
            + w["unlock"] * agg.unlocks
        )
        # 完成率高的剧在小样本下也获得一点加权，对应「新剧靠早期完成率进热榜」
        finish = (agg.completes + 2.0) / (agg.play_starts + 6.0)
        out[int(drama_id)] = round(raw * (0.5 + finish), 6)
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
    aggregates = store.decayed_aggregates(window, settings.heat_half_life_days, started)
    heat = heat_scores(aggregates)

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
        """进程内后台线程（随 API 进程启动）。"""
        self._thread = threading.Thread(target=self._loop, name="rec-jobs", daemon=True)
        self._thread.start()

    def run_forever(self) -> None:
        """在当前线程里常驻跑（独立的 jobs 进程用）；Ctrl-C / ``stop()`` 后返回。"""
        try:
            self._loop()
        except KeyboardInterrupt:
            self.stop()

    def stop(self, timeout: float | None = 5.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            # 正在跑的那一轮跑完再退，避免关库连接时任务还在写
            thread.join(timeout)

    def _loop(self) -> None:
        interval = max(30.0, float(self.settings.jobs_interval_seconds))
        while not self._stop.is_set():
            try:
                run_once(self.store, self.cache, self.settings)
            except Exception as exc:
                log("rec_jobs_failed", err=str(exc)[:300])
            self._stop.wait(interval)


def main(argv=None) -> int:
    """``python -m app.jobs --once`` 跑一轮就退出（cron / ``docker compose run``）；
    不带 ``--once`` 时在前台常驻，每 ``REC_JOBS_INTERVAL_SECONDS`` 跑一轮，直到进程被停掉。"""
    import argparse

    from .config import Settings

    parser = argparse.ArgumentParser(description="rec-service offline jobs")
    parser.add_argument(
        "--once",
        action="store_true",
        help="run one pass and exit; without it, keep running every REC_JOBS_INTERVAL_SECONDS",
    )
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    store = _store(settings)
    store.migrate()
    cache = _cache(settings)
    try:
        if args.once:
            run_once(store, cache, settings)
        else:
            # 必须在前台阻塞：daemon 线程会随主线程返回一起被杀掉，一轮都跑不了
            Scheduler(store, cache, settings).run_forever()
    finally:
        store.close()
    return 0


def _store(settings):  # pragma: no cover - 测试里替换成内存实现
    from .mysql_store import MySqlStore

    return MySqlStore(settings)


def _cache(settings):  # pragma: no cover
    import redis

    from .cache import RecCache

    return RecCache(redis.Redis.from_url(settings.redis_url, decode_responses=True), settings.redis_prefix)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
