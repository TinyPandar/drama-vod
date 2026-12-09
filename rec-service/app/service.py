"""在线编排：召回 → 合并去重 → 加权排序 → 重排（多样性 / 疲劳 / 已看完）→ 分页响应。

degrade 的三种情况：
1. 某个召回通道失败 → 跳过它，其余照常；
2. 排序失败 → 用召回分 / 热度分兜底排序；
3. Redis 不可用 → 召回和疲劳都退回 MySQL（``cache`` 内部已兜底）。
如果连候选都拿不到，返回 items=[] 并带 ``degraded=true`` + ``fallback="hot"``，由 Demo 退回旧接口。
"""

from __future__ import annotations

import base64
import binascii
import json
import time
from dataclasses import dataclass, field

from .logging import log
from .models import RecommendItem, RecommendRequest, RecommendResponse
from .ranking import FeatureBuilder, LinearScorer
from .recall import Recaller
from .store import DramaAggregate, resolve_completed

SCENES = ("home", "related", "next")

# cursor 里最多记多少部已给过的剧：到上限就不再给下一页，避免 cursor 无限变长
MAX_CURSOR_SERVED = 500


@dataclass
class RankedItem:
    drama_id: int
    score: float
    reason: str
    sources: list[str]
    start_episode_no: int | None = None
    tags: tuple[str, ...] = ()
    completed: bool = False
    freshness: float = 0.0
    heat: float = 0.0


@dataclass
class RecommendContext:
    request: RecommendRequest
    degraded: bool = False
    fallback: str | None = None
    reasons: list[str] = field(default_factory=list)


class RecommendService:
    def __init__(self, store, cache, settings, scorer=None):
        self.store = store
        self.cache = cache
        self.settings = settings
        self.recaller = Recaller(store, cache, settings)
        self.features = FeatureBuilder(half_life_days=settings.freshness_half_life_days)
        self.scorer = scorer or LinearScorer(settings.weights_for)
        # (monotonic 时间, 聚合结果)：全站行为聚合是整表 GROUP BY，不能每个请求都跑一遍
        self._agg_cache: tuple[float, dict] | None = None

    # ---- 对外入口 ----
    def recommend(self, req: RecommendRequest) -> RecommendResponse:
        started = time.perf_counter()
        limit = min(req.limit or self.settings.default_limit, self.settings.max_limit)
        if req.scene == "next":
            # next 的语义是「看完这部之后接着看哪一部」：只给 1 部 + 起始集号
            limit = 1
        ctx = RecommendContext(request=req)

        if req.scene in ("related", "next") and not req.seed_drama_id:
            raise ValueError("seed_drama_id is required for related/next scenes")

        served = _decode_cursor(req.cursor)
        if served is None:
            raise ValueError("bad cursor")
        # 翻页不按 offset 切：每次请求都会重新排序（曝光疲劳、探索随机），同一个 offset 前后两次
        # 对应的不是同一批剧。cursor 里记下已经给过的剧，下一页从剩下的里取，保证不重不漏。
        skip = set(served)

        try:
            items = self._run(req, limit + 1, ctx, skip)  # 多要 1 条，用来判断还有没有下一页
        except Exception as exc:  # 排序 / 召回整体失败：退到热度兜底
            log("recommend_failed", scene=req.scene, err=str(exc)[:300])
            ctx.degraded = True
            ctx.reasons.append("exception")
            # 这里拿不到用户状态（多半正是读它时出的错），只能排除已给过的和请求里点名的
            items = self._fallback_items(req, limit + 1, ctx, skip)

        window = [item for item in items if item.drama_id not in skip]
        page = window[:limit]
        served_next = served + [item.drama_id for item in page]
        has_more = len(window) > limit and len(served_next) <= MAX_CURSOR_SERVED
        cursor = _encode_cursor(served_next) if has_more else None
        response = RecommendResponse(
            items=[_to_item(item, ctx) for item in page],
            cursor=cursor,
            degraded=ctx.degraded,
            fallback=ctx.fallback,
            request_id=req.request_id,
        )
        self._mark_impressions(req.user_id, [i.drama_id for i in page])
        log(
            "recommend",
            scene=req.scene,
            user=req.user_id,
            request_id=req.request_id,
            items=len(response.items),
            degraded=response.degraded,
            ms=int((time.perf_counter() - started) * 1000),
        )
        return response

    # ---- 主流程 ----
    def _run(self, req: RecommendRequest, want: int, ctx: RecommendContext, skip: set[int]) -> list[RankedItem]:
        seed = req.seed_drama_id
        exclude = set(req.exclude_drama_ids or []) | skip
        if seed:
            exclude.add(seed)

        store = self.store
        aggregates = self._aggregates()
        user_state = store.user_state(req.user_id, _days_ago(365)) if req.user_id is not None else None
        docs = {doc.drama_id: doc for doc in store.online_docs()}
        if user_state is not None:
            user_state.completed = resolve_completed(user_state, docs)
        if user_state is not None and req.scene in ("related", "next"):
            # related / next 都不该再推已经看完的剧：看完才轮到「换一部」
            exclude |= user_state.completed

        recalled = self.recaller.recall(req.scene, user_state, seed, exclude, docs=docs)
        if recalled.failed:
            ctx.degraded = True
            ctx.reasons.append("recall:" + ",".join(sorted(recalled.failed)))
        # 兜底要沿用这里已经算好的排除集合（含 related / next 下用户已看完的剧），
        # 否则召回全被过滤后，兜底会把刚刚刻意排除的剧从热榜里又捞回来
        if not recalled.candidates:
            ctx.degraded = True
            ctx.reasons.append("empty_recall")
            return self._fallback_items(req, want, ctx, exclude)

        candidates = [
            (drama_id, cand)
            for drama_id, cand in recalled.candidates.items()
            if drama_id in docs and drama_id not in exclude
        ]
        if not candidates:
            ctx.degraded = True
            ctx.reasons.append("all_filtered")
            return self._fallback_items(req, want, ctx, exclude)

        heat_map = dict(self.recaller.heat_rows(max(len(docs), 1) * 4))
        glob = self.features.global_stats(aggregates, heat_map)
        vectors = []
        for drama_id, _cand in candidates:
            agg = aggregates.get(drama_id) or DramaAggregate()
            vectors.append(self.features.build(docs[drama_id], agg, heat_map.get(drama_id, 0.0), glob))

        try:
            scores = self.scorer.score(vectors, req.scene)
        except Exception as exc:  # 排序失败：用召回分 / 热度分兜底
            log("rank_failed", scene=req.scene, err=str(exc)[:300])
            ctx.degraded = True
            ctx.reasons.append("rank")
            scores = {drama_id: cand.best_recall_score for drama_id, cand in candidates}

        tag_weights = self.recaller.tag_weights(user_state, docs) if user_state else {}
        ranked = self._assemble(req, vectors, scores, recalled, user_state, tag_weights, ctx)
        if req.scene == "next":
            # next 只要 1 部：不做多样性 / 疲劳 / 探索重排，顺序保持 I2I 优先
            return [item for item in ranked if not item.completed][:1]
        return self._diversify(ranked, req, ctx)

    def _assemble(self, req, vectors, scores, recalled, user_state, tag_weights, ctx) -> list[RankedItem]:
        items = []
        # related 的语义是「和这部相似」：I2I / tag 命中的条目要排在只有热度的条目前面。
        # 这里用固定倍率而不是写死顺序，热度仍然能在同来源内部起作用。
        source_prior = {"i2i": 1.3, "tag": 1.15} if req.scene == "related" else {}
        for vector in vectors:
            drama_id = vector.drama_id
            cand = recalled.candidates.get(drama_id)
            sources = list(cand.sources) if cand else []
            completed = bool(user_state and drama_id in user_state.completed)
            score = float(scores.get(drama_id, 0.0))
            for source, factor in source_prior.items():
                if source in sources:
                    score *= factor
            if req.scene == "home" and "continue" in sources:
                # 首页优先让观众接着看：继续观看是明确意图，不是「猜他想看什么」
                score *= self.settings.continue_boost
            if tag_weights and vector._tags:
                affinity = [tag_weights.get(tag, 0.0) for tag in vector._tags]
                if any(affinity):
                    score *= 1.0 + 0.15 * min(1.0, sum(affinity) / max(1.0, max(tag_weights.values())))
            if completed:
                score *= self.settings.completed_downweight
            items.append(
                RankedItem(
                    drama_id=drama_id,
                    score=round(score, 6),
                    reason=_reason(sources),
                    sources=sources,
                    start_episode_no=recalled.resume.get(drama_id),
                    tags=tuple(vector._tags),
                    completed=completed,
                    freshness=vector.freshness,
                    heat=vector.heat,
                )
            )
        # next 场景只要 1 条：I2I 优先，其次完成率（score），最后热度
        items.sort(key=lambda i: ("i2i" in i.sources, i.score, i.heat), reverse=True)
        return items

    def _diversify(self, items: list[RankedItem], req, ctx) -> list[RankedItem]:
        # 1) 已看完的剧降权后整体下沉（不直接丢弃：continue / next 之外仍有价值）
        items.sort(key=lambda i: (not i.completed, i.score, i.heat, i.freshness), reverse=True)

        # 2) 24h 曝光疲劳：最近展示过的降权
        recent = self.cache.impressions(req.user_id, [i.drama_id for i in items]) if req.user_id else {}
        if recent:
            now_ts = time.time()
            for item in items:
                seen_at = recent.get(item.drama_id)
                if seen_at and now_ts - seen_at < 86400:
                    item.score = round(item.score * self.settings.impression_decay, 6)
            items.sort(key=lambda i: (not i.completed, i.score), reverse=True)

        # 3) 相邻同标签不超过 N 个：先把超出连续上限的条目推到后面，再整体接上
        limit_n = max(1, self.settings.max_adjacent_same_tag)
        out: list[RankedItem] = []
        deferred: list[RankedItem] = []
        for item in items:
            primary = item.tags[0] if item.tags else None
            run = 0
            for previous in reversed(out):
                if primary and previous.tags and primary in previous.tags:
                    run += 1
                else:
                    break
            if primary and run >= limit_n:
                deferred.append(item)
            else:
                out.append(item)
        items = out + deferred

        # 4) 探索保底：尾部保留一点非热门来源的条目（比例为 0 时保持按分数排序，不动顺序）
        quota = int(len(items) * self.settings.explore_ratio)
        if quota <= 0:
            return items
        explore = [i for i in items if "explore" in i.sources]
        other = [i for i in items if "explore" not in i.sources]
        return other + explore[:quota]

    def _aggregates(self) -> dict:
        """全站行为聚合，进程内缓存 ``stats_cache_seconds`` 秒（0 = 不缓存）。

        这是对行为表的整窗口 GROUP BY，按 QPS 线性放大会拖垮库；统计特征晚几十秒更新没有影响。
        """
        ttl = float(self.settings.stats_cache_seconds)
        now = time.monotonic()
        cached = self._agg_cache
        if ttl > 0 and cached is not None and now - cached[0] < ttl:
            return cached[1]
        aggregates = self.store.aggregates(_days_ago(self.settings.heat_window_days))
        if ttl > 0:
            self._agg_cache = (now, aggregates)
        return aggregates

    def _fallback_items(
        self, req: RecommendRequest, want: int, ctx: RecommendContext, also_exclude: set[int] | None = None
    ) -> list[RankedItem]:
        """rec 内部拿不到候选时的保守结果：只用热度 + 最新，来源标 fallback。

        ``also_exclude``：调用方已经确定不能出现的剧（翻页已给过的、related / next 下用户已看完的）。
        请求里的 ``exclude_drama_ids`` 和 seed 这里总会排除。
        """
        ctx.fallback = "hot"
        exclude = set(req.exclude_drama_ids or []) | (also_exclude or set())
        if req.seed_drama_id:
            exclude.add(req.seed_drama_id)
        docs = {doc.drama_id: doc for doc in self.store.online_docs()}
        # 取行数要按「过滤后还想要 want 条」放大：seed / 已排除的剧可能正好排在热榜最前面，
        # 只取 want 行会在剔掉它们之后变成空结果。
        fetch = max(want + len(exclude), want) * 4
        out: list[RankedItem] = []
        seen: set[int] = set()
        for source, rows in (("hot", self.recaller.heat_rows(fetch)), ("new", self.recaller.new_rows(fetch))):
            for drama_id, score in rows:
                if drama_id in seen or drama_id in exclude or drama_id not in docs:
                    continue
                seen.add(drama_id)
                out.append(
                    RankedItem(
                        drama_id=drama_id,
                        score=float(score),
                        reason="fallback",
                        sources=[source],
                    )
                )
                if len(out) >= want:
                    return out
        return out

    def _mark_impressions(self, user_id, drama_ids: list[int]) -> None:
        self.cache.mark_impressions(user_id, drama_ids)


def _to_item(item: RankedItem, ctx: RecommendContext) -> RecommendItem:
    start = item.start_episode_no
    if start is None and ctx.request.scene == "next":
        start = 1
    return RecommendItem(
        drama_id=item.drama_id,
        score=item.score,
        reason=item.reason,
        recall_sources=item.sources,
        start_episode_no=start,
    )


def _reason(sources: list[str]) -> str:
    for name in ("i2i", "continue", "tag", "hot", "new", "explore"):
        if name in sources:
            return name
    return sources[0] if sources else "hot"


def _days_ago(days: int):
    from datetime import datetime, timedelta, timezone

    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)


def _encode_cursor(served: list[int]) -> str:
    """cursor = 已经返回过的 drama_id 列表（不透明字符串，客户端原样带回）。"""
    payload = json.dumps({"s": served}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str | None) -> list[int] | None:
    """返回已给过的 drama_id 列表；cursor 不合法时返回 None（接口回 400）。"""
    if not cursor:
        return []
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
    except (ValueError, TypeError, binascii.Error):  # JSONDecodeError / UnicodeDecodeError 都是 ValueError
        return None
    # 解出来可能是任意 JSON（列表、数字、字符串……），逐层校验，别让 .get / int() 抛到 500
    if not isinstance(data, dict):
        return None
    served = data.get("s")
    if not isinstance(served, list) or len(served) > MAX_CURSOR_SERVED:
        return None
    if not all(isinstance(d, int) and not isinstance(d, bool) and d > 0 for d in served):
        return None
    return served
