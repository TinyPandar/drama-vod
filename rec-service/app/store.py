"""存储抽象。线上实现是 MySQL（事实来源），测试用内存实现，两者行为对齐。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


@dataclass
class DramaDoc:
    drama_id: int
    title: str = ""
    cover_key: str | None = None
    status: str = "ONLINE"
    total_episodes: int = 0
    tags: list[str] = field(default_factory=list)
    is_paid: bool = False
    free_episode_count: int = 0
    published_at: datetime | None = None
    source_updated_at: datetime | None = None

    @property
    def is_online(self) -> bool:
        # status 缺失时按 ONLINE 处理：Demo 已经是「只把可播的剧推上来」的一方。
        return (self.status or "ONLINE").upper() == "ONLINE"


@dataclass
class DramaAggregate:
    """一个剧在统计窗口内的计数，用于 Phase 1 的规则特征。

    ``decayed_aggregates`` 返回的是按时间衰减后的加权计数，字段值是浮点数。
    """

    impressions: int = 0
    clicks: int = 0
    play_starts: int = 0
    completes: int = 0
    next_eps: int = 0
    unlocks: int = 0
    heat: float = 0.0


@dataclass
class UserState:
    user_id: int
    completed: set[int] = field(default_factory=set)
    started: set[int] = field(default_factory=set)
    last_episode: dict[int, int] = field(default_factory=dict)
    max_episode: dict[int, int] = field(default_factory=dict)
    # 每部剧已看完的集（键是 ep_no，未知集号时退回 episode_id）。总集数在剧目投影里，
    # 所以要等拿到 docs 之后才能判断「整部剧看完了」。
    completed_episodes: dict[int, set[object]] = field(default_factory=dict)
    impressions: dict[int, int] = field(default_factory=dict)


def resolve_completed(user_state: UserState | None, docs: dict[int, "DramaDoc"]) -> set[int]:
    """把「看完了最后一集」翻译成完成剧集合；总集数缺失时只认末集 complete 且有 max_episode。"""
    if user_state is None:
        return set()
    out = set()
    for drama_id, episodes in user_state.completed_episodes.items():
        doc = docs.get(drama_id)
        total = (doc.total_episodes if doc else 0) or 0
        if total and len(episodes) >= total:
            out.add(drama_id)
            continue
        numeric = [e for e in episodes if isinstance(e, int)]
        if total and numeric and max(numeric) >= total:
            out.add(drama_id)
    return out


class Store(Protocol):
    def migrate(self) -> None: ...

    def upsert_catalog(self, doc: DramaDoc) -> bool:
        """幂等 upsert，返回是否新插入（新增的剧需要进 R2/探索）。"""
        ...

    def get_doc(self, drama_id: int) -> DramaDoc | None: ...

    def list_online(self, limit: int) -> list[DramaDoc]:
        """按 published_at 倒序（缺失时按 drama_id 倒序）取 ONLINE 剧目。"""
        ...

    def online_docs(self) -> list[DramaDoc]: ...

    def add_events(self, events: list[dict]) -> tuple[list[dict], int]:
        """返回（真正新写入的事件, 重复条数）。event_id 是幂等键，重复的不会重复计分。"""
        ...

    def aggregates(self, since: datetime) -> dict[int, DramaAggregate]: ...

    def decayed_aggregates(self, since: datetime, half_life_days: float, now: datetime) -> dict[int, DramaAggregate]:
        """同 ``aggregates``，但每条事件按年龄指数衰减后求和（计数是浮点数），给离线热度用。"""
        ...

    def user_state(self, user_id: int, since: datetime) -> UserState: ...

    def i2i(self, drama_id: int, limit: int) -> list[tuple[int, float]]: ...

    def save_heat(self, heat: dict[int, float]) -> None: ...

    def save_i2i(self, pairs: dict[int, list[tuple[int, float, int]]]) -> None: ...

    def save_profiles(self, profiles: dict[int, dict]) -> None: ...

    def heat_map(self) -> dict[int, float]: ...

    def close(self) -> None: ...
