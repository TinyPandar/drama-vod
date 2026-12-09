"""多路召回：并行跑各通道，任一通道失败只跳过它，不影响其它通道。

R1 Hot / R2 New / R3 I2I / R4 Tag / R5 Continue / R6 Explore，单位一律是 drama_id。
每个通道返回 ``[(drama_id, 通道内分)]``；合并时同剧取并集、记下全部来源。

R4 Tag 依赖剧目标签。这一轮 Demo 的 drama 表没有 tags 列，所以默认情况下标签是空的，
通道自动关闭（``RecallOutcome.disabled`` 里会记一笔），不会报错也不会拖慢其它通道。
"""

from __future__ import annotations

import random
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime

from .logging import log
from .store import DramaDoc, UserState

CHANNELS = ("hot", "new", "i2i", "tag", "continue", "explore")


@dataclass
class Candidate:
    drama_id: int
    sources: list[str] = field(default_factory=list)
    best_recall_score: float = 0.0

    def add(self, source: str, score: float) -> None:
        if source not in self.sources:
            self.sources.append(source)
        self.best_recall_score = max(self.best_recall_score, score)


@dataclass
class RecallOutcome:
    candidates: dict[int, Candidate] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)
    disabled: list[str] = field(default_factory=list)
    resume: dict[int, int] = field(default_factory=dict)

    def add(self, channel: str, rows: list[tuple[int, float]]) -> None:
        for drama_id, score in rows:
            self.candidates.setdefault(int(drama_id), Candidate(int(drama_id))).add(channel, float(score))


class Recaller:
    def __init__(self, store, cache, settings):
        self.store = store
        self.cache = cache
        self.settings = settings

    # ---- Redis 优先、MySQL 兜底 ----
    def heat_rows(self, limit: int) -> list[tuple[int, float]]:
        rows = self.cache.heat(limit)
        if rows:
            return rows
        heat = self.store.heat_map()
        return sorted(heat.items(), key=lambda kv: kv[1], reverse=True)[:limit]

    def new_rows(self, limit: int) -> list[tuple[int, float]]:
        rows = self.cache.new(limit)
        if rows:
            return rows
        docs = self.store.list_online(limit)
        return [
            (doc.drama_id, doc.published_at.timestamp() if doc.published_at else float(doc.drama_id)) for doc in docs
        ]

    def i2i_rows(self, drama_id: int, limit: int) -> list[tuple[int, float]]:
        rows = self.cache.i2i(drama_id, limit)
        return rows or self.store.i2i(drama_id, limit)

    # ---- 标签：无标签时整条通道关闭 ----
    def tag_channel_on(self, docs: dict[int, DramaDoc]) -> bool:
        mode = (self.settings.tag_channel or "auto").lower()
        if mode == "off":
            return False
        if mode == "force":
            return True
        return any(doc.tags for doc in docs.values())

    def tag_weights(self, user_state: UserState | None, docs: dict[int, DramaDoc]) -> dict[str, float]:
        """用户标签偏好来自他看过 / 看完的剧的标签，不需要额外存储。"""
        if not user_state:
            return {}
        weights: dict[str, float] = {}
        for drama_id in user_state.started:
            doc = docs.get(drama_id)
            if doc is None:
                continue
            boost = 2.0 if drama_id in user_state.completed else 1.0
            for tag in doc.tags:
                weights[tag] = weights.get(tag, 0.0) + boost
        return weights

    # ---- 通道 ----
    def recall_hot(self, limit: int) -> list[tuple[int, float]]:
        return self.heat_rows(limit)

    def recall_new(self, limit: int) -> list[tuple[int, float]]:
        return self.new_rows(limit)

    def recall_i2i(self, seeds: list[int], limit: int) -> list[tuple[int, float]]:
        merged: dict[int, float] = {}
        per_seed = max(1, limit // max(1, len(seeds)))
        for drama_id in seeds:
            for other, score in self.i2i_rows(drama_id, per_seed):
                if other == drama_id or other in seeds:
                    continue
                merged[other] = max(merged.get(other, 0.0), score)
        return sorted(merged.items(), key=lambda kv: kv[1], reverse=True)[:limit]

    def recall_tag(
        self, weights: dict[str, float], docs: dict[int, DramaDoc], limit: int, exclude: set[int] | None = None
    ) -> list[tuple[int, float]]:
        if not weights:
            return []
        exclude = exclude or set()
        rows = []
        for doc in docs.values():
            if doc.drama_id in exclude or not doc.tags:
                continue
            matched = [weights.get(tag, 0.0) for tag in doc.tags]
            positive = [m for m in matched if m > 0]
            if positive:
                rows.append((doc.drama_id, sum(positive) / len(positive)))
        rows.sort(key=lambda kv: kv[1], reverse=True)
        return rows[:limit]

    def recall_continue(
        self, user_state: UserState | None, docs: dict[int, DramaDoc], limit: int
    ) -> tuple[list[tuple[int, float]], dict[int, int]]:
        """未看完的剧。第二个返回值是每部剧的续播集号（``start_episode_no``）。"""
        if not user_state or not user_state.started:
            return [], {}
        resumed: dict[int, int] = {}
        for drama_id in user_state.started:
            doc = docs.get(drama_id)
            if doc is None:
                continue
            last = user_state.last_episode.get(drama_id) or 0
            total = doc.total_episodes or 0
            if total and last >= total:
                continue  # 已看完，交给 next 场景 / I2I
            resumed[drama_id] = max(1, min(last + 1, total or last + 1))
        if not resumed:
            return [], {}
        return [(drama_id, 1.0) for drama_id in list(resumed)[:limit]], resumed

    def recall_explore(self, docs: dict[int, DramaDoc], limit: int, exclude: set[int]) -> list[tuple[int, float]]:
        pool = [d for d in docs.values() if d.drama_id not in exclude]
        if not pool:
            return []
        pool.sort(key=lambda d: (d.published_at is not None, d.published_at or datetime.min, d.drama_id))
        tail = pool[int(len(pool) * 0.5) :] or pool
        picked = random.sample(tail, k=min(limit, len(tail)))
        return [(doc.drama_id, 0.1) for doc in picked]

    # ---- 合并 ----
    def recall(
        self,
        scene: str,
        user_state: UserState | None,
        seed: int | None,
        exclude: set[int] | None = None,
        docs: dict[int, DramaDoc] | None = None,
    ) -> RecallOutcome:
        """``docs`` 传入调用方已经加载好的在线目录，避免同一请求里把整张目录表读两遍。"""
        limit = self.settings.recall_size
        if docs is None:
            docs = {doc.drama_id: doc for doc in self.store.online_docs()}
        tags_on = self.tag_channel_on(docs)
        outcome = RecallOutcome()
        if not tags_on:
            outcome.disabled.append("tag")

        weights = self.tag_weights(user_state, docs) if tags_on else {}
        jobs: list[tuple[str, object]] = []
        resume: dict[int, int] = {}

        if scene == "related":
            if seed is None:
                return outcome
            jobs.append(("i2i", lambda: self.recall_i2i([seed], limit)))
            if tags_on:
                seed_tags = {t: 1.0 for t in (docs[seed].tags if seed in docs else [])}
                if seed_tags:
                    jobs.append(("tag", lambda: self.recall_tag(seed_tags, docs, limit, {seed})))
            jobs.append(("hot", lambda: self.recall_hot(limit)))
        elif scene == "next":
            if seed is None:
                return outcome
            jobs.append(("i2i", lambda: self.recall_i2i([seed], limit)))
            jobs.append(("hot", lambda: self.recall_hot(limit)))
        else:
            jobs.append(("hot", lambda: self.recall_hot(limit)))
            jobs.append(("new", lambda: self.recall_new(limit)))
            seeds = self._seeds(user_state, docs)
            if seeds:
                jobs.append(("i2i", lambda: self.recall_i2i(seeds, limit)))
            if weights:
                # 已经开播的剧由 continue / i2i 负责，标签通道只补「没碰过的同类型」
                started = set(user_state.started) if user_state else set()
                jobs.append(("tag", lambda: self.recall_tag(weights, docs, limit, started)))
            if user_state and user_state.started:
                jobs.append(("continue", lambda: self.recall_continue(user_state, docs, limit)))

        results, resume = self._run_channels(jobs, outcome)
        for name, rows in results.items():
            # 只保留 ONLINE 且仍在目录里的剧：Demo 会把非上架 / 无可播集的剧从展示里去掉
            outcome.add(name, [(d, s) for d, s in rows if d in docs])
        outcome.resume = resume

        excluded = set(outcome.candidates) | (exclude or set())
        explore_limit = int(limit * self.settings.explore_ratio)
        # 探索只属于 home：related 是「和这部相似的」、next 是「换一部接着看」，都不该塞随机长尾
        if scene != "home" or explore_limit <= 0:
            return outcome
        try:
            rows = self.recall_explore(docs, explore_limit, excluded)
            outcome.add("explore", [(d, s) for d, s in rows if d in docs])
        except Exception as exc:
            log("recall_channel_failed", channel="explore", err=str(exc)[:200])
            outcome.failed.append("explore")
        return outcome

    def _run_channels(self, jobs, outcome: RecallOutcome) -> tuple[dict[str, list[tuple[int, float]]], dict[int, int]]:
        results: dict[str, list[tuple[int, float]]] = {}
        resume: dict[int, int] = {}
        if not jobs:
            return results, resume

        def call(name, fn):
            try:
                return name, fn(), None
            except Exception as exc:
                log("recall_channel_failed", channel=name, err=str(exc)[:200])
                return name, None, exc

        if len(jobs) == 1:
            name, fn = jobs[0]
            name, value, error = call(name, fn)
            if error is None:
                self._absorb(results, resume, name, value)
            else:
                outcome.failed.append(name)
            return results, resume

        with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool_api:
            futures = [pool_api.submit(call, name, fn) for name, fn in jobs]
            for future in futures:
                name, value, error = future.result()
                if error is None:
                    self._absorb(results, resume, name, value)
                else:
                    outcome.failed.append(name)
        return results, resume

    @staticmethod
    def _absorb(results, resume, name, value) -> None:
        if name == "continue":
            rows, resume_rows = value
            results[name] = rows
            resume.update(resume_rows)
        else:
            results[name] = value

    def _seeds(self, user_state: UserState | None, docs: dict[int, DramaDoc], max_seeds: int = 3) -> list[int]:
        if not user_state or not user_state.started:
            return []
        seeds = [d for d in user_state.started if d in docs]
        seeds.sort(key=lambda d: user_state.max_episode.get(d, 0), reverse=True)
        return seeds[:max_seeds]
