"""Phase 1 排序：可配置的多目标线性加权。

    score = w_c*p_click + w_f*p_finish + w_n*p_next + w_p*p_pay + w_h*heat' + w_r*freshness

p_* 都是平滑后的统计 / 规则代理，不是模型输出。``FeatureVector`` 是给后续 LR / LightGBM 留的同一个
接口：只要替换 ``LinearScorer.score`` 的实现（或者注入别的 ``Scorer``），召回和重排都不用动。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

from .store import DramaAggregate, DramaDoc, UserState

# 贝叶斯平滑的先验强度：样本少时向全局均值收敛，避免 1/1 = 100% 完成率霸榜。
PRIOR = 20.0
GLOBAL_PRIORS = {"click": 0.08, "finish": 0.35, "next": 0.25, "pay": 0.05}


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class FeatureVector:
    drama_id: int
    p_click: float = 0.0
    p_finish: float = 0.0
    p_next: float = 0.0
    p_pay: float = 0.0
    heat: float = 0.0
    freshness: float = 0.0
    # 只用于重排/调试，不参与加权（名字以 _ 开头，不当作权重项）
    _heat_raw: float = 0.0
    _completed: bool = False
    _tags: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return asdict(self)


def _ratio(num: float, den: float, prior: float) -> float:
    return (num + PRIOR * prior) / (den + PRIOR)


class FeatureBuilder:
    """把「全局统计 + 用户状态 + 剧目投影」拼成特征。

    所有输入都可以缺失：没有事件时 p_* 就等于全局先验，排序退化为 heat + freshness。
    """

    def __init__(self, half_life_days: float = 7.0, heat_floor: float = 1.0):
        self.half_life_days = max(0.1, half_life_days)
        self.heat_floor = heat_floor

    def global_stats(self, aggregates: dict[int, DramaAggregate], heat: dict[int, float]) -> dict:
        impressions = sum(a.impressions for a in aggregates.values())
        clicks = sum(a.clicks for a in aggregates.values())
        starts = sum(a.play_starts for a in aggregates.values())
        completes = sum(a.completes for a in aggregates.values())
        nexts = sum(a.next_eps for a in aggregates.values())
        unlocks = sum(a.unlocks for a in aggregates.values())
        max_heat = max((heat.get(k, 0.0) for k in aggregates), default=0.0)
        return {
            "click": _ratio(clicks, impressions, GLOBAL_PRIORS["click"]),
            "finish": _ratio(completes, starts, GLOBAL_PRIORS["finish"]),
            "next": _ratio(nexts, completes, GLOBAL_PRIORS["next"]),
            "pay": _ratio(unlocks, starts, GLOBAL_PRIORS["pay"]),
            "max_heat": max_heat,
        }

    def build(
        self, doc: DramaDoc, agg: DramaAggregate, heat_raw: float, glob: dict, ts: datetime | None = None
    ) -> FeatureVector:
        ts = ts or now()
        p_click = _ratio(agg.clicks, agg.impressions, glob["click"])
        p_finish = _ratio(agg.completes, agg.play_starts, glob["finish"])
        p_next = _ratio(agg.next_eps, agg.completes, glob["next"])
        p_pay = _ratio(agg.unlocks, agg.play_starts, glob["pay"])
        return FeatureVector(
            drama_id=doc.drama_id,
            p_click=round(p_click, 6),
            p_finish=round(p_finish, 6),
            p_next=round(p_next, 6),
            p_pay=round(p_pay, 6),
            heat=self.normalize_heat(heat_raw, glob["max_heat"]),
            freshness=self.freshness(doc.published_at, ts),
            _heat_raw=heat_raw,
            _tags=tuple(doc.tags),
        )

    def normalize_heat(self, raw: float, max_heat: float) -> float:
        if raw <= 0:
            return 0.0
        if max_heat <= 0:
            max_heat = raw
        return round(math.log1p(max(0.0, raw)) / math.log1p(max(max_heat, 1.0)), 6)

    def freshness(self, published_at: datetime | None, ts: datetime) -> float:
        if published_at is None:
            return 0.35  # 不知道上架时间：给中间偏低的固定值，不因为缺失而拿满分
        age_days = max(0.0, (ts - published_at).total_seconds() / 86400.0)
        return round(0.5 ** (age_days / self.half_life_days), 6)

    def user_bias(self, user_state: UserState | None, doc: DramaDoc) -> float:
        """用户对这部剧所属标签的历史完成倾向，[-0.2, +0.2]，作为 p_finish 的微调。"""
        if not user_state or not user_state.tag_weights or not doc.tags:
            return 0.0
        weights = [user_state.tag_weights.get(tag, 0.0) for tag in doc.tags]
        if not weights:
            return 0.0
        value = sum(weights) / len(weights)
        return max(-0.2, min(0.2, value))


class Scorer:
    """排序接口。Phase 1 只有 LinearScorer；以后接 LR / LightGBM 时换实现即可。"""

    name = "base"

    def score(self, vectors: list[FeatureVector], scene: str) -> dict[int, float]:  # pragma: no cover
        raise NotImplementedError


class LinearScorer(Scorer):
    name = "linear-v1"

    def __init__(self, weights_for, user_bias_for=None):
        self.weights_for = weights_for
        self.user_bias_for = user_bias_for or (lambda _drama_id: 0.0)

    def score(self, vectors: list[FeatureVector], scene: str) -> dict[int, float]:
        w = self.weights_for(scene)
        out = {}
        for v in vectors:
            total = (
                w.get("click", 0.0) * v.p_click
                + w.get("finish", 0.0) * (v.p_finish + self.user_bias_for(v.drama_id))
                + w.get("next", 0.0) * v.p_next
                + w.get("pay", 0.0) * v.p_pay
                + w.get("heat", 0.0) * v.heat
                + w.get("freshness", 0.0) * v.freshness
            )
            out[v.drama_id] = round(total, 6)
        return out
